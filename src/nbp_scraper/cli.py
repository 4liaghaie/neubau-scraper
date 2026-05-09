from __future__ import annotations

import argparse
import json
from argparse import BooleanOptionalAction

from .config import ScraperConfig, resolve_path
from .pipeline import run_pipeline


def _apply_common_overrides(cfg: ScraperConfig, args: argparse.Namespace) -> ScraperConfig:
    if args.out_dir:
        cfg.out_dir = resolve_path(args.out_dir)
    if args.state_db:
        cfg.state_db = resolve_path(args.state_db)
    if args.max_pages is not None:
        cfg.max_pages = args.max_pages
    if args.max_seeds is not None:
        cfg.max_seeds = args.max_seeds
    if args.delay is not None:
        cfg.listing_delay = args.delay
    if args.headful:
        cfg.listing_headful = True
    if args.detail_workers is not None:
        cfg.detail_workers = args.detail_workers
    if args.detail_timeout is not None:
        cfg.detail_timeout = args.detail_timeout
    if args.early_stop_threshold is not None:
        cfg.early_stop_threshold = args.early_stop_threshold
    if args.revalidate_rate is not None:
        cfg.revalidate_rate = args.revalidate_rate
    if args.revalidate_max is not None:
        cfg.revalidate_max = args.revalidate_max
    if getattr(args, "write_json", False):
        cfg.write_merged_json = True
    return cfg


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="nbp-scraper")
    sub = ap.add_subparsers(dest="command", required=True)

    full = sub.add_parser("full-crawl", help="Full crawl across cantons/modes.")
    full.add_argument("--out-dir")
    full.add_argument("--mode", action="append", choices=["sale", "rent"], default=[])
    full.add_argument("--max-pages", type=int, default=0)
    full.add_argument("--max-seeds", type=int, default=0)
    full.add_argument("--delay", type=float, default=0.7)
    full.add_argument("--headful", action="store_true")
    full.add_argument("--detail-workers", type=int, default=2)
    full.add_argument("--detail-timeout", type=int, default=30)
    full.add_argument("--detail-browser-fallback", action=BooleanOptionalAction, default=True)
    full.add_argument("--state-db")
    full.add_argument("--early-stop-threshold", type=int, default=0)
    full.add_argument("--revalidate-rate", type=float, default=0.0)
    full.add_argument("--revalidate-max", type=int, default=0)
    full.add_argument("--write-json", action="store_true")

    inc = sub.add_parser("incremental", help="Incremental crawl with early-stop.")
    inc.add_argument("--out-dir")
    inc.add_argument("--mode", action="append", choices=["sale", "rent"], default=[])
    inc.add_argument("--since-days", type=int, default=30)
    inc.add_argument("--max-pages", type=int, default=0)
    inc.add_argument("--max-seeds", type=int, default=0)
    inc.add_argument("--delay", type=float, default=0.7)
    inc.add_argument("--headful", action="store_true")
    inc.add_argument("--detail-workers", type=int, default=2)
    inc.add_argument("--detail-timeout", type=int, default=30)
    inc.add_argument("--detail-browser-fallback", action=BooleanOptionalAction, default=True)
    inc.add_argument("--state-db")
    inc.add_argument("--early-stop-threshold", type=int, default=50)
    inc.add_argument("--revalidate-rate", type=float, default=0.01)
    inc.add_argument("--revalidate-max", type=int, default=50)
    inc.add_argument("--write-json", action="store_true")

    one = sub.add_parser("scrape-url", help="Scrape one detail URL.")
    one.add_argument("--url", required=True)
    one.add_argument("--out-dir")
    one.add_argument("--detail-timeout", type=int, default=30)
    one.add_argument("--detail-browser-fallback", action=BooleanOptionalAction, default=True)
    one.add_argument("--state-db")
    one.add_argument("--headful", action="store_true")

    return ap


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    cfg = ScraperConfig.from_env()

    if args.command in {"full-crawl", "incremental"}:
        cfg = _apply_common_overrides(cfg, args)
        cfg.detail_browser_fallback = args.detail_browser_fallback
        cfg.modes = args.mode if args.mode else ["sale", "rent"]

    if args.command == "full-crawl":
        result = run_pipeline(
            config=cfg,
            mode="full",
            out_dir=cfg.out_dir,
            incremental=False,
        )
    elif args.command == "incremental":
        cfg.incremental_since_days = args.since_days
        cfg.known_window_days = args.since_days
        result = run_pipeline(
            config=cfg,
            mode="incremental",
            out_dir=cfg.out_dir,
            incremental=True,
        )
    else:
        cfg.detail_timeout = args.detail_timeout
        cfg.detail_browser_fallback = args.detail_browser_fallback
        if args.headful:
            cfg.listing_headful = True
        if args.out_dir:
            cfg.out_dir = resolve_path(args.out_dir)
        if args.state_db:
            cfg.state_db = resolve_path(args.state_db)
        result = run_pipeline(
            config=cfg,
            mode="single",
            out_dir=cfg.out_dir,
            incremental=False,
            specific_url=args.url,
        )

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
