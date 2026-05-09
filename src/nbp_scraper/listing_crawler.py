from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Optional
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

from playwright.sync_api import TimeoutError as PWTimeoutError
from playwright.sync_api import sync_playwright

BASE = "https://www.neubauprojekte.ch"


@dataclass
class PageResult:
    page: int
    url: str
    urls: list[str]
    last_page_detected: Optional[int]


def set_query_param(url: str, key: str, value: str) -> str:
    u = urlparse(url)
    q = parse_qs(u.query, keep_blank_values=True)
    q[key] = [str(value)]
    new_query = urlencode(q, doseq=True)
    return urlunparse((u.scheme, u.netloc, u.path, u.params, new_query, u.fragment))


def get_query_param(url: str, key: str, default: Optional[str] = None) -> Optional[str]:
    u = urlparse(url)
    q = parse_qs(u.query, keep_blank_values=True)
    return q.get(key, [default])[0]


def detect_last_page_from_html(html: str) -> Optional[int]:
    nums = [int(n) for n in re.findall(r'class="page-link[^"]*">(\d+)<', html)]
    return max(nums) if nums else None


def auto_accept_consent(page) -> None:
    selectors = [
        "button:has-text('Akzeptieren')",
        "button:has-text('Accept')",
        "button:has-text('I agree')",
        "button:has-text('Alle akzeptieren')",
        "button:has-text('OK')",
    ]
    for sel in selectors:
        try:
            btn = page.locator(sel)
            if btn.count() and btn.first.is_visible():
                btn.first.click(timeout=1500)
                time.sleep(0.3)
                return
        except Exception:
            continue


def scroll_to_load(page, steps: int = 7, pause: float = 0.35) -> None:
    for _ in range(steps):
        page.mouse.wheel(0, 1800)
        time.sleep(pause)


def extract_listing_urls_dom(page) -> list[str]:
    items = page.eval_on_selector_all(
        "a[href^='/listing/']",
        """
        els => els.map((a) => {
            const href = a.getAttribute('href');
            const card = a.closest('.card') || a;
            const wrapper = card.parentElement || card;
            const hasLock = !!wrapper.querySelector('.card-locked-overlay, .locked, .bg-locked');
            const text = (wrapper.textContent || '').toLowerCase();
            const premiumOnly =
              hasLock ||
              text.includes('exklusiv recherchiert') ||
              text.includes('jetzt upgraden') ||
              text.includes('freischalten');
            return { href, premiumOnly };
        })
        """,
    )
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        href = item.get("href")
        if not isinstance(href, str) or not href.startswith("/listing/"):
            continue
        if bool(item.get("premiumOnly")):
            continue
        absolute = urljoin(BASE, href)
        if absolute in seen:
            continue
        seen.add(absolute)
        out.append(absolute)
    return out


def load_and_extract(page, url: str, retries: int = 3) -> tuple[list[str], str]:
    last_html = ""
    for _attempt in range(1, retries + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            auto_accept_consent(page)
            try:
                page.wait_for_selector("ul.pagination, .pagination, section, main", timeout=12_000)
            except PWTimeoutError:
                pass
            time.sleep(0.6)
            scroll_to_load(page, steps=7, pause=0.35)
            urls = extract_listing_urls_dom(page)
            last_html = page.content()
            if urls:
                return urls, last_html
            time.sleep(0.8)
        except Exception:
            last_html = page.content() if page else ""

        try:
            page.reload(wait_until="domcontentloaded", timeout=45_000)
        except Exception:
            pass

    return [], last_html


def crawl_listing_seed(
    seed_url: str,
    *,
    max_pages: int,
    delay: float,
    retries: int,
    headful: bool,
    logger,
    on_page: Optional[Callable[[PageResult], bool]] = None,
) -> dict[str, int | None]:
    start_page = int(get_query_param(seed_url, "page", "1") or 1)
    pages_scraped = 0
    last_page = None

    try:
        playwright_ctx = sync_playwright()
        p = playwright_ctx.__enter__()
    except Exception as exc:
        raise RuntimeError(
            "Playwright could not start Chromium. Verify browser install and OS permissions."
        ) from exc

    try:
        browser = p.chromium.launch(headless=not headful)
        context = browser.new_context()
        page = context.new_page()

        first_url = set_query_param(seed_url, "page", "1")
        urls, html = load_and_extract(page, first_url, retries=retries)
        last_page = detect_last_page_from_html(html)
        logger.info(
            "listing bootstrap complete",
            extra={"seed": seed_url, "page": 1, "last_page": last_page, "urls": len(urls)},
        )

        if start_page == 1:
            pages_scraped += 1
            stop = on_page(PageResult(1, first_url, urls, last_page)) if on_page else False
            if stop:
                browser.close()
                return {"pages": pages_scraped, "last_page": last_page}

        current = start_page if start_page != 1 else 2
        while True:
            if max_pages and pages_scraped >= max_pages:
                break
            if last_page and current > last_page:
                break

            url = set_query_param(seed_url, "page", str(current))
            urls, _ = load_and_extract(page, url, retries=retries)
            pages_scraped += 1
            logger.info(
                "listing page crawled",
                extra={"seed": seed_url, "page": current, "urls": len(urls)},
            )

            stop = on_page(PageResult(current, url, urls, last_page)) if on_page else False
            if stop:
                break

            current += 1
            time.sleep(max(delay, 0.0))

        browser.close()
    finally:
        try:
            playwright_ctx.__exit__(None, None, None)
        except Exception:
            pass

    return {"pages": pages_scraped, "last_page": last_page}

