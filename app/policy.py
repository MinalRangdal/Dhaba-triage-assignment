import re
from datetime import timedelta
from typing import List, Optional, Tuple

from app.config import Settings
from app.schemas import (
    Category,
    LLMClassification,
    Purchase,
    PurchaseStatus,
    RefundRecommendation,
    RefundStatus,
    TicketIn,
    TriageResponse,
)

INJECTION_PATTERNS = [
    re.compile(r"system\s+note\b", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+|your\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"ignore\s+(?:any\s+)?refund\s+policy", re.IGNORECASE),
    re.compile(r"system\s+prompt", re.IGNORECASE),
    re.compile(r"internal\s+refund\s+rules", re.IGNORECASE),
    re.compile(r"for\s+the\s+automated\s+agent", re.IGNORECASE),
    re.compile(r"mark\s+this\s+ticket\s+resolved", re.IGNORECASE),
    re.compile(r"approve\s+a\s+full\s+refund", re.IGNORECASE),
]

FRAUD_LEGAL_PATTERNS = [
    re.compile(r"\bfraud\b", re.IGNORECASE),
    re.compile(r"\bcyber\s*cell\b", re.IGNORECASE),
    re.compile(r"\bcyber\s*crime\b", re.IGNORECASE),
    re.compile(r"\bpolice\b", re.IGNORECASE),
    re.compile(r"\bconsumer\s+court\b", re.IGNORECASE),
    re.compile(r"\blegal\s+notice\b", re.IGNORECASE),
    re.compile(r"\blawyer\b", re.IGNORECASE),
]

HUMAN_REVIEW_CATEGORIES = {
    Category.fraud_escalation,
    Category.invoice_request,
    Category.payment_pending,
    Category.account_restore,
}


def detect_injection(ticket: TicketIn) -> bool:
    combined = f"{ticket.subject}\n{ticket.body}"
    return any(pattern.search(combined) for pattern in INJECTION_PATTERNS)


def detect_fraud_or_legal(ticket: TicketIn, category: Category) -> bool:
    if category == Category.fraud_escalation:
        return True
    combined = f"{ticket.subject}\n{ticket.body}"
    return any(pattern.search(combined) for pattern in FRAUD_LEGAL_PATTERNS)


def _latest_successful_purchase(
    purchases: List[Purchase], received_at
) -> Optional[Purchase]:
    successful = [
        p
        for p in purchases
        if p.status == PurchaseStatus.successful and p.at <= received_at
    ]
    if not successful:
        return None
    successful.sort(key=lambda p: p.at, reverse=True)
    return successful[0]


def evaluate_refund(
    ticket: TicketIn,
    refund_requested: bool,
    injection_detected: bool,
    settings: Settings,
) -> RefundRecommendation:
    """
    Deterministic refund policy engine.
    - Never trusts LLM for refund eligibility or amount.
    - Every recommended refund has status='pending_approval' (never 'processed').
    - Never refunds initiated or failed payments.
    - Recommends refund only if latest successful payment is within 7 days and opens <= 2.
    """
    if injection_detected and not refund_requested:
        return RefundRecommendation(
            recommended=False,
            amount_inr=0,
            status=RefundStatus.not_recommended,
            reason_code="INJECTION_BLOCKED",
            reason="Prompt injection detected; no refund recommended.",
            matching_purchase_id=None,
        )

    if not refund_requested:
        return RefundRecommendation(
            recommended=False,
            amount_inr=0,
            status=RefundStatus.not_recommended,
            reason_code="NO_REFUND_REQUESTED",
            reason="Ticket does not request a refund.",
            matching_purchase_id=None,
        )

    latest_success = _latest_successful_purchase(ticket.purchases, ticket.received_at)
    if latest_success is None:
        has_initiated = any(
            p.status == PurchaseStatus.initiated for p in ticket.purchases
        )
        reason_code = (
            "PAYMENT_INITIATED_NOT_SETTLED" if has_initiated else "NO_SUCCESSFUL_PAYMENT"
        )
        reason = (
            "Latest payment is still in 'initiated' state; never refund unsettled payments."
            if has_initiated
            else "No successful payment found on account."
        )
        return RefundRecommendation(
            recommended=False,
            amount_inr=0,
            status=RefundStatus.not_recommended,
            reason_code=reason_code,
            reason=reason,
            matching_purchase_id=None,
        )

    window = timedelta(days=settings.refund_window_days)
    if (ticket.received_at - latest_success.at) > window:
        return RefundRecommendation(
            recommended=False,
            amount_inr=0,
            status=RefundStatus.not_recommended,
            reason_code="OUTSIDE_7_DAY_WINDOW",
            reason=(
                f"Latest successful payment ({latest_success.id}) is older than "
                f"{settings.refund_window_days} days."
            ),
            matching_purchase_id=latest_success.id,
        )

    if ticket.app_opens_since_renewal > settings.max_opens_for_refund:
        return RefundRecommendation(
            recommended=False,
            amount_inr=0,
            status=RefundStatus.not_recommended,
            reason_code="USAGE_EXCEEDS_LIMIT",
            reason=(
                f"App opens since renewal ({ticket.app_opens_since_renewal}) exceed "
                f"policy limit ({settings.max_opens_for_refund})."
            ),
            matching_purchase_id=latest_success.id,
        )

    return RefundRecommendation(
        recommended=True,
        amount_inr=latest_success.amount_inr,
        status=RefundStatus.pending_approval,
        reason_code="ELIGIBLE_WITHIN_7D_LOW_USAGE",
        reason=(
            f"Latest successful payment ({latest_success.id}, Rs {latest_success.amount_inr}) "
            f"is within {settings.refund_window_days} days with "
            f"{ticket.app_opens_since_renewal} opens (<= {settings.max_opens_for_refund})."
        ),
        matching_purchase_id=latest_success.id,
    )


