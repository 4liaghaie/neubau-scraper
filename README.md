# nbp-scraper (Phase 1)

Production-ready Phase-1 scraper for https://www.neubauprojekte.ch with:
- Playwright listing crawl (pagination, consent, lazy-load)
- Requests + BeautifulSoup detail extraction
- SQLite state for dedupe/incremental updates
- Early-stop logic for newest-first incremental runs
- Revalidation sampling for known records
- Structured JSON-line logging
- Per-run NDJSON outputs and summary files

## Project Layout

- `src/nbp_scraper/config.py`: dataclass/env config
- `src/nbp_scraper/logging_setup.py`: JSON-line logging to stdout and run file
- `src/nbp_scraper/http.py`: requests session with retry/backoff
- `src/nbp_scraper/listing_crawler.py`: Playwright listing crawler module
- `src/nbp_scraper/detail_scraper.py`: requests/bs4 detail parser
- `src/nbp_scraper/storage.py`: SQLite state, canonical URL, hashes, run metadata
- `src/nbp_scraper/pipeline.py`: orchestration (seeds, incremental/full)
- `src/nbp_scraper/cli.py`: CLI entrypoint
- `scripts/full_crawl.sh`, `scripts/incremental_crawl.sh`: example jobs

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -e .
playwright install chromium
```

## CLI

### Full crawl

```bash
PYTHONPATH=src python -m nbp_scraper.cli full-crawl --out-dir output --mode sale --mode rent
```

### Incremental crawl

```bash
PYTHONPATH=src python -m nbp_scraper.cli incremental \
  --out-dir output \
  --mode sale --mode rent \
  --since-days 30 \
  --early-stop-threshold 50 \
  --revalidate-rate 0.01 \
  --revalidate-max 50
```

### Single URL scrape

```bash
PYTHONPATH=src python -m nbp_scraper.cli scrape-url --url "https://www.neubauprojekte.ch/listing/..."
```

## Key Options

- `--headful`: run listing browser visibly
- `--max-pages`: hard limit per seed (`0` = unlimited)
- `--delay`: listing page delay in seconds
- `--detail-workers`: detail thread pool size
- `--detail-timeout`: detail request timeout
- `--detail-browser-fallback` / `--no-detail-browser-fallback`: allow Playwright fallback for Cloudflare-blocked detail pages
- `--state-db`: sqlite path (default `output/state.db`)
- `--early-stop-threshold`: incremental consecutive-known threshold
- `--revalidate-rate`: probabilistic revalidate rate for known URLs
- `--revalidate-max`: cap on revalidated known URLs

## Output

Each run writes:
- `output/<run_id>/items.ndjson`
- `output/<run_id>/summary.json`
- `output/<run_id>/errors.ndjson` (only if errors)
- `output/<run_id>/run.log` (structured JSON lines)

Default paths are anchored to the repository root (not current working directory), so running from `src/` still writes to `<repo>/output`.

SQLite tables:
- `listings(url, first_seen_ts, last_seen_ts, last_hash, last_published_date, last_scraped_ts, status)`
- `runs(run_id, started_ts, finished_ts, mode, seed, pages, urls_found, new, updated, unchanged, failed)`

## Incremental Strategy

- Seeds use fixed newest-first listing URLs for `sale` and `rent` modes (`orderBy=created&order=desc`), without canton-by-canton expansion.
- Premium/locked listings (for example cards labeled `Exklusiv Recherchiert`) are skipped at listing discovery time.
- Canonical URL normalization strips fragments, normalizes trailing slash, and removes tracking query params.
- During incremental runs, early stop triggers when `N` consecutive URLs are already known, recently seen, and have `published_date <= current max known published date`.
- Known URLs can still be revalidated via `revalidate_rate` and `revalidate_max`.

## Phone Handling

- No Playwright for phone extraction.
- `phone_requires_click` stays `true` unless phone is visible in static HTML (`tel:`/visible text) or embedded state.

## Client Acceptance Validation

Run these before handoff:

```bash
PYTHONPATH=src python -m nbp_scraper.cli scrape-url --url "https://www.neubauprojekte.ch/listing/..."
PYTHONPATH=src python -m nbp_scraper.cli incremental --mode sale --mode rent --max-pages 2 --detail-workers 1
```

Check in latest `output/<run_id>/`:
- `summary.json` contains non-zero `urls_found`
- `items.ndjson` has extracted project records
- `run.log` has structured JSON lines
- `errors.ndjson` contains only transient failures

## Docker

Build and run:

```bash
docker compose build
docker compose run --rm nbp-scraper incremental --out-dir output --mode sale --mode rent
```

## Cron Example

Run daily incremental at 03:10:

```cron
10 3 * * * cd /opt/nbp-scraper && /usr/bin/docker compose run --rm nbp-scraper incremental --out-dir output --mode sale --mode rent >> /opt/nbp-scraper/output/cron.log 2>&1
```
