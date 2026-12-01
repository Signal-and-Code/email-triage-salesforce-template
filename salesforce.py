"""The email intake and Salesforce, behind one interface so agent.py never changes.
Pick one with SALESFORCE=fake|connector|live:
  fake       Cases kept in agent state, no account needed
  connector  your company's Salesforce connector on Codiedev's MCP gateway (recommended:
             no Salesforce secrets in the agent, writes limited to what your admins allow,
             every call audited)
  live       the Salesforce REST API with the agent's own client credentials

  normalize(payload)                 -> {id, subject, body, customer, customer_name, from}
  history(email, exclude)            -> the sender's recent Cases, newest first
  create_case(id, ticket, case)      -> {created, case_id, case_number}
  send_reply(ticket, text)           -> the approved reply, out through your mail system
  add_note(id, text)                 -> a note for the team (on the Case once one exists)

Each email's record lives in agent state under `email:<key_for(message_id)>`:
its notes, the Case it became, and the reply that was sent.
"""

import email.utils
import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import codiedev_agents as agents


def key_for(message_id: str) -> str:
    """A short, stable key for an email's Message-ID (which has <, >, @ and can be long).
    Used for state keys and, in Salesforce, as the External ID of the Case."""
    return hashlib.sha256(message_id.encode()).hexdigest()[:16]


def _http(method: str, url: str, headers: dict, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=30) as res:
        raw = res.read()
        return json.loads(raw) if raw else {}


class _EmailIntake:
    """The parts both modes share: reading the email, notes, and sending replies."""

    name = "base"

    def normalize(self, payload) -> dict:
        e = (payload or {}).get("email") or {}
        message_id = str(e.get("message_id") or "").strip()
        if not message_id:
            raise ValueError('Expected {"email": {"message_id", "from", "subject", "body"}} with a message_id')
        sender = str(e.get("from") or "")
        name, addr = email.utils.parseaddr(sender)
        ticket = {"id": message_id, "subject": e.get("subject") or "", "body": e.get("body") or "",
                  "customer": addr or sender, "customer_name": name, "from": sender}
        agents.state.update(f"email:{key_for(message_id)}", lambda old: {**(old or {}), **ticket, "events": (old or {}).get("events", [])})
        return ticket

    def _event(self, ticket_id: str, kind: str, **data) -> dict:
        agents.state.update(f"email:{key_for(ticket_id)}", lambda old: {**(old or {"id": ticket_id}), "events": (old or {}).get("events", []) + [{"kind": kind, **data}]})
        print(f"[{self.name}] {kind} on {ticket_id}: " + json.dumps(data)[:300])
        return {"done": True}

    def add_note(self, ticket_id: str, text: str) -> dict:
        return self._event(ticket_id, "note", text=text)

    def send_reply(self, ticket: dict, text: str) -> dict:
        """POSTs the approved reply to REPLY_WEBHOOK_URL (a Power Automate flow, a Gmail or
        Graph sender, your own service), which sends it as a reply to the original email.
        Without one, the reply is saved on the email's record for a person to send."""
        url = os.environ.get("REPLY_WEBHOOK_URL")
        subject = ticket["subject"] if ticket["subject"].lower().startswith("re:") else f"Re: {ticket['subject']}"
        message = {"to": ticket["customer"], "subject": subject, "body": text, "in_reply_to": ticket["id"]}
        if not url:
            self._event(ticket["id"], "reply", sent=False, **message)
            return {"sent": False, "note": "No REPLY_WEBHOOK_URL: the approved reply is saved on the email's record."}
        headers = {"Idempotency-Key": f"reply-{key_for(ticket['id'])}"}
        if os.environ.get("REPLY_WEBHOOK_SECRET"):
            headers["X-Shared-Secret"] = os.environ["REPLY_WEBHOOK_SECRET"]
        _http("POST", url, headers, message)
        self._event(ticket["id"], "reply", sent=True, **message)
        return {"sent": True}

    def _case_fields(self, ticket: dict, case: dict) -> dict:
        fields = {"Subject": case["subject"], "Description": case["description"], "Priority": case["priority"],
                  "Origin": "Email", "SuppliedEmail": ticket.get("customer", ""), "SuppliedName": ticket.get("customer_name", "")}
        # A custom Case field for the site/account ID, e.g. Site_ID__c. Without one, it's in the description.
        if os.environ.get("SF_ID_FIELD"):
            fields[os.environ["SF_ID_FIELD"]] = case["site_id"]
        return fields


