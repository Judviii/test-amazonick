# Design: making the handoff integration safe to operate

## 1. What was wrong

| Incident | Cause in the original code |
|---|---|
| Duplicate callback tasks | `event_exists` then `insert` is check-then-act: two concurrent submissions both pass. No unique constraint, and `event_id` is not scoped to a company. The worker has no claim, so two deliveries of one message both call the CRM. A crash after the CRM call and before `mark_completed` repeats the call on redelivery. |
| Accepted requests never reach the CRM | `insert` and `publish` are two systems with no transaction between them. A crash in between leaves a row with no message, and a client retry sees "exists" and never publishes. |
| Requests stuck in processing | No lease with an expiry, so nobody owns recovery of work whose worker died. |
| One company delays the others | One FIFO queue. A flood or a slow CRM of one company is head-of-line blocking for all. |
| Operator retries create duplicates | No notion of "outcome unknown", no confirmation step, no protection against two operators (or a double click) acting on the same state. |

## 2. Shape of the solution

- **Postgres is the source of truth**: request state, lease and fencing token,
  history, outbox.
- **Redis Streams are only the delivery channel.** A message says "look at
  handoff X" and carries no state, so duplicate, late or lost messages cannot
  corrupt anything.
- **Business logic sits in the domain layer.** The `Handoff` aggregate holds the
  allowed transitions, policies make the decisions (retry, idempotency window,
  delivery, recovery, admission), and four processes run the flows: intake,
  delivery, reconciliation, recovery. Infrastructure sits behind ports.

**Stack.** FastAPI for the API: a simple, fast async framework that is quick
to build on and easy to integrate into other systems, microservices included
(OpenAPI out of the box, plain HTTP and JSON). SQLAlchemy Core with Alembic for
Postgres, Redis Streams for delivery. The worker and the scheduler are plain
asyncio processes from the same image.

```
API ──tx──▶ handoffs + handoff_events + outbox ──dispatcher──▶ Redis stream per company
                       ▲                                              │ XREADGROUP, COUNT 1 per company
                       └──── lease / fencing / outcome (tx) ◀── worker ──▶ CRM (no tx open)
scheduler: outbox relay · expired-lease recovery · lost-message redelivery
```

## 3. Transaction boundaries and delivery guarantees

| Step | Transaction | Guarantee |
|---|---|---|
| Intake | One tx: `INSERT … ON CONFLICT (company_id, event_id) DO NOTHING`, history row, outbox row | Exactly one handoff per (company, event). A replay with the same payload returns the original id (200). Another payload returns 409. |
| Outbox → Redis | One tx per batch: `SELECT … FOR UPDATE SKIP LOCKED`, `XADD`, mark published | At least once. A crash after `XADD` repeats the batch. Several dispatchers can run. |
| Redis → worker | Consumer group; `XACK` only after the outcome is committed | At least once. A dead consumer's messages are reclaimed (`XAUTOCLAIM`). |
| Start attempt | Short tx, row locked: due? → key still valid? → throttle slot → lease (`lease_token += 1`) | At most one attempt in flight per handoff. Duplicate and early messages do nothing. |
| CRM call | **No transaction open** (timeout 10 s, lease 60 s; config enforces lease ≥ 3 × timeout) | Depends on the CRM, see below |
| Record outcome | Tx with the row locked; applies only if the lease token still matches | A stale worker never overwrites newer state. Its answer is kept as `LateOutcomeObserved`. |

**What reaches the CRM.** The idempotency key is the handoff id, stable across
all retries.

- **CRM A:** at most one task. A retry is sent only while the key still covers
  the first attempt, and this is checked right before each call (§6).
- **CRM B:** at most one *automatic* call per uncertain outcome. After any
  ambiguity (timeout, dropped connection, lost lease) a person decides. We do
  not claim exactly-once: no design can give it without help from the CRM (§7).

**What counts as "retryable".** Only errors where the CRM certainly did nothing:
connection refused, or 503 with `Retry-After` (a real adapter maps 429 the same
way). A timeout or a dropped connection after sending is `Ambiguous`, even if
the CRM most likely did nothing.

## 4. Fairness and backpressure

Per-company limits live on the `companies` row (defaults: 5 req/s, burst 20,
5 calls in flight; the database rejects limits that allow no traffic). A Lua
script in Redis enforces them atomically for all workers: a token bucket plus
a sorted set of in-flight slots that expire with the lease, so a crashed
worker's slot frees itself. Fairness comes from three mechanisms:

1. **One stream per company.** Each read uses `COUNT 1` per stream, so every
   round takes at most one message per company whatever its backlog.
2. **A company at its limits is not read at all.** The worker first asks which
   companies have capacity. A flood waits in its own stream, nobody else waits
   behind it, and no database writes are spent on bouncing messages.
