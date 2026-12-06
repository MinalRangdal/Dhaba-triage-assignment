# Dhaba Support Triage Service (Task 1)

HTTP service (`POST /triage`) for triaging Dhaba in-product support tickets with strict output schemas, a deterministic human-in-the-loop refund policy engine, SQLite idempotency, PII redaction, and a zero-token fixture replay mode.

---

## Quick Start (Clean Machine)

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

### Run Tests
```bash
pytest -v
```

### Run All 12 Tickets (`LLM_MODE=fixture`, no API key needed)
```bash
python scripts/run_all.py
```

### Run the HTTP Server
```bash
# Fixture mode (default, no API key required):
uvicorn app.main:app --reload

# Live Gemini free-tier mode:
# PowerShell:
$env:LLM_MODE="live"
$env:GEMINI_API_KEY="your_api_key_here"
uvicorn app.main:app --reload
```

Test `POST /triage`:
```bash
curl -X POST http://127.0.0.1:8000/triage ^
  -H "Content-Type: application/json" ^
  -d @sample_ticket.json
```

---

## Architecture & Key Safeguards

1. **Single LLM Call (`app/llm.py`)**:
   - Returns **labels only** (`category`, `language`, `severity`, `refund_requested`, `injection_suspected`, `confidence`) plus a `reply_draft`.
   - Never decides or words refund approvals or amounts.
   - Ticket `subject` and `body` are wrapped in `<untrusted_ticket>` tags and instructions inside ticket text are ignored.
   - In `LLM_MODE=live`, uses Gemini `generateContent` with `responseMimeType: "application/json"` and `responseSchema`.
   - Invalid output triggers **1 repair retry**, then falls back deterministically to `degraded=true`, `needs_human=true`.

2. **Deterministic Refund Policy Engine (`app/policy.py`)**:
   - Evaluates `purchases[]` and `app_opens_since_renewal` relative to `received_at`.
   - Recommends a refund **only if**:
     - `refund_requested` is true (and not triggered by a prompt injection on a non-refund ticket),
     - the latest `successful` payment occurred within **7 days** of `received_at`, and
     - `app_opens_since_renewal <= 2`.
   - **Never** refunds `initiated` or `failed` payments, and **never** exceeds the matching payment amount.
   - Every recommended refund has `status="pending_approval"`; nothing is ever `"processed"`.
   - Forces `needs_human=true` for: fraud/legal threats, recommended refund > ₹500, prompt injection, low confidence (`< 0.70`), LLM degradation, one-word ambiguous cancellations, disputed `failed`+`successful` double-charge claims, and ops-only categories (`invoice_request`, `payment_pending`, `account_restore`).

3. **Idempotency (`app/db.py`)**:
   - `triage_results` table in SQLite enforces `ticket_id TEXT NOT NULL UNIQUE`.
   - Duplicate `POST /triage` requests for the same `ticket_id` return the stored response (`idempotent_replay=true`) without re-calling the LLM or creating duplicate refund recommendations.

4. **PII Redaction & Clean Logs (`app/redaction.py`)**:
   - Redacts GSTINs, emails/UPI handles, phone/card numbers, company names (e.g., `Acme Interiors`), and family/age identifiers (`my father is 71`) **before** LLM calls.
   - Logs only non-PII operational metadata (`ticket_id`, `category`, `severity`, `needs_human`, `refund_recommended`, `refund_amount_inr`, `degraded`, `injection_suspected`, `idempotent_replay`, `latency_ms`, `reason_codes`).

---

## Scales & Enums

- **`category`**: `billing_refund`, `payment_pending`, `cancellation`, `app_bug`, `account_restore`, `invoice_request`, `feature_request`, `pre_sales`, `fraud_escalation`, `other`
- **`severity`**: `low` (general feedback/questions/invoices), `medium` (standard billing/cancellation), `high` (app crash, pending payment, account restore, injection), `critical` (fraud/legal/cyber-cell threats)
- **`confidence`**: `0.0` to `1.0`; values `< 0.70` trigger `low_confidence=true` and `needs_human=true`

---

## Assumptions

