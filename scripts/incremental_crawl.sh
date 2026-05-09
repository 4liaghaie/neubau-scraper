#!/usr/bin/env bash
set -euo pipefail

PYTHONPATH=src python -m nbp_scraper.cli incremental \
  --out-dir output \
  --mode sale \
  --mode rent \
  --since-days 30 \
  --early-stop-threshold 50 \
  --revalidate-rate 0.01 \
  --revalidate-max 50 \
  --detail-workers 2 \
  --detail-browser-fallback \
  --state-db output/state.db