class SalesforceFake(_EmailIntake):
    """Salesforce with no account: Cases are stored in this agent's state under
    `case:<key_for(message_id)>`, one per email, so creating it twice returns the first."""

    name = "salesforce_fake"

    def history(self, email_addr: str, exclude: str = "") -> list:
        cases = [c["value"] for c in agents.state.list("case:", values=True)]
        past = [c for c in cases if c.get("SuppliedEmail") == email_addr and c.get("message_id") != exclude]
        return [{"subject": c["Subject"], "status": c.get("Status"), "summary": c["Description"][:300], "created": c.get("created", "")}
                for c in sorted(past, key=lambda c: c.get("created", ""), reverse=True)][:5]

    def create_case(self, ticket_id: str, ticket: dict, case: dict) -> dict:
        key = f"case:{key_for(ticket_id)}"
        saved = agents.state.get(key)
        if not saved:
            n = agents.state.update("case-counter", lambda c: (c or 0) + 1)
            new = {**self._case_fields(ticket, case), "Id": f"500FAKE{n:011d}", "CaseNumber": f"{n:08d}",
                   "Status": "New", "message_id": ticket_id, "created": datetime.now(timezone.utc).isoformat()}
            saved = agents.state.update(key, lambda old: old or new)  # a Case already there for this email wins
        self._event(ticket_id, "case", case_id=saved["Id"], case_number=saved["CaseNumber"])
        return {"created": True, "case_id": saved["Id"], "case_number": saved["CaseNumber"]}


class Salesforce(_EmailIntake):
    """Salesforce REST API, signed in with the OAuth 2.0 client-credentials flow.

    Secrets: SF_INSTANCE_URL (https://<your-domain>.my.salesforce.com), SF_CLIENT_ID,
    SF_CLIENT_SECRET (an External Client App with the client-credentials flow on
    and a run-as user that can create Cases).
    Optional: SF_ID_FIELD (a Case field for the site/account ID, e.g. Site_ID__c),
    SF_EXTERNAL_ID_FIELD (a Case External ID text field, e.g. Email_Key__c: the Case
    is then upserted by key_for(message_id), so Salesforce itself never makes a
    second Case for the same email), SF_API_VERSION (default v62.0)."""

    name = "salesforce"

    def __init__(self):
        self.instance = os.environ["SF_INSTANCE_URL"].rstrip("/")
        self.version = os.environ.get("SF_API_VERSION", "v62.0")
        self._token = None

    def _auth(self) -> dict:
        if not self._token:
            form = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": os.environ["SF_CLIENT_ID"],
                                           "client_secret": os.environ["SF_CLIENT_SECRET"]}).encode()
            req = urllib.request.Request(f"{self.instance}/services/oauth2/token", data=form, method="POST",
                                         headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as res:
                    tok = json.loads(res.read())
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"Salesforce sign-in failed: {e.code} {e.read().decode(errors='replace')[:300]}") from None
            self._token, self.instance = tok["access_token"], tok.get("instance_url", self.instance).rstrip("/")
        return {"Authorization": f"Bearer {self._token}"}

    def _api(self, method: str, path: str, body: dict | None = None) -> dict:
        url = f"{self.instance}/services/data/{self.version}{path}"
        try:
            return _http(method, url, self._auth(), body)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Salesforce {method} {path}: {e.code} {e.read().decode(errors='replace')[:500]}") from None

    def history(self, email_addr: str, exclude: str = "") -> list:
        if not email_addr:
            return []
        esc = email_addr.replace("\\", "\\\\").replace("'", "\\'")
        soql = f"SELECT Subject, Status, Description, CreatedDate FROM Case WHERE SuppliedEmail = '{esc}' ORDER BY CreatedDate DESC LIMIT 5"
        res = self._api("GET", "/query?q=" + urllib.parse.quote(soql))
        return [{"subject": r.get("Subject") or "", "status": r.get("Status"), "summary": (r.get("Description") or "")[:300], "created": r.get("CreatedDate", "")}
                for r in res.get("records", [])]

    def create_case(self, ticket_id: str, ticket: dict, case: dict) -> dict:
        fields = self._case_fields(ticket, case)
        ext = os.environ.get("SF_EXTERNAL_ID_FIELD")
        if ext:
            # Upsert: a second call for the same email updates the same Case instead of making another.
            ref = f"/sobjects/Case/{ext}/{key_for(ticket_id)}"
            self._api("PATCH", ref, fields)
            saved = self._api("GET", f"{ref}?fields=Id,CaseNumber")
        else:
            created = self._api("POST", "/sobjects/Case/", fields)
            saved = self._api("GET", f"/sobjects/Case/{created['id']}?fields=Id,CaseNumber")
        agents.state.update(f"email:{key_for(ticket_id)}", lambda old: {**(old or {}), "case_id": saved["Id"]})
        self._event(ticket_id, "case", case_id=saved["Id"], case_number=saved.get("CaseNumber"))
        return {"created": True, "case_id": saved["Id"], "case_number": saved.get("CaseNumber")}

    def add_note(self, ticket_id: str, text: str) -> dict:
        """A private comment on the Case once one exists; on the email's record either way."""
        case_id = (agents.state.get(f"email:{key_for(ticket_id)}") or {}).get("case_id")
        if case_id:
            self._api("POST", "/sobjects/CaseComment/", {"ParentId": case_id, "CommentBody": text, "IsPublished": False})
        return self._event(ticket_id, "note", text=text, on_case=case_id)


