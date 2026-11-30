# Building a Codiedev agent

This folder is one agent. Each time it's started, Codiedev runs it once in a
fresh sandbox, then destroys the sandbox. Model access, tracing and secrets
are already wired in. You write the entrypoint (`agent.py`, `agent.ts`,
`agent.mjs` or a `.sh` script, named in agent.json).

## The primitive

Python:

```python
import codiedev_agents as agents

task = agents.input()            # this run's input (any JSON), or None
llm = agents.openai()            # OpenAI SDK client on the Codiedev gateway, traced
reply = llm.chat.completions.create(model=MODEL, messages=[...])
agents.output({"answer": "..."}) # this run's result (any JSON)
```

TypeScript / JavaScript (`codiedev-agents` and `openai` are preinstalled):

```ts
import * as agents from "codiedev-agents";

const task = agents.input();
const llm = await agents.openai();
const reply = await llm.chat.completions.create({ model: MODEL, messages: [...] });
agents.output({ answer: reply.choices[0].message.content });
```

From a shell script: the input is `/agent/.codiedev/input.json`; write the
result to `/agent/.codiedev/output.json`.

- **Chain agents:** `agents.run("other-agent", {...})` starts another deployed
  agent as a child run, waits, and returns it; its result is `["output"]`
  (`.output` in JS). Use `agents.start(...)` + `agents.get(id)` to fan out in
  parallel. Children show under their parent in Codiedev.
- **Tools / MCP:** call APIs directly (`httpx`, `fetch`), or start any MCP
  server over stdio: Python `mcp` and Node `@modelcontextprotocol/sdk` are
  installed, and `npx -y <server>` works. For a remote MCP server, put its
  URL and token in secrets.
- **Personal secrets:** `"personalSecrets": ["SALESFORCE_TOKEN"]` in agent.json
  means each person sets their own (`secrets <name> set KEY=… --mine`), and a
  run someone starts uses theirs, never yours. Schedules and webhooks use the
  shared value. Teammates "Use" your agent instead of copying it, so they get
  your updates.
- **Secrets:** `codiedev agents secrets <name> set ZENDESK_TOKEN=…`; read them
  from the environment (`os.environ["ZENDESK_TOKEN"]`, `process.env.ZENDESK_TOKEN`).
  Never put tokens in code.
- **Dependencies:** `requirements.txt` and/or `package.json` (+ lock file). They
  install once into a cached image when they change, not on every run.
  Preinstalled: Python 3.12 with openai, mcp, httpx, pydantic; Node 22 with
  openai, @modelcontextprotocol/sdk, tsx; git, curl.
- **Exit code:** 0 = succeeded. An exception or non-zero exit = failed, with
  the exception (or the last log line) as the error. Everything printed goes to the run's log.

## The sandbox

Linux x64 (Debian, glibc) with internet access. Your code is in `/agent` (the
working directory); `/tmp` is writable. Every run gets these environment
variables:

| Variable | What it is |
|---|---|
| `OPENAI_BASE_URL`, `OPENAI_API_KEY` | The Codiedev model gateway and this agent's key. Any OpenAI-compatible tool picks them up as is. |
| `CODIEDEV_GATEWAY_URL`, `CODIEDEV_API_KEY` | The same two, under Codiedev names |
| `CODIEDEV_AGENT`, `CODIEDEV_RUN_ID` | This agent's name and this run's id |
| `CODIEDEV_ATTEMPT`, `CODIEDEV_MAX_ATTEMPTS` | Which try this is, out of how many |
| `CODIEDEV_MODEL` | The agent's default model: the first one its key allows (unset when it allows every model) |
| `CODIEDEV_RUN_TOKEN`, `CODIEDEV_AGENTS_URL` | This run's token and the Agents API it calls. The SDK uses them (state, approvals, run()); you only need them to call the API without the SDK |
| your secrets | Each by its own name, e.g. `GITHUB_TOKEN` |

**Models:** `codiedev agents models` lists the model ids your company allows
(also on its **Models** page); the first one is the default (`CODIEDEV_MODEL`).
A model your company hasn't approved fails with `model_not_allowed`. Calls are traced under the agent's name and count
toward its `budgetUsd` (a monthly budget for the agent, not per run).
A call counts toward a run's cost when it sends the header
`X-Codiedev-Run-Id: $CODIEDEV_RUN_ID`. `agents.openai()` does; for any other
client or tool, add the header yourself (Codie, below, does it for you).

