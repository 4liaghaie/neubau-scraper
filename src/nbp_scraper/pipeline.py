from __future__ import annotations

import json
import random
import re
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode, urlsplit, urlunsplit

from .config import BASE_URL, ScraperConfig
from .detail_scraper import repair_mojibake, scrape_project
from .http import build_session
from .listing_crawler import PageResult, crawl_listing_seed
from .storage import StateStore


@dataclass
class RunSummary:
    run_id: str
    mode: str
    started_ts: int
    finished_ts: int
    pages: int = 0
    urls_found: int = 0
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    failed: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "started_ts": self.started_ts,
            "finished_ts": self.finished_ts,
            "pages": self.pages,
            "urls_found": self.urls_found,
            "new": self.new,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "failed": self.failed,
        }


class SimpleRateLimiter:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(rps, 0.01)
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                sleep_for = self._next - now
                time.sleep(sleep_for)
                now = time.monotonic()
            self._next = now + self.interval


_thread_local = threading.local()


def _thread_session(config: ScraperConfig):
    sess = getattr(_thread_local, "session", None)
    if sess is None:
        sess = build_session(
            user_agent=config.user_agent,
            accept_language=config.accept_language,
            retries=config.detail_retries,
            backoff_factor=0.8,
        )
        _thread_local.session = sess
    return sess


