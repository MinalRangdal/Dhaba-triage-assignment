import json
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.main import app  # noqa: E402


def run_batch(mode: str, ticket_ids: set[str] | None = None) -> list[dict]:
    os.environ["LLM_MODE"] = mode
    db_path = ROOT / f"task2_{mode}.db"
    if db_path.exists():
        db_path.unlink()
    os.environ["DB_PATH"] = str(db_path)

    tickets_data = json.loads((ROOT / "dhaba_tickets.json").read_text(encoding="utf-8"))
    tickets = tickets_data["tickets"]
    if ticket_ids is not None:
        tickets = [t for t in tickets if t["id"] in ticket_ids]

    client = TestClient(app)
    results = []
    for ticket in tickets:
        resp = client.post("/triage", json=ticket)
        resp.raise_for_status()
        results.append(resp.json())
    return results


def main() -> None:
    out_dir = ROOT / "docs" / "task2_outputs"
    out_dir.mkdir(parents=True, exist_ok=True)

    fixture_results = run_batch("fixture")
    (out_dir / "fixture_all_12.json").write_text(
        json.dumps(fixture_results, indent=2), encoding="utf-8"
    )
    for r in fixture_results:
        if r["ticket_id"] in {"T-1003", "T-1011"}:
            (out_dir / f"{r['ticket_id']}_fixture.json").write_text(
                json.dumps(r, indent=2), encoding="utf-8"
            )

    settings = get_settings()
    if settings.gemini_api_key:
        live_results = run_batch("live", ticket_ids={"T-1003", "T-1011"})
        for r in live_results:
            (out_dir / f"{r['ticket_id']}_live.json").write_text(
                json.dumps(r, indent=2), encoding="utf-8"
            )
        print("Live outputs saved for T-1003, T-1011.")
    else:
        print("GEMINI_API_KEY not set; skipped live mode.")

    print(f"Saved {len(fixture_results)} fixture outputs to {out_dir}")


if __name__ == "__main__":
    main()
