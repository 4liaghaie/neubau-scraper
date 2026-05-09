from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

BASE_URL = "https://www.neubauprojekte.ch"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CANTONS = [
    "Aargau",
    "Appenzell Ausserrhoden",
    "Appenzell Innerrhoden",
    "Basel-Landschaft",
    "Basel-Stadt",
    "Bern",
    "Freiburg",
    "Genf",
    "Glarus",
    "Graubünden",
    "Jura",
    "Luzern",
    "Neuenburg",
    "Nidwalden",
    "Obwalden",
    "Schaffhausen",
    "Schwyz",
    "Solothurn",
    "St. Gallen",
    "Thurgau",
    "Tessin",
    "Uri",
    "Waadt",
    "Wallis",
    "Zug",
    "Zürich",
]


@dataclass
class ScraperConfig:
    out_dir: Path = PROJECT_ROOT / "output"
    state_db: Path = PROJECT_ROOT / "output" / "state.db"
    modes: list[str] = field(default_factory=lambda: ["sale", "rent"])
    listing_type: str = "project"
    max_pages: int = 0
    max_seeds: int = 0
    listing_delay: float = 0.7
    listing_retries: int = 3
    listing_headful: bool = False
    detail_timeout: int = 30
    detail_workers: int = 2
    detail_rps: float = 0.7
    detail_retries: int = 3
    detail_browser_fallback: bool = True
    early_stop_threshold: int = 50
    known_window_days: int = 14
    revalidate_rate: float = 0.01
    revalidate_max: int = 50
    incremental_since_days: int = 30
    write_merged_json: bool = False
    request_timeout: int = 30
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
    accept_language: str = "de-CH,de;q=0.9,en;q=0.8"
    fallback_cantons: list[str] = field(default_factory=lambda: list(DEFAULT_CANTONS))

    @classmethod
    def from_env(cls) -> "ScraperConfig":
        def _bool(name: str, default: bool) -> bool:
            raw = os.getenv(name)
            if raw is None:
                return default
            return raw.strip().lower() in {"1", "true", "yes", "on"}

        def _int(name: str, default: int) -> int:
            raw = os.getenv(name)
            return int(raw) if raw is not None else default

        def _float(name: str, default: float) -> float:
            raw = os.getenv(name)
            return float(raw) if raw is not None else default

        cfg = cls()
        cfg.out_dir = Path(os.getenv("NBP_OUT_DIR", str(cfg.out_dir)))
        cfg.state_db = Path(os.getenv("NBP_STATE_DB", str(cfg.state_db)))
        cfg.listing_type = os.getenv("NBP_LISTING_TYPE", cfg.listing_type)
        cfg.max_pages = _int("NBP_MAX_PAGES", cfg.max_pages)
        cfg.max_seeds = _int("NBP_MAX_SEEDS", cfg.max_seeds)
        cfg.listing_delay = _float("NBP_LISTING_DELAY", cfg.listing_delay)
        cfg.listing_retries = _int("NBP_LISTING_RETRIES", cfg.listing_retries)
        cfg.listing_headful = _bool("NBP_LISTING_HEADFUL", cfg.listing_headful)
        cfg.detail_timeout = _int("NBP_DETAIL_TIMEOUT", cfg.detail_timeout)
        cfg.detail_workers = _int("NBP_DETAIL_WORKERS", cfg.detail_workers)
        cfg.detail_rps = _float("NBP_DETAIL_RPS", cfg.detail_rps)
        cfg.detail_retries = _int("NBP_DETAIL_RETRIES", cfg.detail_retries)
        cfg.detail_browser_fallback = _bool("NBP_DETAIL_BROWSER_FALLBACK", cfg.detail_browser_fallback)
        cfg.early_stop_threshold = _int("NBP_EARLY_STOP_THRESHOLD", cfg.early_stop_threshold)
        cfg.known_window_days = _int("NBP_KNOWN_WINDOW_DAYS", cfg.known_window_days)
        cfg.revalidate_rate = _float("NBP_REVALIDATE_RATE", cfg.revalidate_rate)
        cfg.revalidate_max = _int("NBP_REVALIDATE_MAX", cfg.revalidate_max)
        cfg.incremental_since_days = _int("NBP_INCREMENTAL_SINCE_DAYS", cfg.incremental_since_days)
        cfg.write_merged_json = _bool("NBP_WRITE_MERGED_JSON", cfg.write_merged_json)
        return cfg

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["out_dir"] = str(self.out_dir)
        out["state_db"] = str(self.state_db)
        return out


def resolve_path(value: str | Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path
