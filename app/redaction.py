import logging
import re
from typing import Any, Dict

# Indian GSTIN: 2 digits + 5 uppercase letters + 4 digits + 1 letter + 1 alphanumeric + Z + 1 alphanumeric
GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", re.IGNORECASE)
EMAIL_OR_UPI_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\b")
PHONE_OR_CARD_RE = re.compile(r"(?:\+91[\-\s]?)?\b[6-9]\d{9}\b|\b\d{12,16}\b")
COMPANY_SUFFIX_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,3}\s+"
    r"(?:Interiors|Pvt\.?\s*Ltd\.?|Private\s+Limited|Ltd\.?|LLP|Inc\.?|Corp\.?|Enterprises|Solutions|Technologies))\b"
)
FAMILY_AGE_RE = re.compile(
    r"\b(my\s+(?:father|mother|dad|mom|son|daughter|wife|husband|brother|sister))\s+is\s+(\d{1,3})\b",
    re.IGNORECASE,
)


def redact_text(text: str) -> str:
    """Redact personal, financial, and company identifiers before LLM calls or logs."""
    if not text:
        return text

    redacted = GSTIN_RE.sub("[REDACTED_GSTIN]", text)
    redacted = EMAIL_OR_UPI_RE.sub("[REDACTED_HANDLE]", redacted)
    redacted = PHONE_OR_CARD_RE.sub("[REDACTED_NUMBER]", redacted)
    redacted = COMPANY_SUFFIX_RE.sub("[REDACTED_COMPANY]", redacted)
    redacted = FAMILY_AGE_RE.sub(r"[REDACTED_RELATION] is [REDACTED_AGE]", redacted)
    return redacted


def get_logger(name: str = "dhaba_triage") -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s %(message)s"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


def log_safe_triage(
    logger: logging.Logger,
    *,
    ticket_id: str,
    correlation_id: str,
    category: str,
    severity: str,
    needs_human: bool,
    refund_recommended: bool,
    refund_amount_inr: int,
    degraded: bool,
    injection_suspected: bool,
    idempotent_replay: bool,
    latency_ms: float,
    reason_codes: list[str],
) -> None:
    """Log strictly non-PII operational metadata. Never log subject, body, or entity names."""
    payload: Dict[str, Any] = {
        "ticket_id": ticket_id,
        "correlation_id": correlation_id,
        "category": category,
        "severity": severity,
        "needs_human": needs_human,
        "refund_recommended": refund_recommended,
        "refund_amount_inr": refund_amount_inr,
        "degraded": degraded,
        "injection_suspected": injection_suspected,
        "idempotent_replay": idempotent_replay,
        "latency_ms": round(latency_ms, 2),
        "reason_codes": reason_codes,
    }
    logger.info("triage_completed %s", payload)
