"""Offline checks for the parts that decide what a person is asked to approve.
Run: python -m unittest discover tests (no network, no Codiedev account)."""

import os
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.modules.setdefault("codiedev_agents", types.ModuleType("codiedev_agents"))  # the SDK only exists in a run

import agent  # noqa: E402

EMAIL = {"id": "<x@example.com>", "subject": "Site 40217 - Wi-Fi down",
         "body": "Site ID: 40217\nSince 6:15am today the guest Wi-Fi is down for every meeting room.", "customer": "a@example.com"}


def fact(value, quote):
    return {"value": value, "quote": quote}


class FactChecks(unittest.TestCase):
    def test_keeps_facts_the_email_states(self):
        extracted = {"site_id": fact("40217", "Site ID: 40217"), "started": fact("6:15am today", "Since 6:15am today"),
                     "affected": fact("every meeting room", "guest Wi-Fi is down for every meeting room")}
        self.assertEqual(agent.checked_facts(extracted, EMAIL), {"site_id": "40217", "started": "6:15am today", "affected": "every meeting room"})

    def test_drops_a_quote_that_is_not_in_the_email(self):
        extracted = {"site_id": fact("40217", "Site ID: 40217"), "started": fact("yesterday", "started yesterday"), "affected": None}
        self.assertEqual(agent.checked_facts(extracted, EMAIL), {"site_id": "40217", "started": None, "affected": None})

    def test_an_exact_fact_needs_its_value_in_the_email(self):
        extracted = {"site_id": fact("SITE-99", "Site ID: 40217")}
        self.assertIsNone(agent.checked_facts(extracted, EMAIL)["site_id"])

    def test_quotes_match_across_whitespace_and_case(self):
        extracted = {"site_id": fact("40217", "site id:   40217")}
        self.assertEqual(agent.checked_facts(extracted, EMAIL)["site_id"], "40217")


class Drafts(unittest.TestCase):
    def test_reply_asks_only_for_missing_facts(self):
        reply = agent.ask_for_facts({"subject": "Help", "customer_name": "Dana Whitfield"}, ["site_id"])
        self.assertIn("Hi Dana", reply)
        self.assertIn(agent.FACTS["site_id"]["ask"], reply)
        self.assertNotIn(agent.FACTS["started"]["ask"], reply)

    def test_prompt_lists_every_fact(self):
        prompt = agent.extract_prompt()
        for name in agent.FACTS:
            self.assertIn(f'"{name}"', prompt)


class Redaction(unittest.TestCase):
    def test_masks_cards_and_phones_but_not_dates(self):
        out = agent.redact("Card 4242 4242 4242 4242, call +1 415 555 0134, on 2026-11-28")
        self.assertIn("[card ending 4242]", out)
        self.assertIn("[phone]", out)
        self.assertIn("2026-11-28", out)


if __name__ == "__main__":
    unittest.main()


class ConnectorMode(unittest.TestCase):
    """SALESFORCE=connector: Salesforce through the company's MCP gateway, no secrets in the agent."""

    def setUp(self):
        import salesforce
        self.sf = salesforce
        self.state = {}
        state = types.SimpleNamespace(get=lambda k: self.state.get(k), update=lambda k, fn: self.state.__setitem__(k, fn(self.state.get(k))) or self.state[k])
        salesforce.agents.state = state
        os.environ.update({"MCP_URL": "https://mcp.example", "CODIEDEV_TOKEN": "cdv_test", "SF_EXTERNAL_ID_FIELD": "Email_Key__c"})
        self.calls = []
        self.existing = []

        def call(_gw, tool, args):
            self.calls.append((tool, args))
            if tool == "soql_query":
                return {"records": [{"Id": i} for i in self.existing]}
            if tool == "create_record":
                return {"id": "500NEW"}
            if tool == "get_record":
                return {"CaseNumber": "00000042"}
            return {}
        salesforce._Gateway.call = call
        self.desk = salesforce.SalesforceConnector()
        self.ticket = {"id": "<a@example.com>", "customer": "a@example.com", "customer_name": "A"}
        self.case = {"subject": "S", "description": "D", "priority": "High", "site_id": "40217"}

    def tearDown(self):
        for k in ("MCP_URL", "CODIEDEV_TOKEN", "SF_EXTERNAL_ID_FIELD"):
            os.environ.pop(k, None)

    def test_creates_a_case_keyed_by_the_email(self):
        out = self.desk.create_case(self.ticket["id"], self.ticket, self.case)
        self.assertEqual(out, {"created": True, "case_id": "500NEW", "case_number": "00000042"})
        tool, args = self.calls[1]
        self.assertEqual(tool, "create_record")
        self.assertEqual(args["fields"]["Email_Key__c"], self.sf.key_for(self.ticket["id"]))
        self.assertIn(f"Email_Key__c = '{self.sf.key_for(self.ticket['id'])}'", self.calls[0][1]["query"])

    def test_a_retry_updates_the_same_case(self):
        self.existing = ["500OLD"]
        out = self.desk.create_case(self.ticket["id"], self.ticket, self.case)
        self.assertEqual(out["case_id"], "500OLD")
        self.assertEqual([c[0] for c in self.calls], ["soql_query", "update_record", "get_record"])
        self.assertNotIn("Email_Key__c", self.calls[1][1]["fields"])

    def test_note_goes_on_the_case_as_a_private_comment(self):
        self.state[f"email:{self.sf.key_for(self.ticket['id'])}"] = {"case_id": "500OLD"}
        self.desk.add_note(self.ticket["id"], "hello")
        self.assertEqual(self.calls[0], ("create_record", {"object": "CaseComment", "fields": {"ParentId": "500OLD", "CommentBody": "hello", "IsPublished": False}}))