3. **Concurrency inside a worker is bounded by a semaphore.** When it is full,
   the worker stops reading, so pressure stays in Redis.

The capacity check and taking a token are two steps. When another worker wins
the race, the handoff is deferred without spending an attempt.

**Capacity** (200 companies, 100 req/s normally, 1,000 req/s bursts):

- **Intake** writes three small rows per request in one transaction. 1,000/s is
  within one Postgres primary, spread over a few API instances.
- **Delivery.** Normal load needs about 30 calls in flight at 300 ms CRM
  latency; two workers × 25 slots leave headroom. Bursts become backlog in
  Postgres and the per-company streams and drain at each company's agreed rate.
- **Admission control.** Payloads are capped at 16 KB. A per-company ingest
  limit (50 req/s) and a cap on the pending backlog, answering
  `429 Retry-After`, are design-only.

## 5. Company isolation and access

- **Data.** Every handoff belongs to one company, and `event_id` is unique per
  company only. Intake takes the company from the API key, never from the body.
- **Clients** use a static API key per company. Only a SHA-256 hash is stored;
  the keys are random and long, so a slow password hash is not needed.
- **Operators** use a signed token (JWT, HS256) that lists their companies.
  Every read and decision checks that list and that the handoff belongs to the
  company in the URL.
- **A foreign handoff answers 404, exactly like a missing one,** so ids of
  other companies cannot be probed, and a refused action changes nothing.
- **CRM credentials and limits** are per company, so a slow or failing CRM uses
  only its own company's slots.

## 6. When the idempotency key may have expired

`IdempotencyWindow.covers(capabilities, first_attempt_at, at)` is true only if
`at + 1 h < first_attempt_at + 24 h`. `first_attempt_at` survives a requeue,
so the key's age is never reset by accident.

A handoff carries `outcome_unknown`: set when an attempt may have reached the
CRM (timeout, dropped connection, lost lease), cleared only when an operator
confirms the task is absent. The window matters only while it is set; a retry
after a plain 503 is always safe.

- **When a retry is planned:** if it would land outside the window, the
  handoff goes to `needs_review` instead.
- **Right before the call:** checked again, because a retry planned in time can
  still run late (throttling, a backlog, the reconciler was down). If the key
  may be gone, the handoff goes to `needs_review` and the CRM is not called.
- **Operator requeue:** no confirmation is needed if nothing may have reached
  the CRM or the key still covers the first attempt. Otherwise the operator
  must state `confirmed_absent_in_crm`.

## 7. Safe recovery of CRM B's ambiguous outcomes

1. **No automatic retry.** The handoff goes to `needs_review` with the reason
   and its full history: attempts, lease tokens, outcomes.
2. **The operator checks CRM B by hand** (it has no lookup API), then either
   `resolve`s with the task id they found, or `requeue`s with
   `confirmed_absent_in_crm=true`. Without the confirmation the API answers 422.
3. **Every decision carries `expected_version`.** A second click or a second
   operator gets 409. Who decided, and why, is kept in the history.
4. **A late confirmation settles the review on its own.** If the worker that
   lost its lease still receives `Accepted`, its answer closes the review with
   the real external id, also after a requeue that has not been sent yet.

**What this cannot prevent.** A worker that stalled, lost its lease, and
resumes its call after the operator's resend was already sent creates a second
task. Fencing protects our database, not the CRM. A test demonstrates it
(`test_stalled_worker.py`). The stall must outlive the lease and an operator
decision, so it is rare, and the late answer is kept in the history.

Design-only: write our handoff id into a CRM B task field, so operators can
search for it in the CRM's UI.

## 8. Telling a healthy queue from silently lost work

A backlog is not a problem by itself. Work is lost when something is overdue
and nothing is moving it, so alerts are on the age of the oldest unmoved work,
never on queue length. Metrics, labelled by company:

| Signal | Healthy | Lost or stuck → alert |
|---|---|---|
| `outbox_oldest_unpublished_age` | < 1 s | > 60 s: dispatcher down or Redis unreachable |
| `stream_backlog` with `completed_rate` | backlog high, completions ≈ company limit | backlog > 0 and no completions for 5 min: workers stuck |
| `pending_overdue` where the stream is empty | 0 | > 0: messages lost; `redeliveries_total` rising |
| `expired_lease_recoveries_total`, `late_outcome_observed_total` | rare | rising: workers crash or stall, or the lease is too short |
| `needs_review_count`, oldest age | small | SLA breach pages the support rota |
| `accepted − terminal − in-system` | 0 | ≠ 0: a bug |
| CRM outcomes by kind | mostly accepted | ambiguous or retryable spike: CRM degraded |