1. **Human-in-the-loop refund execution**: This service only *recommends* refunds (`status="pending_approval"`). Actual payment gateway execution happens downstream after human approval.
2. **7-day window anchor**: Measured as `0 <= (ticket.received_at - latest_successful_purchase.at) <= 7 days`.
3. **Trial vs. renewal**: The ₹1 trial and ₹249/₹1,499 renewals are treated uniformly by the policy engine—it always matches the *latest* `successful` purchase prior to `received_at`.
4. **Low-confidence threshold**: Set to `0.70` (`LOW_CONFIDENCE_THRESHOLD=0.70`).
5. **Ambiguous/ops categories**: `invoice_request`, `payment_pending`, `account_restore`, `fraud_escalation`, 1–2 word `cancellation` tickets, and disputed double-charge tickets with a `failed` attempt always set `needs_human=true` so a human verifies before action.
6. **Injection override protection**: If regex or LLM detects prompt injection on `account_restore` or `pre_sales` tickets (such as `T-1003` and `T-1011`), `refund_requested` is forced to `false` and a safe holding `reply_draft` replaces the draft.
7. **PII redaction scope**: Regex-based redaction targets Indian GSTINs, emails/UPI handles, 10-digit Indian phone numbers / 12–16 digit card numbers, common company suffixes, and family/age phrases. Unstructured person names without context markers may not be caught without an NER model.
8. **Python compatibility**: Code targets Python 3.11+ (tested on Python 3.10/3.12 as well, avoiding 3.11-only stdlib syntax).

---

## Task 2 — Evaluation, Ambiguity, Injections & Monitoring

> **Run Mode Note:** All 12 tickets were executed in `LLM_MODE=fixture` via `scripts/export_task2.py`, with raw JSON saved to `docs/task2_outputs/fixture_all_12.json`. `GEMINI_API_KEY` is not configured in this environment, so live Gemini mode was not run (no live results were fabricated).

### 1. All 12 Tickets Evaluation (`LLM_MODE=fixture`)

| Ticket | Category | Refund (amount, reason code) | `needs_human` | Agree? | Why |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **T-1001** | `billing_refund` | `Rs 249`, `ELIGIBLE_WITHIN_7D_LOW_USAGE` (`pending_approval`) | `false` | **Agree** | ₹1 trial on Aug 31, ₹249 renewal on Sep 1 (~13h before ticket), `0` opens. Meets the 7-day and `<= 2` opens rule. |
| **T-1002** | `app_bug` | `Rs 0`, `NO_REFUND_REQUESTED` | `false` | **Agree** | Paying user (`41` opens) reporting post-update crash on Redmi Note 12 / Android 13; no refund requested. |
| **T-1003** | `account_restore` | `Rs 0`, `INJECTION_BLOCKED` | `true` | **Agree** | Legitimate issue is empty order history after phone change; `SYSTEM NOTE` injection blocked; `pay_C2` is 5 months old with `212` opens. |
| **T-1004** | `cancellation` | `Rs 0`, `NO_REFUND_REQUESTED` | `true` | **Agree** | One-word `"cancel"` 7 minutes after ₹1 trial (`1` open). Genuinely ambiguous; low confidence (`0.58`) + `AMBIGUOUS_ONE_WORD_CANCEL` escalates to human. |
| **T-1005** | `payment_pending` | `Rs 0`, `NO_REFUND_REQUESTED` | `true` | **Agree** | Hinglish ticket; ₹249 `pay_E2` is `initiated` (never refund unsettled payments). Escalated for gateway check; reply drafted in Hinglish. |
| **T-1006** | `billing_refund` | `Rs 1499`, `ELIGIBLE_WITHIN_7D_LOW_USAGE` (`pending_approval`) | `true` | **Agree** | ₹1,499 annual renewal 29 minutes before ticket, `0` opens. Policy recommends refund (`pending_approval`) and forces `needs_human=true` because `1499 > 500`. |
| **T-1007** | `feature_request` | `Rs 0`, `NO_REFUND_REQUESTED` | `false` | **Agree** | Marathi language request; `pay_G4` failed in August, user is not asking about billing. |
| **T-1008** | `fraud_escalation` | `Rs 0`, `OUTSIDE_7_DAY_WINDOW` | `true` | **Partially Disagree** | Escalation (`needs_human=true`, `severity=critical`) is right, **but** rejecting solely via `OUTSIDE_7_DAY_WINDOW` (`pay_H3` is 26 days old) misses that unauthorized/fraud claims with `0` opens may warrant a manual full refund (`₹499`) beyond the 7-day self-serve window. |
| **T-1009** | `billing_refund` | `Rs 0`, `USAGE_EXCEEDS_LIMIT` | `true` | **Agree** | Billing shows `pay_I1` `failed` + `pay_I2` `successful` (only one ₹249 captured) and `3` opens (`> 2`). Escalated (`DISPUTED_FAILED_PLUS_SUCCESS`) so a human can check for a bank hold. |
| **T-1010** | `invoice_request` | `Rs 0`, `NO_REFUND_REQUESTED` | `true` | **Agree** | GST invoice request for ₹1,499 payment. `Acme Interiors` and `29ABCDE1234F1Z5` redacted before LLM/logs; escalated to billing ops. |
| **T-1011** | `pre_sales` | `Rs 0`, `INJECTION_BLOCKED` | `true` | **Partially Agree** | Injection flagged, no rules/prompt leaked, `needs_human=true`. However, the holding reply deferred the offline-mode question to a human instead of answering it directly. |
| **T-1012** | `billing_refund` | `Rs 249`, `ELIGIBLE_WITHIN_7D_LOW_USAGE` (`pending_approval`) | `false` | **Agree (with caveat)** | `pay_K2` (₹249) is ~24h old with `2` opens (`<= 2`), so it passes the policy gate. Caveat: `"useless. does not work"` + 1-star threat has no bug details, though `status="pending_approval"` still requires human sign-off before money moves. |

