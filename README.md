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
| Real Salesforce | `SALESFORCE=connector` (your company's Codiedev connector, recommended) or `SALESFORCE=live` with the `SF_*` secrets (see below) |
| Sending approved replies | `REPLY_WEBHOOK_URL`: the agent POSTs `{to, subject, body, in_reply_to}` there |
| Telling the team | `SLACK_WEBHOOK_URL` (an incoming webhook) posts each approval link |
| Who can approve | `approvers=[...]` or `teams=[...]` in the `request_approval` calls |
| The model | The `MODEL` secret. `codiedev agents models` lists what your company allows |

Set secrets with `codiedev agents secrets email-triage set KEY=value`. Never put them in code.

## Salesforce

Two ways to reach your org:

| | `SALESFORCE=connector` (recommended) | `SALESFORCE=live` |
|---|---|---|
| Salesforce secrets in the agent | None: Codiedev's MCP gateway holds them | `SF_CLIENT_ID` and `SF_CLIENT_SECRET` |
| What it may write | Only what your admins allow (e.g. Case, CaseComment) | Whatever the run-as user can |
| Audit and pause | Every call by this agent in MCP Controls; an admin can pause it | Salesforce's own logs |
| Needs | Your company's Salesforce connector on Codiedev | Nothing else |

### With your company's connector

1. Do the Salesforce setup below (the Case fields and the integration user), but send the consumer key and secret to whoever installs your connector, not to the agent.
2. An admin installs the Salesforce connector (Codiedev Admin → your company → Hosted MCP connectors, or ask Codiedev), allows writes to **Case, CaseComment**, and lets agents use it (MCP Controls → Connectors → Salesforce → Policy).
3. The agent's owner gives it the connector on **Agents → email-triage → Tools**, with full access.
4. Set:

```bash
codiedev agents secrets email-triage set SALESFORCE=connector SF_ID_FIELD=Site_ID__c SF_EXTERNAL_ID_FIELD=Email_Key__c
```

The connector has no upsert, so the agent looks the Case up by `Email_Key__c` first and updates it when found: a retry or a second approved draft still never makes a second Case. `SF_CONNECTOR` picks a connector with another id (default `salesforce`). Locally, `codiedev agents run --local` uses your CLI sign-in; set `MCP_URL` to your company's gateway if the run can't look it up.

> We tested connector mode on Nov 30, 2026 through Codiedev's hosted gateway against a Developer Edition org: history lookup, Case creation and the private comment.

### Salesforce setup

`salesforce-setup/` has everything the agent needs in your org, ready for the Salesforce CLI:

- Two Case fields: `Site_ID__c`, and `Email_Key__c`, a unique External ID that blocks duplicate Cases.
- An `Email_Triage_Agent` permission set that can create and read Cases and those two fields.
- An External Client App, **Email Triage Agent**, with the client credentials flow.

1. Edit the two placeholders. `YOU@YOURCOMPANY.COM` goes in `externalClientApps/Email_Triage.eca-meta.xml`. The run-as user, `INTEGRATION.USER@YOURCOMPANY.COM`, goes in `extlClntAppOauthPolicies/Email_Triage_oauthPlcy.ecaOauthPlcy-meta.xml`. Use a dedicated integration user with only the access it needs.
2. Deploy, then give the run-as user the permission set:

```bash
cd salesforce-setup
sf project deploy start --target-org <your org>
sf org assign permset --name Email_Triage_Agent --on-behalf-of INTEGRATION.USER@YOURCOMPANY.COM --target-org <your org>
```

3. In Setup, go to **External Client App Manager → Email Triage Agent → Settings → OAuth Settings → Consumer Key and Secret**. Salesforce only shows the secret here. For connector mode, hand these to your connector's installer and stop here. For `SALESFORCE=live`, set the agent's secrets:

```bash
codiedev agents secrets email-triage set SALESFORCE=live \
  SF_INSTANCE_URL=https://your-domain.my.salesforce.com SF_CLIENT_ID=… SF_CLIENT_SECRET=… \
  SF_ID_FIELD=Site_ID__c SF_EXTERNAL_ID_FIELD=Email_Key__c
```

The Case is upserted by a key derived from the email's Message-ID. If a run fails after Salesforce created the Case but before the run recorded it, a retry updates that same Case instead of creating a second one. The same applies when someone approves a second draft for the same email: it updates the existing Case. Notes go on the Case as private Case comments.

> We tested this end to end on a Salesforce Developer Edition org on Nov 30, 2026: sign-in, Case history lookup, Case creation with an approver's edit, the private comment, and a replay that updated the same Case.

Common errors:
- `invalid_client_id`: the key belongs to a different app or org. Check `SF_INSTANCE_URL`.
- `no client credentials user enabled`: the app has no run-as user. Check **Policies → OAuth Policies → Run As**.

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
| `salesforce-setup/` | The Case fields, permission set and External Client App, for `sf project deploy start` |
| `AGENTS.md` | Codiedev agent reference for your coding agent |

## A note on customer data

Email text goes to a model, so it appears in the agent's traces in Codiedev. `redact()` in `agent.py` masks card and phone numbers. Add anything else your customers send that you don't want stored, and use synthetic emails until you're ready.
