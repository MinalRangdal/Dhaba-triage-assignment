import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.schemas import TriageResponse


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS triage_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id TEXT NOT NULL UNIQUE,
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def get_triage_result(db_path: Path, ticket_id: str) -> Optional[TriageResponse]:
    if not db_path.exists():
        return None
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(
            "SELECT response_json FROM triage_results WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
    if row is None:
        return None
    stored = TriageResponse.model_validate_json(row[0])
    return stored.model_copy(update={"idempotent_replay": True})


def save_triage_result(db_path: Path, response: TriageResponse) -> TriageResponse:
    """
    Persist triage result with UNIQUE(ticket_id) idempotency.
    If another request inserted the same ticket_id concurrently, return the existing row.
    """
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    payload = response.model_copy(update={"idempotent_replay": False}).model_dump_json()

    try:
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO triage_results (ticket_id, response_json, created_at)
                VALUES (?, ?, ?)
                """,
                (response.ticket_id, payload, now_iso),
            )
            conn.commit()
        return response
    except sqlite3.IntegrityError:
        existing = get_triage_result(db_path, response.ticket_id)
        if existing is not None:
            return existing
        raise
