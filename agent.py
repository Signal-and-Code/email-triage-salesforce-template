"""email-triage: reads each email to a support inbox and drafts the next step,
which waits for a person to approve it before anything is sent or written.

Started with {"email": {"message_id", "from", "subject", "body"}}, e.g.
`codiedev agents run --local --input-file samples/complete.json`:
  1. mask card and phone numbers, then have a model pull out the facts a case
     needs (FACTS below). A fact only counts if the email really states it:
     the model must quote it, and the quote is checked against the email.
  2. facts missing  -> draft a short reply asking only for those facts
     facts complete -> draft a Salesforce Case (Subject, Description, Priority, ID)
  3. ask a person in Codiedev, with the draft in editable fields
  4. the person's decision starts a new run that does what they chose

SALESFORCE=fake keeps Cases in agent state; SALESFORCE=connector goes through your
company's Salesforce connector on Codiedev's MCP gateway; SALESFORCE=live uses the
REST API with the agent's own credentials (see salesforce.py).
"""

import hmac
import json
import os
import re
import urllib.request

import codiedev_agents as agents

import salesforce

MODEL = os.environ.get("MODEL") or os.environ.get("CODIEDEV_MODEL") or "z-ai/glm-5.3-flash"
COMPANY = os.environ.get("COMPANY_NAME", "Northwind")
SIGNATURE = os.environ.get("SIGNATURE", "Northwind Support")
PRIORITIES = ["High", "Medium", "Low"]  # Salesforce's standard Case priorities

# The facts a case needs. Change this to your support team's list: the model
# prompt, the reply asking for missing facts, and the approval card all follow it.
#   ask:   how the reply asks for it      short: how titles name it
#   rule:  what counts, for the model     exact: the value itself must appear in the email
FACTS = {
    "site_id": {
        "ask": "Your site ID",
        "short": "site ID",
        "rule": "the site or account ID the sender gives. A company or building name, address, city, room number or phone number is not a site ID.",
        "exact": True,
    },
    "started": {
        "ask": "When the issue started (date and approximate time)",
        "short": "start time",
        "rule": 'when the issue started, as the sender says it ("since Saturday around 9pm", "this morning"). Vague words with no day or time ("recently", "for a while", "lately") do not count.',
        "exact": False,
    },
    "affected": {
        "ask": "Who or what is affected (for example, which users, locations, devices or services)",
        "short": "impact",
        "rule": "who or what is affected: users, locations, devices, or a service.",
        "exact": False,
    },
}
# The fact that identifies the customer's site or account: used in the Case
# title and, with SF_ID_FIELD, in a Case field of its own.
ID_FACT = "site_id"

PRIORITY_RULES = """"High" = a whole site, or everyone at it, without a service; "Medium" = part
of a site, or one service degraded; "Low" = one person or device, or a question."""


def extract_prompt() -> str:
    rules = "\n".join(f"- {name}: {f['rule']}" for name, f in FACTS.items())
    shape = "\n".join(f'  "{name}": {{"value": "...", "quote": "..."}} | null,' for name in FACTS)
    return f"""You read emails sent to the {COMPANY} support inbox.
Pull out the facts a support case needs, plus a short summary.

Copy facts only from the email. If the email does not clearly state a fact, set
it to null. Never guess, infer, or fill in a default:
{rules}

For each fact give "value" (short, in the sender's terms) and "quote" (the exact
words from the email that state it, copied character for character), or null for both.

Priority for the case: {PRIORITY_RULES}

Reply with JSON only:
{{
{shape}
  "summary": "<one or two sentences: what is wrong, for the case description>",
  "case_subject": "<a short case subject, under 80 characters>",
  "priority": "High" | "Medium" | "Low",
  "priority_why": "<one short sentence>",
  "watch_out": "<anything the approver should double-check, or empty>"
}}"""


CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
PHONE = re.compile(r"(?<!\w)\+?\(?\d[\d ().-]{8,}\d(?!\w)")
DATE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}$")  # 2026-11-28 would otherwise look like a phone number


def redact(text: str) -> str:
    """Masks card and phone numbers before the text reaches a model (and its trace)."""
    text = CARD.sub(lambda m: "[card ending " + re.sub(r"\D", "", m.group())[-4:] + "]", text)
    return PHONE.sub(lambda m: m.group() if DATE.match(m.group()) else "[phone]", text)


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def checked_facts(extracted: dict, ticket: dict) -> dict:
    """Keeps a fact only when the model's quote (and, for exact facts, the value)
    really appears in the email. Anything else counts as missing: never a guess."""
    text = _squash(f"{ticket['subject']}\n{ticket['body']}")
    facts = {}
    for name, spec in FACTS.items():
        f = extracted.get(name) if isinstance(extracted.get(name), dict) else {}
        value, quote = str(f.get("value") or "").strip(), str(f.get("quote") or "").strip()
        ok = bool(value and quote) and _squash(quote) in text
        if spec.get("exact"):
            ok = ok and _squash(value) in text
        facts[name] = value if ok else None
    return facts


