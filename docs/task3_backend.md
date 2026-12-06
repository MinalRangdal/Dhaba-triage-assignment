# Task 3 — Backend Track (50 Tickets/Sec During an Outage)

> **Note:** Kept in `docs/task3_backend.md` so `README.md` remains untouched per instructions.

---

## 1. Degrading Gracefully at 50 Tickets/Sec (Instead of Falling Over)

At 50 req/s (`3,000 req/min`), calling an external LLM synchronously on every request will exhaust free-tier/API rate limits (`429`), pile up waiting threads/sockets, and cause cascading `504` timeouts.

### Changes Implemented in the Service (`app/resilience.py`, `app/llm.py`)
1. **In-Flight LLM Concurrency Cap (`max_inflight_llm = 20`)**:
   - Before calling Gemini, `try_acquire_llm_slot()` checks how many LLM requests are currently in flight.
   - If `>= 20` requests are already waiting on the LLM, excess requests **immediately shed** the LLM call (zero queue buildup) and drop into deterministic degradation.
2. **Circuit Breaker (`failure_threshold = 5`, `cooldown_seconds = 30.0`)**:
   - If 5 consecutive LLM calls fail (timeouts, `429`, `5xx`, or invalid JSON after retry), the circuit opens for 30 seconds.
   - While open, requests skip the LLM completely—protecting both our latency budget and the downstream provider.
3. **Production Scaling Beyond a Single Process**:
   - Put Redis-backed token-bucket rate limiting + shared circuit-breaker state in front of stateless FastAPI replicas, plus an async background queue (e.g., SQS/Redis Streams) to re-enrich `degraded=true` tickets with LLM drafts once the outage clears.
   - Keep `POST /triage` fast and idempotent by checking `UNIQUE(ticket_id)` before any LLM work.

### What the User / Support Tool Gets While Degraded
- **Fast `200 OK` (no `502`/`504` failures):** `TriageResponse` still holds its exact JSON schema.
- **Deterministic money policy still works:** `evaluate_refund()` runs in pure Python on `purchases[]` + `app_opens_since_renewal`, so eligible refunds (`T-1001`, `T-1012`) are still queued as `status="pending_approval"` and `initiated`/`failed` payments (`T-1005`, `T-1009`) are still blocked.
- **Safe escalation & holding reply:** `degraded=true`, `needs_human=true`, `confidence=0.0`, `reason_codes` includes `LLM_DEGRADED_FALLBACK`, and `reply_draft` returns a polite language-matched holding reply (English or Hinglish).

---

## 2. What We Store and Where

In production, move from local SQLite (`app/db.py`) to **PostgreSQL** (ACID transactions for idempotency and money) + **Redis** (ephemeral circuit-breaker / rate-limit counters).

### Tables (PostgreSQL)

1. **`triage_results`** *(Idempotency & Triage State)*
   | Column | Type | Notes |
   | :--- | :--- | :--- |
   | `id` | `BIGSERIAL PK` | Internal row ID |
   | `ticket_id` | `TEXT NOT NULL UNIQUE` | Idempotency key (`T-1001`, etc.) |
   | `correlation_id` | `TEXT NOT NULL` | Request trace ID |
   | `category` | `TEXT NOT NULL` | Enum value |
   | `severity` | `TEXT NOT NULL` | Enum value |
   | `needs_human` | `BOOLEAN NOT NULL` | Queue routing flag |
   | `degraded` | `BOOLEAN NOT NULL` | True if LLM was shed/failed (enables async backfill) |
   | `response_json` | `JSONB NOT NULL` | Exact `TriageResponse` payload |
   | `created_at` | `TIMESTAMPTZ NOT NULL` | UTC timestamp |

2. **`refund_recommendations`** *(Human-in-the-Loop Money Ledger)*
   | Column | Type | Notes |
   | :--- | :--- | :--- |
   | `id` | `BIGSERIAL PK` | Internal row ID |
   | `ticket_id` | `TEXT NOT NULL UNIQUE` | Prevents duplicate refund recommendations |
   | `matching_purchase_id` | `TEXT` | Purchase ID from `purchases[]` |
   | `amount_inr` | `INTEGER NOT NULL` | Never exceeds `matching_purchase_id` amount |
   | `status` | `TEXT NOT NULL` | `pending_approval` \| `approved` \| `rejected` \| `paid` |
   | `reason_code` | `TEXT NOT NULL` | Policy reason code |
   | `reviewed_by` | `TEXT` | Human agent ID (null until reviewed) |
   | `reviewed_at` | `TIMESTAMPTZ` | Review timestamp |

3. **`triage_audit_events`** *(Append-Only Operational Trace, Zero PII)*
   | Column | Type | Notes |
   | :--- | :--- | :--- |
   | `event_id` | `BIGSERIAL PK` | Event ID |
   | `correlation_id` | `TEXT NOT NULL` | Links HTTP request, logs, and DB row |
   | `ticket_id` | `TEXT NOT NULL` | Ticket reference |
   | `event_type` | `TEXT NOT NULL` | `TRIAGED`, `IDEMPOTENT_REPLAY`, `CIRCUIT_OPEN_DEGRADED`, `HUMAN_APPROVED` |
   | `reason_codes` | `TEXT[] NOT NULL` | Decision trace codes |
   | `latency_ms` | `DOUBLE PRECISION NOT NULL` | End-to-end processing time |
   | `created_at` | `TIMESTAMPTZ NOT NULL` | UTC timestamp |

*(Note: Raw ticket `subject`/`body` are not stored in audit logs; if stored for agent UI, they live in a separate encrypted/TTL-bounded `ticket_payloads` store.)*

---

## 3. One Thing Added Now for 3am Debugging

**End-to-End Correlation ID (`X-Request-ID` / `correlation_id`) + Non-PII Decision Trace (`reason_codes`).**

- Implemented in `app/main.py`, `app/schemas.py`, and `app/redaction.py`:
  - Every `POST /triage` request reads `X-Request-ID` (or generates a 12-char `correlation_id`), attaches it to `TriageResponse.correlation_id`, echoes it in the `X-Request-ID` response header, and logs it alongside `ticket_id`, `degraded`, `latency_ms`, and `reason_codes`.
  - At 3am, an on-call engineer can trace any single slow or degraded ticket across load balancer → FastAPI logs → circuit breaker → DB without ever exposing user PII in log aggregators.