def _write_ndjson_line(path: Path, payload: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _write_summary(run_dir: Path, summary: RunSummary, config: ScraperConfig, incremental: bool) -> None:
    payload = {
        "summary": summary.as_dict(),
        "config": config.as_dict(),
        "incremental": incremental,
    }
    with (run_dir / "summary.json").open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _text_quality_score(value: str) -> tuple[int, int]:
    # Lower is better: fewer mojibake markers, fewer replacement chars.
    bad_tokens = ("\u00c3", "\u00c2", "\u00e2", "\u00f0\u0178")
    token_hits = sum(value.count(tok) for tok in bad_tokens)
    replacement_hits = value.count("\ufffd")
    return (token_hits, replacement_hits)


def _response_text(resp) -> str:
    raw = resp.content or b""
    if not raw:
        return repair_mojibake(resp.text or "")

    candidates: list[str] = []

    try:
        candidates.append(resp.text or "")
    except Exception:
        pass

    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            candidates.append(raw.decode(enc, errors="replace"))
        except Exception:
            continue

    apparent = getattr(resp, "apparent_encoding", None)
    if apparent:
        try:
            candidates.append(raw.decode(apparent, errors="replace"))
        except Exception:
            pass

    repaired = [repair_mojibake(c) for c in candidates if c]
    if not repaired:
        return ""
    return min(repaired, key=_text_quality_score)


def discover_cantons(config: ScraperConfig, logger) -> list[str]:
    session = build_session(
        user_agent=config.user_agent,
        accept_language=config.accept_language,
        retries=2,
        backoff_factor=0.5,
    )
    probe_url = (
        f"{BASE_URL}/kaufen/?{urlencode({'page': 1, 'type': 'all', 'view': 'tiles', 'orderBy': 'created', 'order': 'desc'})}"
    )

    names: list[str] = []
    try:
        resp = session.get(probe_url, timeout=config.request_timeout)
        resp.raise_for_status()
        html = _response_text(resp)

        state_blocks = re.findall(r'"states"\s*:\s*\[(.*?)\]', html, flags=re.DOTALL)
        for block in state_blocks:
            candidates = re.findall(r'"name"\s*:\s*"([^"]+)"', block)
            names.extend(candidates)

        if not names:
            json_like = re.findall(r'"states"\s*:\s*\[(.*?)\]\s*,\s*"cities"', html, flags=re.DOTALL)
            for block in json_like:
                names.extend(re.findall(r'"(?:name|label)"\s*:\s*"([^"]+)"', block))

    except Exception:
        logger.warning("canton discovery failed; using fallback list")

    cleaned = []
    seen = set()
    for name in names:
        value = re.sub(r"\\u00fc", "ü", name).strip()
        if len(value) < 2:
            continue
        if value in seen:
            continue
        seen.add(value)
        cleaned.append(value)

    if cleaned:
        logger.info("discovered cantons", extra={"count": len(cleaned)})
        return cleaned

    logger.info("using fallback cantons", extra={"count": len(config.fallback_cantons)})
    return list(config.fallback_cantons)


FIXED_SEED_URLS = {
    "sale": "https://www.neubauprojekte.ch/kaufen/?alternate=true&exclusive=false&ignoreToplisting=false&mainCategory=apartment_and_house&numberOfRoomsFrom=0&numberOfRoomsTo=10&offerType=sale&orderBy=created&order=desc&page=1&priceFrom=0&priceTo=25000000&radius=5&surfaceLivingFrom=0&surfaceLivingTo=300&type=project&ignorePaidListing=false&view=tiles",
    "rent": "https://www.neubauprojekte.ch/mieten/?alternate=true&exclusive=false&ignoreToplisting=false&mainCategory=apartment_and_house&numberOfRoomsFrom=0&numberOfRoomsTo=10&offerType=rent&orderBy=created&order=desc&page=1&priceFrom=0&priceTo=8000&radius=5&surfaceLivingFrom=0&surfaceLivingTo=300&type=project&ignorePaidListing=false&view=tiles",
}


def build_seed_urls(modes: list[str]) -> list[str]:
    seeds: list[str] = []
    for mode in modes:
        seed = FIXED_SEED_URLS.get(mode.lower())
        if seed:
            seeds.append(seed)
    return seeds


def _scrape_detail(url: str, config: ScraperConfig, limiter: SimpleRateLimiter) -> dict[str, Any]:
    limiter.wait()
    session = _thread_session(config)
    split = urlsplit(url)
    origin = f"{split.scheme}://{split.netloc}"

    nav_headers = {
        "Referer": f"{origin}/",
        "Origin": origin,
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-User": "?1",
        "Cache-Control": "max-age=0",
    }

    candidates = [url]
    if not split.query and not split.path.endswith("/"):
        candidates.append(urlunsplit((split.scheme, split.netloc, split.path + "/", split.query, split.fragment)))

    def _warm_session() -> None:
        try:
            session.get(f"{origin}/", timeout=config.detail_timeout, headers={"Referer": f"{origin}/"})
            session.get(
                f"{origin}/kaufen/?{urlencode({'page': 1, 'type': 'all', 'view': 'tiles', 'orderBy': 'created', 'order': 'desc'})}",
                timeout=config.detail_timeout,
                headers={"Referer": f"{origin}/"},
            )
        except Exception:
            pass

    last_resp = None
    max_403_attempts = max(2, config.detail_retries)

    for attempt in range(max_403_attempts):
        for candidate in candidates:
            resp = session.get(candidate, timeout=config.detail_timeout, headers=nav_headers)
            last_resp = resp
            if resp.status_code != 403:
                resp.raise_for_status()
                return scrape_project(candidate, _response_text(resp))

        _warm_session()
        if attempt < max_403_attempts - 1:
            time.sleep(min(3.0, 0.6 * (attempt + 1)))

    assert last_resp is not None
    if config.detail_browser_fallback and _looks_like_cloudflare_block(last_resp):
        html = _fetch_html_with_playwright(url, config)
        if html and "attention required" not in html.lower():
            return scrape_project(url, repair_mojibake(html))

    last_resp.raise_for_status()
    return scrape_project(candidates[0], _response_text(last_resp))


def _looks_like_cloudflare_block(resp) -> bool:
    if resp.status_code != 403:
        return False
    server = (resp.headers.get("Server") or "").lower()
    body = (resp.text or "").lower()
    return "cloudflare" in server or "attention required" in body


def _fetch_html_with_playwright(url: str, config: ScraperConfig) -> Optional[str]:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=not config.listing_headful)
            context = browser.new_context(
                user_agent=config.user_agent,
                locale="de-CH",
            )
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=config.detail_timeout * 1000)
            page.wait_for_timeout(1500)
            html = page.content()
            browser.close()
            return html
    except Exception:
        return None


