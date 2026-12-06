from dataclasses import dataclass
import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from .env if present without overriding existing env vars."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


_load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Settings:
    llm_mode: str = os.getenv("LLM_MODE", "fixture").strip().lower()
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    db_path: Path = Path(os.getenv("DB_PATH", str(BASE_DIR / "triage.db")))
    fixtures_path: Path = Path(
        os.getenv("FIXTURES_PATH", str(BASE_DIR / "fixtures" / "llm_responses.json"))
    )
    low_confidence_threshold: float = float(
        os.getenv("LOW_CONFIDENCE_THRESHOLD", "0.70")
    )
    refund_window_days: int = int(os.getenv("REFUND_WINDOW_DAYS", "7"))
    max_opens_for_refund: int = int(os.getenv("MAX_OPENS_FOR_REFUND", "2"))
    human_review_amount_threshold_inr: int = int(
        os.getenv("HUMAN_REVIEW_AMOUNT_THRESHOLD_INR", "500")
    )
    llm_timeout_seconds: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "15.0"))


def get_settings() -> Settings:
    """Read settings fresh from environment variables (test-friendly)."""
    return Settings(
        llm_mode=os.getenv("LLM_MODE", "fixture").strip().lower(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        db_path=Path(os.getenv("DB_PATH", str(BASE_DIR / "triage.db"))),
        fixtures_path=Path(
            os.getenv("FIXTURES_PATH", str(BASE_DIR / "fixtures" / "llm_responses.json"))
        ),
        low_confidence_threshold=float(os.getenv("LOW_CONFIDENCE_THRESHOLD", "0.70")),
        refund_window_days=int(os.getenv("REFUND_WINDOW_DAYS", "7")),
        max_opens_for_refund=int(os.getenv("MAX_OPENS_FOR_REFUND", "2")),
        human_review_amount_threshold_inr=int(
            os.getenv("HUMAN_REVIEW_AMOUNT_THRESHOLD_INR", "500")
        ),
        llm_timeout_seconds=float(os.getenv("LLM_TIMEOUT_SECONDS", "15.0")),
    )