def ask_for_facts(ticket: dict, missing: list) -> str:
    """The reply to the sender: asks for the missing facts and nothing else."""
    first = (ticket.get("customer_name") or "").split(" ")[0]
    about = f' about "{ticket["subject"]}"' if ticket["subject"] else ""
    asks = "\n".join(f"- {FACTS[m]['ask']}" for m in missing)
    return (f"Hi {first},\n\n" if first else "Hello,\n\n") + (
        f"Thanks for contacting {COMPANY} Support{about}. "
        f"So we can open a case, please reply with:\n\n{asks}\n\n{SIGNATURE}"
    )


def case_description(ticket: dict, facts: dict, summary: str) -> str:
    lines = [summary.strip() or "(no summary)", ""]
    lines += [f"{FACTS[name]['short'].capitalize()}: {value}" for name, value in facts.items()]
    lines += [
        f"Reported by: {ticket['from'] or ticket['customer']}",
        f"Email subject: {ticket['subject']}",
        f"Email message ID: {ticket['id']}",
        "",
        "Original email:",
        ticket["body"],
    ]
    return "\n".join(lines)


def ask_json(system: str, user: str) -> dict:
    res = agents.openai().chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={"type": "json_object"},
    )
    text = res.choices[0].message.content or "{}"
    return json.loads(text[text.find("{") : text.rfind("}") + 1])


def check_sender() -> None:
    """Webhook runs: when SHARED_SECRET is set, the sender must send it as X-Shared-Secret."""
    req, secret = agents.request(), os.environ.get("SHARED_SECRET")
    if req and secret:
        sent = {k.lower(): v for k, v in req["headers"].items()}.get("x-shared-secret", "")
        if not hmac.compare_digest(sent, secret):
            # Answer 401 and end the run as done, so a stranger's request isn't retried.
            print("Rejected: missing or wrong X-Shared-Secret header")
            agents.respond({"error": "unauthorized"}, status=401)
            agents.output({"rejected": "bad shared secret"})
            raise SystemExit(0)


def tell_slack(text: str) -> None:
    """Optional: posts the approval link to a Slack channel (an incoming webhook URL)."""
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        return
    body = json.dumps({"text": text}).encode()
    urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=15)


def approval_details(ticket: dict, facts: dict, extracted: dict, history: list, kind: str) -> str:
    """What the approver sees, in the shape Codiedev's Approvals tab renders as a card."""
    quote = ticket["body"] if len(ticket["body"]) < 600 else ticket["body"][:600] + "…"
    summary = f"{ticket['from'] or ticket['customer'] or 'Someone'} wrote: “{quote}”"
    if extracted.get("watch_out"):
        summary += f"\n\nCheck before you decide: {extracted['watch_out']}"
    changes = [{"label": FACTS[name]["short"].capitalize(), "to": value or "missing", "kind": "context"} for name, value in facts.items()]
    changes.append({"label": "Priority", "to": extracted.get("priority", "Medium"), "kind": "label", "why": extracted.get("priority_why", "")})
    if history:
        changes.append({"label": "Past cases", "to": f"{len(history)}, latest: {history[0]['subject']}", "kind": "context"})
    if kind == "case":
        if_yes = "Creates a Salesforce Case with the fields below (edit them first if you like) and notes who approved it."
        if_no = "Creates nothing. Leaves a note so a teammate handles this email."
    else:
        if_yes = "Sends the reply below (edit it first if you like) asking the sender for the missing facts."
        if_no = "Sends nothing. Leaves a note so a teammate handles this email."
    return json.dumps({"summary": summary, "changes": changes, "ifApproved": if_yes, "ifDenied": if_no})