class _Gateway:
    """A minimal MCP client (streamable HTTP, JSON responses) for one connector on the
    company's MCP gateway, synchronous like the rest of the agent. The gateway signs
    in to the vendor; the agent only presents its own Codiedev key."""

    def __init__(self, connector: str):
        base = os.environ.get("CODIEDEV_MCP_URL") or os.environ.get("MCP_URL")
        if not base:  # a local run or an older runtime: ask Codiedev where the gateway is
            base = self._lookup()
        self.url = f"{base.rstrip('/')}/mcp/{urllib.parse.quote(connector)}"
        key = os.environ.get("CODIEDEV_API_KEY") or os.environ.get("CODIEDEV_TOKEN")
        if not key:
            raise RuntimeError("SALESFORCE=connector needs CODIEDEV_API_KEY (set in a run) or CODIEDEV_TOKEN (your CLI token, locally)")
        self.headers = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
        self.session = None
        self._id = 0

    @staticmethod
    def _lookup() -> str:
        agents_url = os.environ.get("CODIEDEV_AGENTS_URL", "").rstrip("/")
        token = os.environ.get("CODIEDEV_RUN_TOKEN") or os.environ.get("CODIEDEV_API_KEY") or os.environ.get("CODIEDEV_TOKEN")
        if not agents_url or not token:
            raise RuntimeError("SALESFORCE=connector: set MCP_URL to your company's MCP gateway (MCP Controls), or run inside Codiedev")
        info = _http("GET", f"{agents_url}/api/agents/v1/mcp", {"Authorization": f"Bearer {token}"})
        if not info.get("url"):
            raise RuntimeError(info.get("reason") or "Your company has no MCP connectors yet")
        return info["url"]

    def _post(self, message: dict) -> dict:
        headers = {**self.headers, **({"Mcp-Session-Id": self.session} if self.session else {})}
        req = urllib.request.Request(self.url, data=json.dumps(message).encode(), method="POST", headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                self.session = res.headers.get("Mcp-Session-Id") or self.session
                raw = res.read().decode()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"MCP gateway {e.code}: {e.read().decode(errors='replace')[:300]}") from None
        if not raw:
            return {}
        if raw.lstrip().startswith("event:") or raw.lstrip().startswith("data:"):  # an SSE frame
            raw = next(line[5:].strip() for line in raw.splitlines() if line.startswith("data:"))
        return json.loads(raw)

    def call(self, tool: str, args: dict) -> dict:
        if not self.session:
            self._post({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": os.environ.get("CODIEDEV_AGENT", "email-triage"), "version": "1"}}})
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._id += 1
        out = self._post({"jsonrpc": "2.0", "id": self._id, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        if out.get("error"):
            raise RuntimeError(f"Salesforce connector {tool}: {out['error'].get('message')}")
        text = "".join(c.get("text", "") for c in out.get("result", {}).get("content", []))
        if out.get("result", {}).get("isError"):
            raise RuntimeError(f"Salesforce connector {tool}: {text[:500]}")
        return json.loads(text) if text else {}


class SalesforceConnector(_EmailIntake):
    """Salesforce through your company's connector on Codiedev's MCP gateway: no Salesforce
    secrets in the agent. An admin installs the connector (MCP Controls), allows Case and
    CaseComment writes, and gives this agent the connector (Agents -> the agent -> Tools).
    Optional: SF_CONNECTOR (default "salesforce"), SF_ID_FIELD, SF_EXTERNAL_ID_FIELD (as in live:
    the Case is found by key_for(message_id) before it's created, so a retry updates it)."""

    name = "salesforce_connector"

    def __init__(self):
        self.gw = _Gateway(os.environ.get("SF_CONNECTOR", "salesforce"))

    def history(self, email_addr: str, exclude: str = "") -> list:
        if not email_addr:
            return []
        esc = email_addr.replace("\\", "\\\\").replace("'", "\\'")
        res = self.gw.call("soql_query", {"query": f"SELECT Subject, Status, Description, CreatedDate FROM Case WHERE SuppliedEmail = '{esc}' ORDER BY CreatedDate DESC LIMIT 5"})
        return [{"subject": r.get("Subject") or "", "status": r.get("Status"), "summary": (r.get("Description") or "")[:300], "created": r.get("CreatedDate", "")}
                for r in res.get("records", [])]

    def create_case(self, ticket_id: str, ticket: dict, case: dict) -> dict:
        fields = self._case_fields(ticket, case)
        ext = os.environ.get("SF_EXTERNAL_ID_FIELD")
        found = None
        if ext:
            key = key_for(ticket_id)  # hex, safe in SOQL
            fields[ext] = key
            rows = self.gw.call("soql_query", {"query": f"SELECT Id FROM Case WHERE {ext} = '{key}' LIMIT 1"}).get("records", [])
            found = rows[0]["Id"] if rows else None
        if found:
            self.gw.call("update_record", {"object": "Case", "id": found, "fields": {k: v for k, v in fields.items() if k != ext}})
            case_id = found
        else:
            case_id = self.gw.call("create_record", {"object": "Case", "fields": fields})["id"]
        number = self.gw.call("get_record", {"object": "Case", "id": case_id}).get("CaseNumber")
        agents.state.update(f"email:{key_for(ticket_id)}", lambda old: {**(old or {}), "case_id": case_id})
        self._event(ticket_id, "case", case_id=case_id, case_number=number)
        return {"created": True, "case_id": case_id, "case_number": number}

    def add_note(self, ticket_id: str, text: str) -> dict:
        """A private comment on the Case once one exists; on the email's record either way."""
        case_id = (agents.state.get(f"email:{key_for(ticket_id)}") or {}).get("case_id")
        if case_id:
            self.gw.call("create_record", {"object": "CaseComment", "fields": {"ParentId": case_id, "CommentBody": text, "IsPublished": False}})
        return self._event(ticket_id, "note", text=text, on_case=case_id)


def get():
    mode = os.environ.get("SALESFORCE", "fake").lower()
    return {"fake": SalesforceFake, "connector": SalesforceConnector, "live": Salesforce}[mode]()