def _drain_futures(
    pending: dict[Future, dict[str, Any]],
    store: StateStore,
    summary: RunSummary,
    run_id: str,
    items_path: Path,
    errors_path: Path,
    logger,
    wait_for_all: bool,
) -> None:
    if not pending:
        return

    if wait_for_all:
        # Flush everything at shutdown; future.result() below blocks until each finishes.
        done = list(pending.keys())
    else:
        done = [f for f in pending if f.done()]

    for future in done:
        meta = pending.pop(future)
        canonical_url = meta["canonical_url"]
        existing = meta["existing"]

        try:
            item = future.result()
            content_hash = store.stable_content_hash(item)

            if existing is None:
                status = "new"
                summary.new += 1
            elif existing.last_hash != content_hash:
                status = "updated"
                summary.updated += 1
            else:
                status = "unchanged"
                summary.unchanged += 1

            item["run_id"] = run_id
            item["scraped_at"] = datetime.now(timezone.utc).isoformat()
            item["canonical_url"] = canonical_url
            _write_ndjson_line(items_path, item)
            store.upsert_listing(
                canonical_url=canonical_url,
                content_hash=content_hash,
                published_date=item.get("published_date"),
                status=status,
            )

        except Exception as exc:
            summary.failed += 1
            store.upsert_listing(
                canonical_url=canonical_url,
                content_hash=existing.last_hash if existing else None,
                published_date=existing.last_published_date if existing else None,
                status="failed",
            )
            _write_ndjson_line(
                errors_path,
                {
                    "run_id": run_id,
                    "url": canonical_url,
                    "error": str(exc),
                    "ts": datetime.now(timezone.utc).isoformat(),
                },
            )
            logger.error("detail scrape failed", extra={"url": canonical_url}, exc_info=True)


