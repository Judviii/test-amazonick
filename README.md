# Handoff sync

Delivers callback requests from an AI assistant into each company's CRM, safely:
no lost requests, no automatic duplicates where the CRM cannot prevent them, one
company cannot slow down the others, and operators can inspect and recover
requests without creating duplicates by accident.

The design, guarantees, rollout and trade-offs are in [docs/DESIGN.md](docs/DESIGN.md).

## Run it

Requirements: Docker with Compose v2. Nothing else is needed on the host.

```bash
docker compose up --build -d          # postgres, redis, migrate+seed, api, scheduler, 2 workers
```

Everything runs as one Compose project, `handoff-sync`. The app image
(`handoff-sync:latest`) is built once and shared by `migrate`, `api`, `scheduler`
and the workers. Tests use a separate image with dev dependencies.

`migrate` applies the Alembic migrations and creates two demo companies:

| company | CRM | API key |
|---|---|---|
| `acme` | CRM A (idempotency keys, 24 h) | `acme-demo-key` |
| `globex` | CRM B (no idempotency, no lookup) | `globex-demo-key` |

Submit a request (repeat it: the second answer is `200` with the same id):

```bash
curl -s -X POST localhost:8000/v1/handoffs \
  -H 'X-Api-Key: globex-demo-key' -H 'content-type: application/json' \
  -d '{"event_id": "evt-1", "payload": {"customer": "Olena", "phone": "+380501234567"}}'
```

Inspect it as an operator (tokens are scoped to companies):

```bash
TOKEN=$(docker compose exec -T api python -m app.entrypoints.cli \
  issue-operator-token --operator ops-1 --companies globex)
curl -s localhost:8000/v1/operator/companies/globex/handoffs/<handoff_id> \
  -H "Authorization: Bearer $TOKEN"
```

Recovery decisions go to `POST .../handoffs/<id>/decisions` with the version the
operator saw:

```json
{"expected_version": 4, "note": "checked CRM, task absent",
 "decision": {"action": "requeue", "confirmed_absent_in_crm": true}}
```

`action` is `requeue`, `resolve` (with `external_id`) or `cancel`. OpenAPI docs:
<http://localhost:8000/docs>.

Stop everything with `docker compose down -v`.

## Tests

```bash
docker compose --profile test run --rm --build tests
```

This runs migrations on a separate `handoff_test` database (Redis db 1) and then
all tests: unit tests of the domain and adapters, and integration tests against
real Postgres and Redis. Faults are injected deterministically: a fake clock,
scripted CRM faults and test doubles that "kill" or "freeze" a worker at an
exact point. There are no sleeps or timing races in the tests.

Static checks, on the host with [uv](https://docs.astral.sh/uv/):

```bash
uv sync && uv run ruff check . && uv run mypy
```

### Failure scenarios (Part 2)

Each scenario test module starts with the invariant it checks.

| # | Scenario | Tests | Invariant held |
|---|---|---|---|
| 1 | Concurrent submissions of one event | [test_intake.py](tests/integration/test_intake.py) | One handoff and one outbox message per (company, event id); all callers get the same id; another payload under the same id → 409 |
| 2 | Crash after persistence, before scheduling | [test_outbox.py](tests/integration/test_outbox.py) | Persisting *is* scheduling (one transaction). A crash delays or repeats delivery, never loses it |
| 3 | Crash after CRM success, before local completion | [test_crash_after_crm_success.py](tests/integration/test_crash_after_crm_success.py) | CRM A: retry with the same key, exactly one task. CRM A with a possibly expired key (checked again right before the call), and CRM B: no automatic retry, `needs_review` |
| 4 | Worker stalls, loses its lease, resumes | [test_stalled_worker.py](tests/integration/test_stalled_worker.py) | The stale worker cannot overwrite newer state (fencing token); its late answer is kept, and a late confirmation settles a review. **Not held** for CRM B if an operator re-sent the request before the stale call: the test shows the second task |
| 5 | Duplicate or delayed queue delivery | [test_queue_delivery.py](tests/integration/test_queue_delivery.py), [test_lost_messages.py](tests/integration/test_lost_messages.py) | Messages are hints: N copies → one CRM call; late or early copies do nothing; messages of a dead consumer are reclaimed; messages lost by Redis are re-sent for companies whose stream is empty, and one company's backlog does not hide another's loss |
| 6 | Cross-company read or recovery | [test_cross_company.py](tests/integration/test_cross_company.py) | Another company's handoff answers exactly like a missing one (404); a refused action changes nothing |

Also covered: fairness and per-company limits ([test_fairness.py](tests/integration/test_fairness.py)),
operator decisions ([test_operator.py](tests/integration/test_operator.py)), and
ordinary retries and failures ([test_delivery.py](tests/integration/test_delivery.py)).

What is **not** guaranteed, and why, is listed in the design doc. In short: with
CRM B there is no exactly-once. We guarantee at most one *automatic* call per
ambiguous outcome, and a person makes the decision after that.

## Code map

```
app/
  domain/            business rules, no I/O
    handoff.py         lifecycle (state machine) of one request
    policies.py        decisions: admission, retry, idempotency window, delivery, recovery
    events.py, outcomes.py, values.py, company.py, errors.py
  application/       business processes, written against ports
    ports.py           what the processes need (UoW, CRM, throttle, queue, clock)
    processes/         intake, delivery, reconciliation, recovery
  infrastructure/    adapters
    db/                SQLAlchemy Core tables, mapping, repositories, unit of work + outbox
    redis/             stream publisher/consumer, per-company throttle (Lua)
    crm/               fake CRM APIs with injectable faults, adapter to outcomes
    outbox_dispatcher.py, operator_tokens.py, clock.py
  entrypoints/       api (FastAPI), worker, scheduler, cli
  bootstrap.py       composition root
migrations/          Alembic
tests/unit, tests/integration
```

Dependencies point inwards only: `domain` imports nothing from the other layers,
and `application` imports only `domain`.

## Notes and limitations of this exercise

- The fake CRMs live in each worker's memory, so the two workers in Compose have
  separate "CRMs". This does not affect the logic, but external ids can repeat
  across workers.
- `migrate` seeds demo companies. A real deployment would not.
- Metrics, the per-company ingest limit (429), graceful worker shutdown and retention
  jobs are design-only. See "What next" in the design doc.

## Time spent and AI use

About 4 hours, including design discussions, a review pass and the docs. The
history goes step by step: domain, intake and outbox, delivery, throttling,
operator API, fixes from the review, docs. It was built in pair-programming
mode with Claude Code (Anthropic). The AI wrote most of the code and drafts.
Every design decision (Postgres as truth, Redis Streams as transport, no
automatic retry for ambiguous CRM B outcomes, auth model, limits) was discussed
and chosen by the author, and each step was reviewed and committed by hand.
