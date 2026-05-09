#!/usr/bin/env bash
set -euo pipefail

PYTHONPATH=src python -m nbp_scraper.cli full-crawl \
  --out-dir output \
  --mode sale \
  --mode rent \
  --detail-workers 2 \
  --detail-browser-fallback \
  --delay 0.8 \
  --state-db output/state.db
