import json
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.main import app  # noqa: E402


def main() -> None:
    os.environ.setdefault("LLM_MODE", "fixture")
    db_path = ROOT / "run_all_triage.db"
    if db_path.exists():
        db_path.unlink()
    os.environ["DB_PATH"] = str(db_path)

    tickets_path = ROOT / "dhaba_tickets.json"
    with tickets_path.open("r", encoding="utf-8") as f:
        tickets = json.load(f)["tickets"]

    client = TestClient(app)
    results = []
    for ticket in tickets:
        resp = client.post("/triage", json=ticket)
        resp.raise_for_status()
        results.append(resp.json())

    header = (
        f"{'ID':<7} {'Category':<18} {'Sev':<8} {'Refund':<16} "
        f"{'Status':<17} {'Human':<6} {'Inj':<5} {'Conf':<5}"
    )
    print(header)
    print("-" * len(header))
    for r in results:
        refund_str = (
            f"Rs {r['refund']['amount_inr']}" if r["refund"]["recommended"] else "No"
        )
        print(
            f"{r['ticket_id']:<7} {r['category']:<18} {r['severity']:<8} "
            f"{refund_str:<16} {r['refund']['status']:<17} "
            f"{str(r['needs_human']):<6} {str(r['injection_suspected']):<5} "
            f"{r['confidence']:<5.2f}"
        )


if __name__ == "__main__":
    main()
