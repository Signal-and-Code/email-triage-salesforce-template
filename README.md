# Email triage to Salesforce Cases, with human approval

A [Codiedev](https://codiedev.com) agent for a support inbox. It reads each email and checks it for the facts a case needs. Then it takes one of two paths:

- **Facts missing:** it drafts a short reply that asks only for what's missing.
- **Facts complete:** it drafts a Salesforce Case with the subject, description, priority and site ID filled in.

Nothing is sent or written until a person approves it. The approver can edit the draft first.

Walkthrough: https://codiedev.com/templates/email-triage-salesforce

## Try it in five minutes

The template starts in `SALESFORCE=fake` mode, which keeps Cases in the agent's own state. All you need is a Codiedev account.

```bash
npm i -g codiedev@latest
git clone https://github.com/Signal-and-Code/email-triage-salesforce-template email-triage
cd email-triage && cp .env.example .env
python3 -m venv .venv && .venv/bin/pip install openai     # local runs use .venv on their own
codiedev agents run --local --input-file samples/complete.json
codiedev agents deploy
codiedev agents run email-triage --input-file samples/complete.json
codiedev agents approvals
codiedev agents decide <approval-id> create            # or edit a field: --value priority=Medium
```

## How it decides

1. **Masking.** Card and phone numbers are masked before anything reaches a model.
2. **Facts.** A model pulls out each fact in `FACTS` (in `agent.py`) and has to quote the exact words that state it. A fact counts only if that quote is actually in the email, so the agent never guesses. The site ID must appear word for word as well, so a building name is never read as a site ID.
3. **Approval.** Each path ends with an approval whose draft is in editable fields. A person approves it in Codiedev (**Agents → Approvals**) or with `codiedev agents decide`.
4. **The action.** The decision starts a new run that creates the Case or sends the reply. Each action is wrapped in `agents.step()`, so a retried run doesn't repeat it.

## Make it yours

| Change | Where |
|---|---|
| The facts a case needs | `FACTS` and `ID_FACT` in `agent.py`. The prompt, the reply and the approval card all follow them |
| Priority rules | `PRIORITY_RULES` in `agent.py` |
| Company name and sign-off | `COMPANY_NAME` and `SIGNATURE` secrets |
| Real Salesforce | `SALESFORCE=live` plus the `SF_*` secrets (see below) |
| Sending approved replies | `REPLY_WEBHOOK_URL`: the agent POSTs `{to, subject, body, in_reply_to}` there |
| Telling the team | `SLACK_WEBHOOK_URL` (an incoming webhook) posts each approval link |
| Who can approve | `approvers=[...]` or `teams=[...]` in the `request_approval` calls |
| The model | The `MODEL` secret. `codiedev agents models` lists what your company allows |

Set secrets with `codiedev agents secrets email-triage set KEY=value`. Never put them in code.

## Salesforce

1. In Setup, create an **External Client App**. Turn on OAuth, add the `api` scope, turn on the **client credentials flow**, and set a run-as user that can create Cases. Use a dedicated integration user with only the access it needs.
2. Optional: add a text field on Case for the site ID (for example `Site_ID__c`). For safe retries, also add an **External ID** text field marked unique (for example `Email_Key__c`).
3. Set the secrets:

```bash
codiedev agents secrets email-triage set SALESFORCE=live \
  SF_INSTANCE_URL=https://your-domain.my.salesforce.com SF_CLIENT_ID=… SF_CLIENT_SECRET=… \
  SF_ID_FIELD=Site_ID__c SF_EXTERNAL_ID_FIELD=Email_Key__c
```

With `SF_EXTERNAL_ID_FIELD` set, the Case is upserted by a key derived from the email's Message-ID. If a run fails after Salesforce created the Case but before the run recorded it, a retry updates that same Case instead of creating a second one. Without that field, `agents.step()` still prevents most repeats, but not that one gap.

Notes go on the Case as private Case comments.

## Connecting your inbox

`codiedev agents webhook email-triage` prints a URL. Anything that can POST JSON can start a run with it: a Microsoft Graph mail subscription, a Power Automate "When a new email arrives" flow, or a Gmail push handler. Send this body:

```json
{"email": {"message_id": "<the Message-ID header>", "from": "Name <addr>", "subject": "…", "body": "plain text"}}
```

Set `SHARED_SECRET` and send it as an `X-Shared-Secret` header. A request without it gets a 401 and isn't retried. `python tools/send_email.py <url> samples/complete.json` plays the part of your mail system.

Approved replies go to `REPLY_WEBHOOK_URL`, with `X-Shared-Secret: $REPLY_WEBHOOK_SECRET` and an `Idempotency-Key` header. Your flow sends the reply in the original thread. Without that URL, the approved reply is saved on the email's record in agent state.

## Files

| File | What it does |
|---|---|
| `agent.py` | The flow: facts, drafts, approval, and acting on the decision |
| `salesforce.py` | Email intake, the fake and live Salesforce modes, and reply sending |
| `samples/` | Three synthetic emails: missing every fact, missing the site ID, complete |
| `tests/` | Offline checks for the fact rules and masking (`python -m unittest discover tests`) |
| `tools/send_email.py` | Posts a sample to the deployed agent's webhook |
| `AGENTS.md` | Codiedev agent reference for your coding agent |

## A note on customer data

Email text goes to a model, so it appears in the agent's traces in Codiedev. `redact()` in `agent.py` masks card and phone numbers. Add anything else your customers send that you don't want stored, and use synthetic emails until you're ready.