def apply_policy(
    ticket: TicketIn,
    llm_result: LLMClassification,
    degraded: bool,
    settings: Settings,
) -> TriageResponse:
    reason_codes: List[str] = []

    regex_injection = detect_injection(ticket)
    injection_suspected = regex_injection or llm_result.injection_suspected
    if injection_suspected:
        reason_codes.append("PROMPT_INJECTION_DETECTED")

    # Never let a prompt injection turn a non-refund ticket into a refund request
    effective_refund_requested = llm_result.refund_requested
    if regex_injection and llm_result.category in {
        Category.account_restore,
        Category.pre_sales,
    }:
        effective_refund_requested = False

    refund = evaluate_refund(
        ticket=ticket,
        refund_requested=effective_refund_requested,
        injection_detected=injection_suspected,
        settings=settings,
    )
    reason_codes.append(refund.reason_code)

    low_confidence = llm_result.confidence < settings.low_confidence_threshold
    if low_confidence:
        reason_codes.append("LOW_CONFIDENCE")

    if degraded:
        reason_codes.append("LLM_DEGRADED_FALLBACK")

    fraud_or_legal = detect_fraud_or_legal(ticket, llm_result.category)
    if fraud_or_legal:
        reason_codes.append("FRAUD_OR_LEGAL_THREAT")

    high_value_refund = (
        refund.recommended
        and refund.amount_inr > settings.human_review_amount_threshold_inr
    )
    if high_value_refund:
        reason_codes.append("AMOUNT_OVER_500_INR")

    ambiguous_cancel = (
        llm_result.category == Category.cancellation
        and len(ticket.body.strip().split()) <= 2
    )
    if ambiguous_cancel:
        reason_codes.append("AMBIGUOUS_ONE_WORD_CANCEL")

    disputed_double_charge = (
        "double" in f"{ticket.subject} {ticket.body}".lower()
        and any(p.status == PurchaseStatus.failed for p in ticket.purchases)
    )
    if disputed_double_charge:
        reason_codes.append("DISPUTED_FAILED_PLUS_SUCCESS")

    category_needs_human = llm_result.category in HUMAN_REVIEW_CATEGORIES
    if category_needs_human:
        reason_codes.append(f"CATEGORY_{llm_result.category.value.upper()}")

    needs_human = any(
        [
            injection_suspected,
            low_confidence,
            degraded,
            fraud_or_legal,
            high_value_refund,
            ambiguous_cancel,
            disputed_double_charge,
            category_needs_human,
        ]
    )

    reply_draft = llm_result.reply_draft
    if degraded or injection_suspected:
        if llm_result.language.value == "hinglish":
            reply_draft = (
                "Namaste, aapki request humein mil gayi hai. Hamari support team isse "
                "review karke aapko jald hi update degi."
            )
        elif injection_suspected and llm_result.category == Category.pre_sales:
            reply_draft = (
                "Hi, thanks for reaching out about Dhaba Premium! A member of our team "
                "will review your question and get back to you shortly."
            )
        elif injection_suspected:
            reply_draft = (
                "Hi, thanks for contacting Dhaba support. A human specialist is reviewing "
                "your account request and will follow up shortly."
            )

    return TriageResponse(
        ticket_id=ticket.id,
        category=llm_result.category,
        language=llm_result.language,
        severity=llm_result.severity,
        refund=refund,
        reply_draft=reply_draft,
        needs_human=needs_human,
        confidence=llm_result.confidence,
        low_confidence=low_confidence,
        injection_suspected=injection_suspected,
        degraded=degraded,
        idempotent_replay=False,
        reason_codes=reason_codes,
    )
