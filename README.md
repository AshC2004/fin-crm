# fin-crm

[![tests](https://github.com/AshC2004/fin-crm/actions/workflows/tests.yml/badge.svg)](https://github.com/AshC2004/fin-crm/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A fintech-style CRM where the database — not the application code — is the last line of defense for customer data, and the AI agent cannot ship a hallucination even if the model produces one.

Two ideas, enforced in code:

1. **Postgres Row-Level Security as the authorization backstop.** The API connects as a non-owner role (`crm_app`) with RLS *forced*. Every request transaction sets the caller's identity via `set_config('app.user_id', …, true)`; policies filter every row on it. A query bug can leak nothing: missing context means zero rows, and a forged `owner_id` is rejected by `WITH CHECK`. Admin visibility is a policy branch, not an `if` statement.
2. **A groundedness gate in front of the agent, with its limits measured.** Drafted outreach is scored against the exact customer context sent to the model (token overlap, deterministic, no LLM judge). Below threshold → **not served**, and the refused draft is *retained* in `audit_log` for review. The benchmark publishes the hard cases the gate fails — status-flip fabrications pass, heavy paraphrase is refused — and the audit/review layer owns exactly those.

![One door for humans and agents: RLS forced on the non-owner role](docs/rls-door.svg)

![Groundedness gate: measured refusal flow](docs/gate-flow.svg)

## Architecture

See the diagrams above; the same flows are exercised end-to-end in CI. A real
request/response transcript (live uvicorn + Postgres, including a cross-agent
404 and a refused hallucination) is in [`docs/demo-transcript.txt`](docs/demo-transcript.txt),
regenerable with `python scripts/capture_demo.py`.

- **Two DSNs, two roles.** `CRM_DATABASE_URL` (owner) runs migrations, signup, and per-request identity checks. `CRM_APP_DATABASE_URL` (non-owner) serves every data query. The owner role never touches customer data.
- **DB owns the role.** Tokens carry identity only; existence and role are read from `users` on every request, so demotion/deletion takes effect immediately — not at token expiry. `CRM_JWT_SECRET` is required (no default) and must be 32+ chars; the app refuses to boot without it.
- **Fail closed.** No identity context → policies match nothing → empty result, not an error that leaks existence.
- **Strict boundary.** Pydantic schemas reject unknown fields (`extra="forbid"`); signup cannot self-assign a role; `attributes` is a bounded flat scalar map on **both** create and update; passwords are bcrypt; tokens are HS256 JWTs with expiry.
- **Honest agent.** No API key configured → `503`, never a fabricated draft. Upstream failure → `502`, never a silent fallback.

## Quick start

```bash
cp .env.example .env         # set CRM_JWT_SECRET (32+ chars)
docker compose up --build    # postgres + migrations + API on :8000
```

```bash
# sign up (always role=agent; admin is provisioned by an operator)
curl -s localhost:8000/auth/signup -H 'content-type: application/json' \
  -d '{"email":"agent@example.com","password":"correct-horse-9"}'

TOKEN=...  # access_token from the response
curl -s localhost:8000/customers -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"name":"Priya Sharma","email":"priya@example.com","attributes":{"sip_amount":15000}}'

# agent draft (requires CRM_LLM_API_KEY; Groq/OpenAI-compatible)
curl -s "localhost:8000/agent/customers/<id>/draft" -H "authorization: Bearer $TOKEN" \
  -H 'content-type: application/json' \
  -d '{"instruction":"Follow up on the SIP top-up discussed last call."}'
```

## API

| Route | Purpose |
|---|---|
| `POST /auth/signup` · `POST /auth/login` | JWT issuance; signup is agent-role only |
| `GET/POST /customers` · `GET/PATCH /customers/{id}` | Own customers (admins: all), RLS-scoped |
| `GET/POST /customers/{id}/interactions` | Notes/calls/emails/meetings, RLS via customer |
| `POST /agent/customers/{id}/draft` | Groundedness-gated outreach draft + audit row |

## MCP server — agents use the same door as humans

`fin-crm-mcp` exposes five typed tools (`list_customers`, `get_customer`, `add_customer`, `log_interaction`, `draft_outreach`) over stdio. Every call goes through the HTTP API with the agent's own JWT — RLS, schema bounds, and the groundedness gate apply identically. There is no direct DB path in the MCP layer, so an agent cannot bypass a control a human cannot bypass.

```jsonc
// Claude Desktop / any MCP client
{ "mcpServers": { "fin-crm": {
    "command": "fin-crm-mcp",
    "env": { "FIN_CRM_URL": "http://localhost:8000",
             "FIN_CRM_EMAIL": "agent@example.com",
             "FIN_CRM_PASSWORD": "…" } } } }
```

## Tests — 33 total, no LLM key needed

```bash
uv sync --group dev
uv run pytest tests/test_units.py -q            # 15 offline: gate, auth, schema boundary
# real Postgres (CI: postgres:16 service; local: any instance):
export CRM_TEST_DATABASE_URL=postgresql://crm:crm@localhost:5432/fin_crm
export CRM_TEST_APP_DATABASE_URL=postgresql://crm_app:crm_app@localhost:5432/fin_crm
uv run pytest tests/test_rls_integration.py -q  # 6 SQL-level: isolation, fail-closed, forged owner
uv run pytest tests/test_api_integration.py -q  # 6 end-to-end: JWT→RLS→gate→audit (LLM stubbed)
uv run pytest tests/test_mcp_integration.py -q  # 4 MCP tools end-to-end: no control bypass
```

What the suites prove: cross-agent isolation at SQL and HTTP level, missing-context fail-closed, forged-owner write rejection, admin visibility, signup role-escalation rejection (422), immediate rejection of deleted-user tokens and demoted roles, attributes payload bounds on POST and PATCH, hallucinated draft refused with an `agent.draft.rejected` audit row, grounded draft served with an `agent.draft` audit row.

## Gate benchmark — including the cases the gate fails

52 hand-labeled (context, draft) pairs in [`benchmarks/labeled_pairs.json`](benchmarks/labeled_pairs.json): an **easy** subset (40: 20 grounded, 20 fabrications with foreign vocabulary) and a deliberately **hard** subset (12: 6 fabrications reusing only context tokens while flipping status — "discussed" → "confirmed" — and 6 grounded heavy paraphrases with almost no shared tokens). Regenerate:

```bash
python benchmarks/run_gate_benchmark.py   # writes benchmarks/gate_results.json
```

At the shipped default (0.40):

| Subset | Grounded recall | Fabrications served |
|---|---|---|
| Easy (40 pairs) | 100% | 0% |
| Hard (12 pairs) | 0% (paraphrases refused) | 100% (status-flips pass) |
| Overall (52) | 77% | 23% |

**Read the hard row before trusting the easy row.** A lexical gate cannot see a status flip built from context vocabulary, and it refuses faithful paraphrase that shares no tokens. No threshold fixes both: the sweep trades one against the other (0.40 chosen because it keeps the easy subset perfect while the hard failures are structural, not tunable). That is why the design has two layers:

1. **Serve-time gate** — cheap, deterministic, stops foreign-vocabulary fabrication (the common LLM failure) before it reaches a customer.
2. **Review path** — every refused draft is *retained* in its owner/admin-scoped `audit_log` row (`detail.draft`), so heavy paraphrases can be rescued by review, and served drafts remain attributable. Status-flip fabrications that pass the gate are exactly what the audit trail exists to catch; a semantic checker (e.g. [llm-eval-harness](https://github.com/AshC2004/llm-eval-harness) sentence attribution) is the documented upgrade path, not something a token count can do.

CI contract tests (`tests/test_gate_benchmark.py`) pin both the easy-subset guarantee and the hard-subset limits — if either number moves, the README must move in the same commit. 52 pairs is smoke-scale, not paper-grade; the honest claim is the split, not a single accuracy figure.

## Design notes

- **Why token-overlap groundedness?** It is deterministic, offline-testable, and cheap enough to run on every serve. It catches the failure that matters most in fintech outreach — invented numbers, products, and commitments — without adding a second model to trust. It is a floor, not a proof; the audit log makes every served draft reviewable.
- **Why RLS instead of `WHERE owner_id = …`?** Application filters protect the queries you remembered to write. Policies protect the ones you didn't. The non-owner role means no code path can bypass them.
- **Migrations** are plain SQL applied by `fin_crm.migrate` with a `schema_migrations` ledger — no ORM autogenerate drift.

## License

MIT