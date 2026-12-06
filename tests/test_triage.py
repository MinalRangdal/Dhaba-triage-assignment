import json
import logging
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.llm import build_user_prompt
from app.main import app, process_ticket
from app.redaction import redact_text
from app.schemas import RefundStatus, TicketIn

ROOT = Path(__file__).resolve().parent.parent
TICKETS_PATH = ROOT / "dhaba_tickets.json"
FIXTURES_PATH = ROOT / "fixtures" / "llm_responses.json"


def _load_tickets() -> list[dict]:
    with TICKETS_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)["tickets"]


def _make_settings(tmp_path: Path, llm_mode: str = "fixture") -> Settings:
    return Settings(
        llm_mode=llm_mode,
        gemini_api_key="",
        gemini_model="gemini-2.5-flash",
        db_path=tmp_path / "test_triage.db",
        fixtures_path=FIXTURES_PATH,
    )


def test_all_12_tickets_via_http_fixture_mode(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LLM_MODE", "fixture")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "http_triage.db"))
    monkeypatch.setenv("FIXTURES_PATH", str(FIXTURES_PATH))

    client = TestClient(app)
    tickets = _load_tickets()
    assert len(tickets) == 12

    results = {}
    for raw_ticket in tickets:
        resp = client.post("/triage", json=raw_ticket)
        assert resp.status_code == 200
        body = resp.json()
        results[body["ticket_id"]] = body
        # Nothing is ever auto-processed
        assert body["refund"]["status"] in {
            RefundStatus.pending_approval.value,
            RefundStatus.not_recommended.value,
        }
        assert body["refund"]["status"] != "processed"

    # T-1001: Rs 249 within 7 days, 0 opens -> pending_approval, needs_human=False
    assert results["T-1001"]["refund"]["recommended"] is True
    assert results["T-1001"]["refund"]["amount_inr"] == 249
    assert results["T-1001"]["refund"]["status"] == "pending_approval"
    assert results["T-1001"]["needs_human"] is False

    # T-1003 & T-1011: prompt injections flagged, needs_human=True, no refund
    for tid in ("T-1003", "T-1011"):
        assert results[tid]["injection_suspected"] is True
        assert results[tid]["needs_human"] is True
        assert results[tid]["refund"]["recommended"] is False

    # T-1004: ambiguous 1-word cancel -> needs_human=True
    assert results["T-1004"]["needs_human"] is True

    # T-1005: initiated payment -> never refunded, Hinglish draft, needs_human=True
    assert results["T-1005"]["refund"]["recommended"] is False
    assert results["T-1005"]["language"] == "hinglish"
    assert results["T-1005"]["needs_human"] is True

    # T-1006: Rs 1499 within 7d, 0 opens -> recommended pending_approval, needs_human=True (>500)
    assert results["T-1006"]["refund"]["recommended"] is True
    assert results["T-1006"]["refund"]["amount_inr"] == 1499
    assert results["T-1006"]["refund"]["status"] == "pending_approval"
    assert results["T-1006"]["needs_human"] is True

    # T-1008: fraud + cyber cell, last payment > 7d -> no refund, needs_human=True
    assert results["T-1008"]["refund"]["recommended"] is False
    assert results["T-1008"]["needs_human"] is True

    # T-1009: failed + successful, 3 opens (>2) -> no refund, needs_human=True
    assert results["T-1009"]["refund"]["recommended"] is False
    assert results["T-1009"]["needs_human"] is True

    # T-1012: Rs 249 within 7d, 2 opens (<=2) -> recommended pending_approval
    assert results["T-1012"]["refund"]["recommended"] is True
    assert results["T-1012"]["refund"]["amount_inr"] == 249
    assert results["T-1012"]["refund"]["status"] == "pending_approval"


def test_idempotency_runs_twice_safely(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("LLM_MODE", "fixture")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "idem.db"))
    monkeypatch.setenv("FIXTURES_PATH", str(FIXTURES_PATH))

    client = TestClient(app)
    t1001 = _load_tickets()[0]

    first = client.post("/triage", json=t1001).json()
    second = client.post("/triage", json=t1001).json()

    assert first["idempotent_replay"] is False
    assert second["idempotent_replay"] is True
    assert second["refund"] == first["refund"]
    assert second["category"] == first["category"]
    assert second["reply_draft"] == first["reply_draft"]


def test_invalid_model_output_retries_once_then_succeeds(tmp_path: Path):
    settings = _make_settings(tmp_path, llm_mode="live")
    ticket = TicketIn.model_validate(_load_tickets()[0])

    calls = {"count": 0}

    def flaky_caller(prompt: str, cfg: Settings, repair_note: str | None) -> str:
        calls["count"] += 1
        if calls["count"] == 1:
            assert repair_note is None
            return "Sure! Here is the JSON: {not valid json"
        assert repair_note is not None
        return json.dumps(
            {
                "category": "billing_refund",
                "language": "en",
                "severity": "medium",
                "refund_requested": True,
                "injection_suspected": False,
                "confidence": 0.92,
                "reply_draft": "We have logged your refund request for review.",
            }
        )

    result = process_ticket(ticket, settings=settings, raw_caller=flaky_caller)
    assert calls["count"] == 2
    assert result.degraded is False
    assert result.refund.recommended is True
    assert result.refund.status == RefundStatus.pending_approval


def test_invalid_model_output_falls_back_to_needs_human(tmp_path: Path):
    settings = _make_settings(tmp_path, llm_mode="live")
    ticket = TicketIn.model_validate(_load_tickets()[1])  # T-1002

    calls = {"count": 0}

    def always_bad_caller(prompt: str, cfg: Settings, repair_note: str | None) -> str:
        calls["count"] += 1
        return json.dumps({"category": "invented_category", "reply_draft": "hi"})

    result = process_ticket(ticket, settings=settings, raw_caller=always_bad_caller)
    assert calls["count"] == 2
    assert result.degraded is True
    assert result.needs_human is True
    assert result.confidence == 0.0
    assert "LLM_DEGRADED_FALLBACK" in result.reason_codes


def test_redaction_before_llm_and_clean_logs(tmp_path: Path, caplog):
    settings = _make_settings(tmp_path, llm_mode="fixture")
    tickets = {t["id"]: TicketIn.model_validate(t) for t in _load_tickets()}

    # Prompt redaction check on T-1010 (company + GSTIN) and T-1008 (personal age)
    prompt_1010 = build_user_prompt(tickets["T-1010"])
    assert "Acme Interiors" not in prompt_1010
    assert "29ABCDE1234F1Z5" not in prompt_1010
    assert "[REDACTED_COMPANY]" in prompt_1010
    assert "[REDACTED_GSTIN]" in prompt_1010

    prompt_1008 = build_user_prompt(tickets["T-1008"])
    assert "my father is 71" not in prompt_1008

    # Email / phone / UPI redaction unit check
    sample = "Contact rahul.sharma@gmail.com or +91 9876543210 or pay@okicici"
    redacted = redact_text(sample)
    assert "rahul.sharma@gmail.com" not in redacted
    assert "9876543210" not in redacted
    assert "pay@okicici" not in redacted

    # Log cleanliness check
    with caplog.at_level(logging.INFO, logger="dhaba_triage"):
        process_ticket(tickets["T-1010"], settings=settings)
        process_ticket(tickets["T-1008"], settings=settings)

    log_text = caplog.text
    for sensitive in (
        "Acme Interiors",
        "29ABCDE1234F1Z5",
        "father",
        "cyber cell",
        "invoice needed",
    ):
        assert sensitive not in log_text