**Dependencies** from `package.json` install into `/agent/node_modules`, so
their binaries are in `/agent/node_modules/.bin`. Python packages are importable
as usual. A Python agent can have a `package.json` too (both install).

## A coding agent inside a run (Codie)

For an agent that edits code, use Codie, Codiedev's coding harness: the same
`codie` your team runs locally, on OpenCode (`codie run`) or pi
(`codie --pi -p`). Inside a run it signs in with the agent's key, only offers
your company's approved models, and bills every model call to the run. Add
`"codiedev"` to package.json with the engine you use at the version Codie
pins (`"opencode-ai": "1.18.4"` for OpenCode, `"@mariozechner/pi-coding-agent":
"0.73.1"` for pi), and set `"timeoutSec": 3600`, `"cpu": 2` and
`"memoryMb": 4096` in agent.json:

```python
import subprocess
# Uses CODIEDEV_MODEL; add "--model", "codiedev/<id>" for another approved model.
codie = ["/agent/node_modules/.bin/codie", "run", prompt]           # OpenCode
# codie = ["/agent/node_modules/.bin/codie", "--pi", "-p", prompt]  # pi
subprocess.run(codie, cwd=repo_dir, check=True, timeout=45 * 60)
```

Locally, `codiedev agents run --local` runs the same `codie` on your sign-in.
Any other tool that speaks the OpenAI API (aider, Codex CLI…) works too: point
it at `OPENAI_BASE_URL` with `OPENAI_API_KEY` and send the run-id header.

Keep the tool's own time limit under the run's, so the agent can still write
its output. Git is installed; clone with a token from secrets
(`https://x-access-token:$GITHUB_TOKEN@github.com/owner/repo.git`).

## Building blocks

All in the SDK (Python names shown; JS uses camelCase and returns promises).

- **State that outlives runs:** `agents.state.get(key, default)`,
  `.set(key, value, ttl=None)`, `.delete(key)`, `.list(prefix)`. Values are any
  JSON up to 64 KB, 1,000 keys per agent, shared by all its runs. For a
  counter or a cursor that parallel runs touch, use
  `agents.state.update(key, lambda old: ...)`, or `get_versioned` +
  `set(..., if_version=n)`, which raises `StateConflict` instead of overwriting.
- **Retries:** `"retries": 2` in agent.json (or `--retries` / `retries=` per run)
  tries a failed run again on the same run id after 15s, 30s, 60s… Callers
  waiting on it keep waiting. `agents.attempt()` says which try this is.
- **Steps (durable across retries):** wrap side effects in
  `agents.step("post-reply", lambda: post_reply())`. A finished step returns
  its saved result on a retry instead of running again, so a retry never
  posts twice. A multi-step job is a list of steps.
- **Answering a webhook:** a caller that POSTs to `<webhook url>?wait=30`
  gets the run's result as the HTTP response (Slack slash commands, form
  handlers). `agents.respond(body, status=200, headers=None)` sets exactly
  what it gets; otherwise it's the output. Runs take seconds to start, so
  for senders with a 3s limit, acknowledge and post back instead.
- **Later:** `agents.start("name", input, delay=3600)` starts a run in an hour
  (up to 7 days). An agent can schedule its own next check this way.
- **Human approval:** `agents.request_approval("Refund $120 to Acme?",
  details=..., context={...})` puts a decision in Codiedev (Agents →
  Approvals, or `codiedev agents decide`) and returns a `url` to post anywhere.
  End the run there; when someone decides, a new run of this agent starts
  with input `{"approval": {"decision", "comment", "decidedBy"}, "context": ...}`.
  Check `agents.input().get("approval")` at the top to tell the two apart.
  `decision` is the option picked, as written: `"approve"` or `"reject"` by
  default, one of yours with `options=[...]`, or `"expired"`.
  Unanswered by `expires_in` (default 7 days): decision `"expired"`.
  `options=[...]` for other choices; `approvers=[emails]` to limit who decides.
- **Telling a person:** `agents.ping("owner", text)` (or a teammate's name or
  email) puts a message in their Codiedev inbox and emails it, labeled with
  the agent's name, so an agent can hand someone its result with no Slack or
  email token. Up to 10 per person per hour; printed, not sent, on
  `run --local`. For anything risky, ask with `request_approval` first and
  ping from the run the decision starts.

## Ship, watch, iterate