The reconciler first picks companies with overdue work and an empty stream,
then redelivers only theirs, so one company's backlog cannot hide another's
lost message. Its blind spot: a company whose stream is never empty (constant
traffic). The fix is to compare the overdue handoff with the oldest entry in
that company's stream: if the entry is newer, the handoff's message is gone.

## 9. Rolling out next to the old system

Traffic cannot be paused, old workers run for a while, and old pending requests
exist. `0001_initial` builds a clean schema; the production plan differs.

**Phase 1: expand.**
- Add the new columns to `handoffs`, nullable or with defaults, so old code
  keeps working: `lease_*`, `version`, `attempts`, `next_attempt_at`,
  `first_attempt_at`, `outcome_unknown` (default `false`), and `pipeline`
  (default `1` = old).
- Create `outbox` and `handoff_events`.
- The old `event_id` was checked globally, not per company. Mark duplicate
  `(company_id, event_id)` rows except the earliest `cancelled`, then
  `CREATE UNIQUE INDEX CONCURRENTLY`. From then on, an old API instance that
  races on a duplicate gets a unique violation and answers 500 instead of
  creating a second row; the client's retry then sees "exists".

**Phase 2: new workers and dispatcher first.** They claim only `pipeline = 2`
rows, so they idle until new intake starts.

**Phase 3: new API (rolling).** New instances write `pipeline = 2` with outbox
rows; old ones still write `pipeline = 1` and publish to the old queue. Each row
belongs to one pipeline, so old and new workers never process the same request.

**Phase 4: drain.** Old workers finish the old queue. Unfinished `pipeline = 1`
rows move to `pipeline = 2`, and old statuses are mapped only then. The old
system sent no idempotency keys and kept no attempt history, so a row that may
have been sent (old `processing`) goes to `needs_review` with
`outcome_unknown = true` for **both** CRMs. Rows never consumed from the old
queue go to `pending`. Then stop the old workers.

**Phase 5: contract.** Drop the old queue, make the new columns `NOT NULL`, and
drop `pipeline` in a later release.

**Rollback limits.** Before Phase 3 a code rollback is free. After it, the API
can roll back (rows stay partitioned), but the new workers must keep running
until `pipeline = 2` rows drain: handing them to old workers would bring back
every original bug, so failures are fixed forward. Alembic `downgrade` drops
the outbox and history and is for development only. Phase 5 is the point of no
return.

**Deploying workers.** Graceful shutdown (stop reading, finish in-flight calls,
≤ 10 s) is not implemented yet. Until it is, a deploy turns in-flight CRM B
calls into `needs_review`. It is the first thing to build before production.

## 10. Implemented, design-only, next

**Implemented and tested:** everything in §2–§7, against real Postgres and
Redis: intake with outbox, dispatcher, worker with leases, fencing and late
outcomes, the delivery and recovery policies with the key check before each
call, per-company throttling and fair reading, both reconcilers, the operator
API, the six fault scenarios, and a test of the one duplicate CRM B allows.

**Design-only:** the rollout plan, metrics and alerts, the per-company ingest
limit, retention (time-partitioned `handoff_events`, cleanup of published
outbox rows), cleanup of dead Redis consumers, OIDC/RS256 for operators.

**Next, in order:**
1. Graceful worker shutdown.
2. Metrics and the alerts in §8.
3. Per-company ingest limit.
4. Lost-message detection for companies with constant traffic (§8).
5. Our reference in CRM B tasks.
6. Retention jobs.
7. Lease checks against database time instead of host clocks (today host
   clocks are assumed NTP-synced, with skew far below the lease and key margins).

## 11. Trade-offs

- **Redis Streams with an outbox, instead of Postgres as the queue
  (`SKIP LOCKED` polling).** One more component and a relay, for a real broker
  with consumer groups that maps directly to Kafka (stream per company ≈
  partition key). Safety does not depend on Redis: losing it only delays work.
- **Human review over automatic retries for CRM B.** More operator work, no
  silent duplicates. Late confirmations and the confirmation step keep that
  work small and safe.
- **An expired lease always counts as "outcome unknown".** We cannot tell a
  worker that died before its call from one that died after it, so CRM B goes
  to review even when nothing was sent.
- **Lease tokens and a row lock instead of distributed locks.** Postgres
  already serialises each handoff.
- **SQLAlchemy Core with explicit mapping instead of the ORM.** The domain stays
  plain Python, for about 80 lines of mapping code.
- **"Stream is empty" as the lost-message test, and a capacity check without a
  reservation.** Both are simple; the costs are the blind spot in §8 and an
  occasional extra deferral.
- **Payloads are stored as they come.** They hold customer phone numbers (PII),
  so retention matters for privacy as well as disk space.