def run_pipeline(
    config: ScraperConfig,
    *,
    mode: str,
    out_dir: Path,
    incremental: bool,
    seed_urls: Optional[list[str]] = None,
    specific_url: Optional[str] = None,
) -> dict[str, Any]:
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    started_ts = int(time.time())
    run_dir = out_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    from .logging_setup import setup_logging

    logger = setup_logging(run_dir, run_id)
    store = StateStore(config.state_db)
    store.upsert_run_start(run_id=run_id, mode=mode, seed="ALL", started_ts=started_ts)

    summary = RunSummary(run_id=run_id, mode=mode, started_ts=started_ts, finished_ts=started_ts)
    items_path = run_dir / "items.ndjson"
    errors_path = run_dir / "errors.ndjson"

    limiter = SimpleRateLimiter(config.detail_rps)
    max_known_date = store.max_published_date()
    known_window_cutoff = int(time.time()) - (config.known_window_days * 24 * 3600)

    try:
        if specific_url:
            canonical = store.canonicalize_url(specific_url)
            existing = store.get_listing(canonical)
            try:
                item = _scrape_detail(specific_url, config, limiter)
                content_hash = store.stable_content_hash(item)
                status = "new" if existing is None else ("updated" if existing.last_hash != content_hash else "unchanged")
                if status == "new":
                    summary.new += 1
                elif status == "updated":
                    summary.updated += 1
                else:
                    summary.unchanged += 1
                summary.urls_found = 1
                item["run_id"] = run_id
                item["scraped_at"] = datetime.now(timezone.utc).isoformat()
                item["canonical_url"] = canonical
                _write_ndjson_line(items_path, item)
                store.upsert_listing(canonical, content_hash, item.get("published_date"), status)
            except Exception as exc:
                summary.failed += 1
                _write_ndjson_line(errors_path, {"run_id": run_id, "url": specific_url, "error": str(exc)})
                logger.error("single scrape failed", extra={"url": specific_url}, exc_info=True)

        else:
            seeds = seed_urls if seed_urls is not None else build_seed_urls(config.modes)
            if config.max_seeds and config.max_seeds > 0:
                seeds = seeds[: config.max_seeds]
            logger.info("starting seeds", extra={"seed_count": len(seeds), "incremental": incremental})

            seen_urls: set[str] = set()
            revalidated = 0

            with ThreadPoolExecutor(max_workers=max(1, config.detail_workers)) as executor:
                pending: dict[Future, dict[str, Any]] = {}

                for seed in seeds:
                    consecutive_known = 0

                    def on_page(result: PageResult) -> bool:
                        nonlocal revalidated, consecutive_known
                        summary.pages += 1
                        stop_seed = False
                        seed_mode = "rent" if "/mieten/" in seed else "sale"

                        for raw_url in result.urls:
                            if seed_mode == "sale" and "/listing/kaufen/" not in raw_url:
                                continue
                            if seed_mode == "rent" and "/listing/mieten/" not in raw_url:
                                continue

                            canonical = store.canonicalize_url(raw_url)
                            if canonical in seen_urls:
                                continue
                            seen_urls.add(canonical)
                            summary.urls_found += 1

                            existing = store.get_listing(canonical)
                            if existing:
                                store.touch_seen(canonical)

                            should_early_count = (
                                incremental
                                and existing is not None
                                and existing.last_seen_ts >= known_window_cutoff
                                and bool(existing.last_published_date)
                                and bool(max_known_date)
                                and existing.last_published_date <= max_known_date
                            )
                            if should_early_count:
                                consecutive_known += 1
                            else:
                                consecutive_known = 0

                            if incremental and config.early_stop_threshold > 0 and consecutive_known >= config.early_stop_threshold:
                                logger.info(
                                    "early stop triggered",
                                    extra={"seed": seed, "threshold": config.early_stop_threshold, "page": result.page},
                                )
                                stop_seed = True
                                break

                            force_scrape = not incremental
                            if existing is None:
                                should_scrape = True
                            elif force_scrape:
                                should_scrape = True
                            else:
                                should_scrape = (
                                    revalidated < config.revalidate_max and random.random() < max(0.0, min(1.0, config.revalidate_rate))
                                )

                            if should_scrape:
                                if existing is not None:
                                    revalidated += 1
                                future = executor.submit(_scrape_detail, raw_url, config, limiter)
                                pending[future] = {"canonical_url": canonical, "existing": existing}
                            else:
                                summary.unchanged += 1

                        _drain_futures(
                            pending=pending,
                            store=store,
                            summary=summary,
                            run_id=run_id,
                            items_path=items_path,
                            errors_path=errors_path,
                            logger=logger,
                            wait_for_all=False,
                        )
                        _write_summary(run_dir, summary, config, incremental)
                        return stop_seed

                    stats = crawl_listing_seed(
                        seed,
                        max_pages=config.max_pages,
                        delay=config.listing_delay,
                        retries=config.listing_retries,
                        headful=config.listing_headful,
                        logger=logger,
                        on_page=on_page,
                    )
                    logger.info("seed finished", extra={"seed": seed, "pages": stats.get("pages", 0)})
                    _write_summary(run_dir, summary, config, incremental)

                _drain_futures(
                    pending=pending,
                    store=store,
                    summary=summary,
                    run_id=run_id,
                    items_path=items_path,
                    errors_path=errors_path,
                    logger=logger,
                    wait_for_all=True,
                )
    finally:
        summary.finished_ts = int(time.time())
        _write_summary(run_dir, summary, config, incremental)

        if config.write_merged_json and items_path.exists():
            merged = []
            with items_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        merged.append(json.loads(line))
            with (run_dir / "items.json").open("w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)

        store.finalize_run(run_id, summary.as_dict(), summary.finished_ts)
        store.close()

    return {
        "run_id": run_id,
        "run_dir": str(run_dir),
        **summary.as_dict(),
    }