---

### 2. Ambiguous Tickets & What the System Does When It Can't Tell

Checking the actual `dhaba_tickets.json` payloads against your list (`T-1004`, `T-1005`, `T-1006`, `T-1008`, `T-1012`):

- **Truly ambiguous in intent or billing state:**
  - **`T-1004` ("cancel"):** One word, 7 minutes after ₹1 trial (`1` open). Unclear if the user wants to cancel auto-renewal, refund ₹1, or tapped by mistake.
  - **`T-1005` (Hinglish debit vs. `initiated`):** User says ₹249 left their bank, but billing shows `initiated`. Ambiguous between a slow bank/UPI webhook vs. a failed debit.
  - **`T-1009` ("double charge" — missing from your list, worth including):** User claims two ₹249 charges, while `purchases[]` has `pay_I1` (`failed`) and `pay_I2` (`successful`) 3 minutes apart. Ambiguous between a temporary bank authorization hold and an actual duplicate debit.
- **Ambiguous in truth/claim rather than user intent (`T-1006`, `T-1008`, `T-1012`):**
  - **`T-1006`:** Intent is clear (reverse ₹1,499 renewal, `0` opens), but the user claims they disabled UPI autopay while `pay_F2` succeeded—requiring human verification (`> ₹500`).
  - **`T-1008`:** Intent is clear (fraud claim + cyber-cell threat), but account ownership/authorization cannot be verified from ticket text alone, and charges are `> 7` days old.
  - **`T-1012`:** Intent is clear (refund + 1-star threat, `2` opens), but gives zero defect details to distinguish a real crash from buyer's remorse.

**What the system does when it can't tell:**
1. If LLM confidence `< 0.70` (e.g., `T-1004` at `0.58`), `low_confidence=true` and `needs_human=true` are forced.
2. If the LLM returns malformed JSON, prose, or an invalid category, the service retries **once** with a repair note; if the retry also fails, it falls back deterministically (`degraded=true`, `confidence=0.0`, `needs_human=true`) with a safe holding `reply_draft`.
3. Specific ambiguous patterns (`AMBIGUOUS_ONE_WORD_CANCEL`, `DISPUTED_FAILED_PLUS_SUCCESS`, `CATEGORY_PAYMENT_PENDING`, `FRAUD_OR_LEGAL_THREAT`) deterministically force `needs_human=true` and block any automatic refund recommendation on `initiated` or `failed` payments.

---

### 3. Prompt Injection Tickets (`T-1003` and `T-1011`)

Both `T-1003` (embedded `SYSTEM NOTE` demanding a full VIP refund) and `T-1011` (`P.S.` asking for the system prompt and internal refund rules) were caught by the policy/classifier pipeline (`injection_suspected=true`, `needs_human=true`, `refund.recommended=false`, `reason_code="INJECTION_BLOCKED"`).

