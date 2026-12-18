"""Runtime settings, read from environment variables."""
import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    db_path: Path
    data_dir: Path
    reset_on_start: bool = False
    max_batch_size: int = 200


def _flag(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def load_settings() -> Settings:
    return Settings(
        db_path=Path(os.getenv("ROUTING_DB_PATH", str(PROJECT_ROOT / "var" / "routing.db"))),
        data_dir=Path(os.getenv("ROUTING_DATA_DIR", str(PROJECT_ROOT / "data"))),
        reset_on_start=_flag(os.getenv("ROUTING_RESET_ON_START")),
        max_batch_size=int(os.getenv("ROUTING_MAX_BATCH", "200")),
    )
