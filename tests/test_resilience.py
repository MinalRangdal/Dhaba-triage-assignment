import json
import logging
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app, process_ticket
from app.resilience import CircuitBreakerState
from app.schemas import RefundStatus, TicketIn

ROOT = Path(__file__).resolve().parent.parent
TICKETS_PATH = ROOT / "dhaba_tickets.json"
FIXTURES_PATH = ROOT / "fixtures" / "llm_responses.json"


def _load_ticket(index: int = 0) -> TicketIn:
    data = json.loads(TICKETS_PATH.read_text(encoding="utf-8"))
    return TicketIn.model_validate(data["tickets"][index])


def _live_settings(tmp_path: Path, name: str) -> Settings:
    return Settings(
        llm_mode="live",
        gemini_api_key="",
        gemini_model="gemini-2.5-flash",
        db_path=tmp_path / f"{name}.db",
        fixtures_path=FIXTURES_PATH,
    )


def test_circuit_breaker_opens_and_preserves_refund_policy(tmp_path: Path):
    breaker = CircuitBreakerState(
        failure_threshold=2, cooldown_seconds=60.0, max_inflight_llm=5
    )
    calls = {"count": 0}

    def failing_caller(prompt: str, cfg: Settings, repair_note: str | None) -> str:
        calls["count"] += 1
        raise RuntimeError("Simulated 429 / outage")

    # Two tickets fail -> opens circuit (2 attempts each = 4 calls)
    for i, idx in enumerate((1, 6)):  # T-1002, T-1007
        res = process_ticket(
            _load_ticket(idx),
            settings=_live_settings(tmp_path, f"cb_{i}"),
            raw_caller=failing_caller,
            breaker=breaker,
        )
        assert res.degraded is True
        assert res.needs_human is True

    assert calls["count"] == 4

    # Third ticket (T-1001, eligible for Rs 249 refund) hits open circuit:
    # LLM is NOT called (calls stays 4), yet deterministic refund policy still runs!
    res_open = process_ticket(
        _load_ticket(0),  # T-1001
        settings=_live_settings(tmp_path, "cb_open"),
        raw_caller=failing_caller,
        breaker=breaker,
    )
    assert calls["count"] == 4
    assert res_open.degraded is True
    assert res_open.needs_human is True
    assert res_open.refund.recommended is True
    assert res_open.refund.amount_inr == 249
    assert res_open.refund.status == RefundStatus.pending_approval


def test_concurrency_shedding_degrades_cleanly(tmp_path: Path):
    breaker = CircuitBreakerState(
        failure_threshold=5, cooldown_seconds=30.0, max_inflight_llm=0
    )
    called = {"flag": False}

    def should_not_run(prompt: str, cfg: Settings, repair_note: str | None) -> str:
        called["flag"] = True
        return "{}"

    res = process_ticket(
        _load_ticket(4),  # T-1005 (Hinglish, initiated payment)
        settings=_live_settings(tmp_path, "shed"),
        raw_caller=should_not_run,
        breaker=breaker,
    )
    assert called["flag"] is False
    assert res.degraded is True
    assert res.needs_human is True
    assert res.language.value == "hinglish"
    assert res.refund.recommended is False


def test_correlation_id_in_header_response_and_logs(
    tmp_path: Path, monkeypatch, caplog
):
    monkeypatch.setenv("LLM_MODE", "fixture")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "corr.db"))
    monkeypatch.setenv("FIXTURES_PATH", str(FIXTURES_PATH))

    client = TestClient(app)
    raw_ticket = json.loads(TICKETS_PATH.read_text(encoding="utf-8"))["tickets"][0]

    with caplog.at_level(logging.INFO, logger="dhaba_triage"):
        resp = client.post(
            "/triage",
            json=raw_ticket,
            headers={"X-Request-ID": "req-3am-trace-99"},
        )

    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID") == "req-3am-trace-99"
    assert resp.json()["correlation_id"] == "req-3am-trace-99"
    assert "req-3am-trace-99" in caplog.text