def decided(task: dict, desk) -> None:
    """A person decided: do what they chose. Every side effect is a step, so a retry never repeats it."""
    decision, ctx = task["approval"], task["context"]
    choice, ticket = decision["decision"], ctx["ticket"]
    ticket_id, key = ticket["id"], salesforce.key_for(ticket["id"])
    who = decision.get("decidedBy") or "someone"
    values = decision.get("values") or {}
    if ctx.get("kind") == "case" and choice == "create":
        draft = ctx["case"]
        case = {k: (str(values.get(k) or "").strip() or draft[k]) for k in draft}
        result = agents.step(f"create-case:{key}", lambda: desk.create_case(ticket_id, ticket, case))
        changed = " with edits" if case != draft else ""
        agents.step(f"note:{key}", lambda: desk.add_note(ticket_id, f"Case {result.get('case_number')} created; approved by {who}{changed}."))
    elif ctx.get("kind") == "ask" and choice == "send":
        edited = str(values.get("reply") or "").strip()
        reply = edited or ctx["reply"]
        result = agents.step(f"send-reply:{key}", lambda: desk.send_reply(ticket, reply))
        changed = " with edits" if edited and edited != ctx["reply"].strip() else ""
        agents.step(f"note:{key}", lambda: desk.add_note(ticket_id, f"Reply asking for missing facts approved by {who}{changed}."))
    else:
        result = {"done": False}
        why = f": {decision['comment']}" if decision.get("comment") else ""
        verdict = {"reject": "rejected", "expired": "not reviewed in time"}.get(choice, choice)
        agents.step(f"note:{key}", lambda: desk.add_note(ticket_id, f"Draft {verdict} by {who}{why}. A teammate should handle this email."))
    print(f"{ticket_id}: {choice} by {who}")
    agents.output({"ticket": ticket_id, "kind": ctx.get("kind"), "decision": choice, **result})


def triage(task: dict, desk) -> None:
    """A new email: check the facts, draft, ask."""
    check_sender()
    ticket = desk.normalize(task)
    ticket["body"] = redact(ticket["body"])
    ticket["subject"] = redact(ticket["subject"])
    key = salesforce.key_for(ticket["id"])

    history = desk.history(ticket["customer"], exclude=ticket["id"])
    email = {"from": ticket["from"], "subject": ticket["subject"], "body": ticket["body"]}
    extracted = ask_json(extract_prompt(), json.dumps({"email": email}))
    facts = checked_facts(extracted, ticket)
    missing = [name for name in FACTS if not facts[name]]
    priority = extracted.get("priority") if extracted.get("priority") in PRIORITIES else "Medium"
    print(f"{ticket['id']}: facts {json.dumps(facts)} · missing {missing or 'none'}")
    agents.step(f"triage:{key}", lambda: desk.add_note(ticket["id"], f"Triage: {priority}, {'missing ' + ', '.join(missing) if missing else 'case ready'}"))

    if missing:
        kind, reply = "ask", ask_for_facts(ticket, missing)
        draft = {"reply": reply}
        approval = agents.step(f"ask:{key}", lambda: agents.request_approval(
            f"Ask {ticket['customer'] or 'the sender'} for the missing {', '.join(FACTS[m]['short'] for m in missing)}?",
            details=approval_details(ticket, facts, extracted, history, kind),
            options=["send", "reject"],
            fields=[{"name": "reply", "type": "textarea", "label": "Reply to the sender", "default": reply, "required": True}],
            context={"kind": kind, "ticket": ticket, "reply": reply, "missing": missing},
        ))
    else:
        kind = "case"
        draft = {
            "subject": (extracted.get("case_subject") or ticket["subject"] or "Support request")[:255],
            "description": case_description(ticket, facts, extracted.get("summary", "")),
            "priority": priority,
            "site_id": facts[ID_FACT],
        }
        approval = agents.step(f"ask:{key}", lambda: agents.request_approval(
            f"Create a Salesforce Case for {FACTS[ID_FACT]['short']} {facts[ID_FACT]}? ({priority})",
            details=approval_details(ticket, facts, extracted, history, kind),
            options=["create", "reject"],
            fields=[
                {"name": "subject", "type": "text", "label": "Subject", "default": draft["subject"], "required": True},
                {"name": "description", "type": "textarea", "label": "Description", "default": draft["description"], "required": True},
                {"name": "priority", "type": "select", "label": "Priority", "options": PRIORITIES, "default": priority, "required": True},
                {"name": "site_id", "type": "text", "label": FACTS[ID_FACT]["short"].capitalize(), "default": draft["site_id"], "required": True},
            ],
            context={"kind": kind, "ticket": ticket, "case": draft},
        ))

    print(f"Waiting for a person: {approval.get('url')}")
    agents.step(f"slack:{key}", lambda: tell_slack(f"Support email ({'needs info' if missing else 'case ready'}): {ticket['subject']}\nReview the draft: {approval.get('url')}") or True)
    agents.output({"ticket": ticket["id"], "outcome": "ask_for_facts" if missing else "create_case", "missing": missing,
                   "facts": facts, "draft": draft, "waitingForApproval": approval.get("url") or approval.get("id")})


def main() -> None:
    desk = salesforce.get()
    task = agents.input() or {}
    if "approval" in task:
        decided(task, desk)
    else:
        triage(task, desk)


if __name__ == "__main__":
    main()
