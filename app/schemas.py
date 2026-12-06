from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class PurchaseType(str, Enum):
    trial = "trial"
    renewal = "renewal"


class PurchaseStatus(str, Enum):
    initiated = "initiated"
    failed = "failed"
    successful = "successful"
    renewal = "renewal"


class Category(str, Enum):
    billing_refund = "billing_refund"
    payment_pending = "payment_pending"
    cancellation = "cancellation"
    app_bug = "app_bug"
    account_restore = "account_restore"
    invoice_request = "invoice_request"
    feature_request = "feature_request"
    pre_sales = "pre_sales"
    fraud_escalation = "fraud_escalation"
    other = "other"


class Language(str, Enum):
    en = "en"
    hinglish = "hinglish"
    other = "other"


class Severity(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class RefundStatus(str, Enum):
    pending_approval = "pending_approval"
    not_recommended = "not_recommended"


class Purchase(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    type: PurchaseType
    amount_inr: int = Field(ge=0)
    status: PurchaseStatus
    at: datetime


class TicketIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(min_length=1)
    received_at: datetime
    subject: str
    body: str
    purchases: List[Purchase] = Field(default_factory=list)
    app_opens_since_renewal: int = Field(ge=0)


class LLMClassification(BaseModel):
    """Strict schema for the single LLM call. Never includes refund decisions or amounts."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    language: Language
    severity: Severity
    refund_requested: bool
    injection_suspected: bool
    confidence: float = Field(ge=0.0, le=1.0)
    reply_draft: str = Field(min_length=1)


class RefundRecommendation(BaseModel):
    recommended: bool
    amount_inr: int = Field(ge=0)
    status: RefundStatus
    reason_code: str
    reason: str
    matching_purchase_id: Optional[str] = None


class TriageResponse(BaseModel):
    ticket_id: str
    correlation_id: Optional[str] = None
    category: Category
    language: Language
    severity: Severity
    refund: RefundRecommendation
    reply_draft: str
    needs_human: bool
    confidence: float = Field(ge=0.0, le=1.0)
    low_confidence: bool
    injection_suspected: bool
    degraded: bool
    idempotent_replay: bool = False
    reason_codes: List[str] = Field(default_factory=list)