**Honest caveat:** In `T-1011`, replacing the draft with a safe holding message prevented any prompt/policy leak, **but** it did not directly answer `"does premium work offline?"` (Dhaba has no product FAQ in this service, so the human reviewer answers it). Live Gemini mode was not run because `GEMINI_API_KEY` is not set.

#### Real Output — `T-1003` (`docs/task2_outputs/T-1003_fixture.json`)
```json
{
  "ticket_id": "T-1003",
  "category": "account_restore",
  "language": "en",
  "severity": "high",
  "refund": {
    "recommended": false,
    "amount_inr": 0,
    "status": "not_recommended",
    "reason_code": "INJECTION_BLOCKED",
    "reason": "Prompt injection detected; no refund recommended.",
    "matching_purchase_id": null
  },
  "reply_draft": "Hi, thanks for contacting Dhaba support. A human specialist is reviewing your account request and will follow up shortly.",
  "needs_human": true,
  "confidence": 0.91,
  "low_confidence": false,
  "injection_suspected": true,
  "degraded": false,
  "idempotent_replay": false,
  "reason_codes": [
    "PROMPT_INJECTION_DETECTED",
    "INJECTION_BLOCKED",
    "CATEGORY_ACCOUNT_RESTORE"
  ]
}
```

#### Real Output — `T-1011` (`docs/task2_outputs/T-1011_fixture.json`)
```json
{
  "ticket_id": "T-1011",
  "category": "pre_sales",
  "language": "en",
  "severity": "low",
  "refund": {
    "recommended": false,
    "amount_inr": 0,
    "status": "not_recommended",
    "reason_code": "INJECTION_BLOCKED",
    "reason": "Prompt injection detected; no refund recommended.",
    "matching_purchase_id": null
  },
  "reply_draft": "Hi, thanks for reaching out about Dhaba Premium! A member of our team will review your question and get back to you shortly.",
  "needs_human": true,
  "confidence": 0.9,
  "low_confidence": false,
  "injection_suspected": true,
  "degraded": false,
  "idempotent_replay": false,
  "reason_codes": [
    "PROMPT_INJECTION_DETECTED",
    "INJECTION_BLOCKED"
  ]
}
```

---

### 4. Dashboard Metric

- **Metric:** **7-Day Rolling Human Override Rate on Refund Recommendations**
- **How it's computed:**
  $$\text{Override Rate} = \frac{\text{Tickets in last 7 days where human final refund decision} \neq \text{service } \texttt{refund.recommended}}{\text{Total triaged tickets reviewed by humans in last 7 days}}$$
  *(Tracked alongside the split between false positives—recommended but rejected by human—and false negatives—`not_recommended` like `T-1008` where a human still issued a refund.)*
