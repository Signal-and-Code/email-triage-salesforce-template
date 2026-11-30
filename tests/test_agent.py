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
