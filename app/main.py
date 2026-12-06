import time
import uuid
from typing import Callable, Optional

from fastapi import FastAPI, Header, Response

from app.config import Settings, get_settings
from app.db import get_triage_result, init_db, save_triage_result
from app.llm import classify_ticket
from app.policy import apply_policy
from app.redaction import get_logger, log_safe_triage
from app.resilience import CircuitBreakerState
from app.schemas import TicketIn, TriageResponse

logger = get_logger()


def process_ticket(
    ticket: TicketIn,
    settings: Optional[Settings] = None,
    raw_caller: Optional[Callable[[str, Settings, Optional[str]], str]] = None,
    breaker: Optional[CircuitBreakerState] = None,
    correlation_id: Optional[str] = None,
) -> TriageResponse:
    cfg = settings or get_settings()
    corr_id = correlation_id or uuid.uuid4().hex[:12]
    start = time.perf_counter()

    init_db(cfg.db_path)
    existing = get_triage_result(cfg.db_path, ticket.id)
    if existing is not None:
        replayed = existing.model_copy(update={"correlation_id": corr_id})
        latency_ms = (time.perf_counter() - start) * 1000.0
        log_safe_triage(
            logger,
            ticket_id=replayed.ticket_id,
            correlation_id=corr_id,
            category=replayed.category.value,
            severity=replayed.severity.value,
            needs_human=replayed.needs_human,
            refund_recommended=replayed.refund.recommended,
            refund_amount_inr=replayed.refund.amount_inr,
            degraded=replayed.degraded,
            injection_suspected=replayed.injection_suspected,
            idempotent_replay=True,
            latency_ms=latency_ms,
            reason_codes=replayed.reason_codes,
        )
        return replayed

    llm_result, degraded = classify_ticket(
        ticket, cfg, raw_caller=raw_caller, breaker=breaker
    )
    response = apply_policy(ticket, llm_result, degraded=degraded, settings=cfg)
    response = response.model_copy(update={"correlation_id": corr_id})
    saved = save_triage_result(cfg.db_path, response)

    latency_ms = (time.perf_counter() - start) * 1000.0
    log_safe_triage(
        logger,
        ticket_id=saved.ticket_id,
        correlation_id=corr_id,
        category=saved.category.value,
        severity=saved.severity.value,
        needs_human=saved.needs_human,
        refund_recommended=saved.refund.recommended,
        refund_amount_inr=saved.refund.amount_inr,
        degraded=saved.degraded,
        injection_suspected=saved.injection_suspected,
        idempotent_replay=saved.idempotent_replay,
        latency_ms=latency_ms,
        reason_codes=saved.reason_codes,
    )
    return saved


app = FastAPI(title="Dhaba Support Triage Service", version="1.0.0")


@app.get("/health")
def health():
    cfg = get_settings()
    return {"status": "ok", "llm_mode": cfg.llm_mode}


@app.post("/triage", response_model=TriageResponse)
def triage(
    ticket: TicketIn,
    response: Response,
    x_request_id: Optional[str] = Header(default=None),
) -> TriageResponse:
    result = process_ticket(ticket, correlation_id=x_request_id)
    if result.correlation_id:
        response.headers["X-Request-ID"] = result.correlation_id
    return result