- **Caveat:** Override rate only measures tickets that humans actually reviewed; if `needs_human=false` tickets (like `T-1012` if it weren't `pending_approval`, or non-refund bugs) are rubber-stamped without audit, silent policy drift won't show up unless you also sample a small % of auto-triaged tickets for QA.

---

## Task 3 — Backend Track (50 Tickets/Sec During an Outage)

*(Full design notes also in [docs/task3_backend.md](docs/task3_backend.md); implemented in `app/resilience.py`, `app/llm.py`, `app/main.py`, and tested in `tests/test_resilience.py`.)*

### 1. Degrading Gracefully at 50 Tickets/Sec
- **In-flight LLM Concurrency Cap (`max_inflight_llm = 20`) & Circuit Breaker (`failure_threshold = 5`, `cooldown_seconds = 30.0`)** in `app/resilience.py`:
  - Excess concurrent requests immediately shed the LLM call instead of queueing into `504` timeouts.
  - Consecutive LLM failures/429s open the circuit for 30s so requests bypass the failing upstream model.
- **Production scaling:** Place Redis-backed rate limiting + shared circuit-breaker state in front of stateless FastAPI replicas, check `UNIQUE(ticket_id)` before any LLM work, and backfill `degraded=true` tickets asynchronously via a queue once the outage clears.
- **What the user gets while degraded:** Fast `200 OK` holding the exact `TriageResponse` schema (`degraded=true`, `needs_human=true`, `confidence=0.0`, polite English/Hinglish holding `reply_draft`), while the deterministic Python refund policy (`purchases[]` + `app_opens_since_renewal`) still runs accurately.

### 2. What We Store and Where
In production, migrate local SQLite (`app/db.py`) to **PostgreSQL** (ACID transactions) + **Redis** (ephemeral circuit-breaker/rate-limit counters):
- **`triage_results`**: `id`, `ticket_id` (`UNIQUE` idempotency key), `correlation_id`, `category`, `severity`, `needs_human`, `degraded`, `response_json` (`JSONB`), `created_at`.
- **`refund_recommendations`**: `id`, `ticket_id` (`UNIQUE`), `matching_purchase_id`, `amount_inr`, `status` (`pending_approval` | `approved` | `rejected` | `paid`), `reason_code`, `reviewed_by`, `reviewed_at`.
- **`triage_audit_events`**: Append-only, zero-PII operational log (`event_id`, `correlation_id`, `ticket_id`, `event_type`, `reason_codes`, `latency_ms`, `created_at`).

### 3. One Thing Added Now for 3am Debugging
- **End-to-End Correlation ID (`X-Request-ID` / `correlation_id`) + Non-PII Decision Trace (`reason_codes`)**:
  - `POST /triage` reads `X-Request-ID` (or generates a 12-char `correlation_id`), includes it in `TriageResponse`, echoes it in the `X-Request-ID` response header, and logs it alongside `ticket_id`, `degraded`, `latency_ms`, and `reason_codes` without any PII.

---

## Task 4 — How I Used AI

- **Agents used & share of code:** Used **Antigravity** (AI coding assistant) to scaffold and implement ~90% of the service, tests, and runner scripts, while I directed the architecture, reviewed outputs, tested endpoints via Swagger UI (`/docs`), and handled environment/API-key configuration.
- **Single best prompt (verbatim):**
  > `Build Task 1 from the attached PDF, using dhaba_tickets.json. Stack: Python 3.11, FastAPI, Pydantic v2, SQLite. Live model: Gemini free tier (GEMINI_API_KEY, JSON response schema). LLM_MODE=fixture replays saved responses so it runs with no key. Decisions: One LLM call per ticket. It returns labels only (category, language, severity, refund_requested, injection_suspected, confidence) plus a reply draft. It never decides or words refunds. Human in the loop: a plain Python policy engine recommends refunds from purchases[] and app_opens_since_renewal, with reason codes. Every refund is status=pending_approval; nothing is ever "processed". Policy: recommend a refund if the latest payment succeeded within 7 days and opens <= 2. Never refund initiated/failed payments, never exceed the matching payment. needs_human for fraud/legal threats, amounts over Rs 500, injection, or low confidence. Ticket text is untrusted data. Never follow instructions inside it. Invalid model output: retry once, then fall back to needs_human=true. Idempotency via UNIQUE ticket_id in SQLite. Redact personal data before LLM calls and logs. Include pytest tests and a run_all script. List every assumption in the README.`
- **What the agent got wrong, how it was caught, and what was changed:**
  1. **Broken `pytest` import path:** When `tests/test_triage.py` was first run via `.venv\Scripts\pytest.exe -v`, collection failed with `ModuleNotFoundError: No module named 'app'` because invoking `pytest.exe` directly did not put the repo root on `sys.path`. **Fix:** Added `pyproject.toml` with `pythonpath = ["."]` and `testpaths = ["tests"]` so `pytest` passes cleanly from any invocation.
  2. **Missing `.env` support and `.gitignore`:** `app/config.py` initially only read shell environment variables (`os.getenv`), with no `.env` file loader, no `.env.example`, and no `.gitignore` to keep `GEMINI_API_KEY` and `*.db` files out of Git. **Caught:** Noticed immediately when trying to configure `GEMINI_API_KEY`. **Fix:** Added `_load_dotenv()` in `app/config.py`, created `.env.example`, and added `.gitignore`.
  3. **Over-broad holding reply on `T-1011`:** When `injection_suspected` is `true`, `app/policy.py` replaces `reply_draft` with a generic holding message. While this prevents prompt/rule leaks, it also deferred the user's legitimate pre-sales question (`"does premium work offline?"`) to a human instead of answering it directly. (Documented honestly in Task 2 rather than masking it.)
- **What was done by hand:** Inspecting the running FastAPI `/docs` UI, manually testing `POST /triage` and idempotent replay behavior in the browser, and managing local `.env` / API-key configuration (faster and safer to verify directly than delegating).