```bash
codiedev agents run --local --input '{"ticket": 42}' # run it here first, no deploy
codiedev agents deploy                               # from this folder
codiedev agents run <name> --input '{"ticket": 42}'  # streams the log, prints output
codiedev agents runs <name> --failed                 # what broke
codiedev agents show <run-id> --json                 # input, output, log, cost, children
codiedev agents logs <run-id> -f                     # follow a run that's still going
```

To fix a failing agent: `codiedev agents runs <name> --failed`, read the run
with `show --json`, change the code, try it with `run --local` and the same
input, `deploy`, then rerun it with `codiedev agents run <name> --input-file <file>`.
A deploy that made things worse: `codiedev agents rollback <name>` (the last
10 versions are kept; `codiedev agents versions <name>` lists them).

The SDK (`codiedev_agents` / `codiedev-agents`) isn't on PyPI or npm: the
cloud preinstalls it and `run --local` provides it. To read it in an editor,
run once locally and open `.codiedev/local/py/codiedev_agents.py`. `deploy` ships
that same SDK with the agent (Python: next to the entrypoint; JS:
`.codiedev-sdk/js`), so the cloud runs the version you tested locally.

`run --local` runs the entrypoint on your machine with the same SDK: secrets
from `.env` (never bundled), state in `.codiedev/local/state.json`
(`--remote-state` uses the deployed agent's), model calls on your own CLI
token. Python runs with `$PYTHON` if set, else this folder's `.venv` (or
`venv`), else `python3` on your PATH, so install packages (`openai` at least)
into `.venv`; TS runs through `npx tsx`. `show` also prints the run's
Traces id, so `codiedev traces` (test cases, evals) works on it.

## Starting runs

- **Schedule:** set `"every": "15m"` (5m–7d) in agent.json and redeploy. The
  clock starts at deploy (a redeploy with the same interval keeps it), so
  `"every": "1d"` runs at the time you deployed, not at a set hour. For a time
  of day, use a cron in a time zone instead: `"schedule": "0 9 * * 1-5",
  "timezone": "America/Los_Angeles"` (weekdays 9am Pacific; DST handled;
  timezone defaults to UTC). Set one or the other, not both. A scheduled run
  is skipped while the previous one is still going.
- **Webhook:** `codiedev agents webhook <name>` returns a URL. A POST to it
  starts a run with the body as input (JSON parsed, anything else as a
  string). `agents.request()` gives the exact request (method, query,
  headers, raw body) so the agent can verify the sender's signature (Slack
  `X-Slack-Signature`, GitHub `X-Hub-Signature-256`); keep the signing
  secret in secrets. Slack's URL check is answered for you.
- **From other code:** POST `/api/agents/v1/run` with `{"agent", "input"}` and
  your CLI token, or `codiedev_agents.run()` with `CODIEDEV_TOKEN` and
  `CODIEDEV_AGENTS_URL` set.
- **No duplicates:** send `Idempotency-Key` (header, or `idempotencyKey` in the
  body, or `--idempotency-key`). A repeat within a day returns the first run.

## Sharing it

`codiedev agents publish <name> --summary "…"` shares it as a template with
your team (`--company` for everyone), like a skill. Teammates find it under
Agents → Marketplace or `codiedev agents templates`; they can run yours as
is, or install their own copy (`codiedev agents install <template> <name>`)
with their own secrets. Publish again to update it. Write a README.md in the
folder: it's what people read before installing.

## Who can do what

Anyone in the company can run, pull and watch any agent. Redeploying,
deleting, rolling back, secrets, webhooks and reading its state from outside
a run are for the agent's owner (who first deployed it) and company admins,
since whoever can redeploy an agent can read its secrets. Anyone can decide
an approval unless it names approvers.

## Cost and limits

Each run shows its sandbox time and cost (passed through at the provider's
rate, about $0.19 an hour at 1 core / 2 GB) and its model spend. The agent's
gateway key has a monthly budget (`budgetUsd` in agent.json, $25 by default).
If your company runs agents on its own runner (for example in its AWS), runs
show compute as "on your runner": that time is billed by your cloud, not by
Codiedev, so compute totals for those runs read $0.

Input 64 KB, output 256 KB, bundle 10 MB, runs up to 1 hour, chains up to 5
deep, 25 runs at once per company, retries up to 5, delays up to 7 days,
state 1,000 keys × 64 KB per agent.
