from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

BASE = "https://www.neubauprojekte.ch"
DATE_DMY_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
PUBLIC_SINCE_RE = re.compile(r"inseriert\s+seit\s+(\d{1,2}\.\d{1,2}\.\d{4})", re.IGNORECASE)
PUBLISHED_AM_RE = re.compile(r"Publiziert\s+am\s+(\d{1,2}\.\d{1,2}\.\d{4})", re.IGNORECASE)
RESEARCHED_AM_RE = re.compile(r"Recherchiert\s+am\s+(\d{1,2}\.\d{1,2}\.\d{4})", re.IGNORECASE)
EMBEDDED_PHONE_RE = re.compile(
    r'(?:"|\\")?(?:firmPhone|phone)(?:"|\\")?\s*:\s*(?:"|\\")(?P<phone>\+?\d[\d\s().-]{6,})(?:"|\\")'
)
VISIBLE_PHONE_RE = re.compile(r"(?:\+41|0)\s*[\d\s()./-]{7,}")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
TRACKING_HOSTS = {"facebook.com", "www.facebook.com", "bat.bing.net"}


def _mojibake_score(value: str) -> int:
    return sum(value.count(token) for token in ("Ã", "Â", "â€", "â€“", "â€”"))


def repair_mojibake(text: str) -> str:
    if not text:
        return text

    def _quality(value: str) -> tuple[int, int]:
        # Lower is better: fewer mojibake tokens and replacement chars.
        return (_mojibake_score(value), value.count("\ufffd"))

    best = text
    best_quality = _quality(best)

    # Repeat decoding steps to catch double-encoded artifacts.
    queue = [text]
    seen = {text}
    for _ in range(2):
        next_queue: list[str] = []
        for current in queue:
            for src_enc in ("latin-1", "cp1252"):
                try:
                    candidate = current.encode(src_enc, errors="strict").decode("utf-8", errors="strict")
                except Exception:
                    continue
                if candidate in seen:
                    continue
                seen.add(candidate)
                next_queue.append(candidate)
                cand_quality = _quality(candidate)
                if cand_quality < best_quality:
                    best = candidate
                    best_quality = cand_quality
        queue = next_queue
        if not queue:
            break

    return best


def clean_text(s: str) -> str:
    repaired = repair_mojibake((s or "").replace("\xa0", " "))
    # Drop undecodable replacement chars so output never contains "�".
    repaired = repaired.replace("\ufffd", " ")
    return re.sub(r"\s+", " ", repaired).strip()


def soup_select_text(soup: BeautifulSoup, selector: str) -> Optional[str]:
    el = soup.select_one(selector)
    return clean_text(el.get_text(" ", strip=True)) if el else None


def parse_any_pub_date(text: str) -> Optional[str]:
    if not text:
        return None

    selected: Optional[tuple[int, int, int]] = None
    for pattern in (PUBLIC_SINCE_RE, PUBLISHED_AM_RE, RESEARCHED_AM_RE, DATE_DMY_RE):
        m = pattern.search(text)
        if m:
            d, mo, y = map(int, m.group(1).split(".") if pattern is not DATE_DMY_RE else m.groups())
            selected = (d, mo, y)
            break

    if not selected:
        return None

    d, mo, y = selected
    try:
        return datetime(y, mo, d).date().isoformat()
    except ValueError:
        return None


def parse_key_value_dl_block(soup: BeautifulSoup) -> dict[str, str]:
    out: dict[str, str] = {}
    header = None
    for h4 in soup.find_all("h4"):
        if "Angaben" in h4.get_text(" ", strip=True):
            header = h4
            break
    if not header:
        return out

    node = header
    while True:
        node = node.find_next_sibling()
        if node is None:
            break
        if getattr(node, "name", None) == "h4":
            break
        if getattr(node, "name", None) != "dl":
            continue
        dt = node.find("dt")
        dd = node.find("dd")
        if not dt or not dd:
            continue
        key = clean_text(dt.get_text(" ", strip=True))
        val = clean_text(dd.get_text(" ", strip=True))
        if key and val:
            out[key] = val

    return out


def extract_header_badges(soup: BeautifulSoup) -> str:
    h1 = soup.select_one("h1")
    if not h1:
        return ""
    parent = h1.parent
    for _ in range(3):
        if parent is None:
            break
        txt = clean_text(parent.get_text(" ", strip=True))
        if "CHF" in txt or "Zimmer" in txt or "Zi" in txt or "m²" in txt:
            return txt
        parent = parent.parent
    return clean_text(h1.parent.get_text(" ", strip=True) if h1.parent else "")


def extract_price_surface_rooms(
    soup: BeautifulSoup, details_kv: dict[str, str]
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    price = None
    surface = None
    rooms = None

    for key in list(details_kv.keys()):
        k = key.strip().lower()
        if k.startswith("kaufpreis") or k.startswith("mietpreis"):
            price = details_kv[key]
            break

    if "Wohnfläche" in details_kv:
        surface = details_kv["Wohnfläche"]
    elif "Grundstücksfläche" in details_kv:
        surface = details_kv["Grundstücksfläche"]

    if "Anzahl Zimmer" in details_kv:
        rooms = details_kv["Anzahl Zimmer"]
        if rooms.endswith("Zi"):
            rooms = rooms.replace("Zi", "Zimmer").strip()

    header_txt = extract_header_badges(soup)
    if not price:
        m_price = re.search(r"(CHF\s*[\d'.,]+(?:\s*bis\s*[\d'.,]+)?)", header_txt)
        if m_price:
            price = clean_text(m_price.group(1))
        elif "Preis auf Anfrage" in header_txt:
            price = "Preis auf Anfrage"

    if not surface:
        m_surface = re.search(r"(\d+(?:[.,]\d+)?\s*(?:bis\s*\d+(?:[.,]\d+)?)?\s*m²)", header_txt)
        if m_surface:
            surface = clean_text(m_surface.group(1))

    if not rooms:
        m_rooms = re.search(
            r"(\d+(?:[.,]\d+)?(?:\s*/\s*\d+(?:[.,]\d+)?)+|\d+(?:[.,]\d+)?)\s*(Zimmer|Zi)",
            header_txt,
        )
        if m_rooms:
            rooms = clean_text(m_rooms.group(1)).replace(",", ".")

    return price, surface, rooms


def extract_images(soup: BeautifulSoup) -> list[str]:
    urls: set[str] = set()

    for img in soup.select("img[src]"):
        src = (img.get("src") or "").strip()
        if not src:
            continue
        if src.startswith("/_nuxt/") or src.endswith(".svg"):
            continue
        absolute = urljoin(BASE, src) if src.startswith("/") else src
        parsed = urlparse(absolute)
        host = (parsed.netloc or "").lower()
        path = (parsed.path or "").lower()
        if host in TRACKING_HOSTS:
            continue
        if not any(path.endswith(ext) for ext in IMAGE_EXTENSIONS):
            continue
        urls.add(absolute)

    return sorted(urls)


def normalize_phone(raw: str) -> Optional[str]:
    phone = clean_text(raw)
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 7:
        return None
    return phone


def extract_phone_from_embedded_state(html: str) -> Optional[str]:
    if not html:
        return None
    m = EMBEDDED_PHONE_RE.search(html)
    if not m:
        return None
    return normalize_phone(m.group("phone"))


def extract_visible_phone(soup: BeautifulSoup) -> Optional[str]:
    for a in soup.select("a[href^='tel:']"):
        href = clean_text(a.get("href") or "")
        if href.lower().startswith("tel:"):
            normalized = normalize_phone(href[4:])
            if normalized:
                return normalized

    text = clean_text(soup.get_text(" ", strip=True))
    m = VISIBLE_PHONE_RE.search(text)
    if not m:
        return None
    return normalize_phone(m.group(0))


def looks_like_address(line: str) -> bool:
    s = clean_text(line)
    if not s:
        return False
    if not re.search(r"\d", s):
        return False
    if "," in s:
        return True
    if re.search(r"\b\d{4,5}\b", s):
        return True
    return False


def looks_like_role(line: str) -> bool:
    s = clean_text(line)
    if not s:
        return False
    bad_phrases = ("gibt Ihnen gerne Auskunft", "Nummer Anzeigen", "Auch inseriert auf")
    if any(p.lower() in s.lower() for p in bad_phrases):
        return False
    if looks_like_address(s):
        return False
    office_tokens = ("Büro", "Office", "Filiale", "Agentur", "Team", "Service")
    if any(token.lower() in s.lower() for token in office_tokens):
        return True
    return len(s) <= 40


def is_placeholder_text(value: str) -> bool:
    s = clean_text(value).lower()
    if not s:
        return False
    placeholder_tokens = ("lorem ipsum", "dolor sit amet", "consectetur", "placeholder")
    return any(tok in s for tok in placeholder_tokens)


def extract_contact(soup: BeautifulSoup, html: str) -> dict[str, Any]:
    contact: dict[str, Any] = {
        "contact_person_name": None,
        "contact_person_role": None,
        "provider_name": None,
        "provider_logo": None,
        "phone": None,
        "phone_requires_click": True,
        "provider_address": None,
        "contact_chiffre": None,
        "is_anonymous": False,
    }

    kontakt_h = soup.find(lambda tag: tag.name in ("h2", "h3") and "Kontakt" in tag.get_text(" ", strip=True))
    container = kontakt_h.find_parent() if kontakt_h else None

    if container:
        prov_img = container.select_one('a[href*="/anbieter"] img[alt][src]')
        if prov_img:
            contact["provider_logo"] = (prov_img.get("src") or "").strip() or None
            alt = clean_text(prov_img.get("alt") or "")
            if alt:
                contact["provider_name"] = alt

        name_li = container.select_one("li.font-semibold")
        if name_li:
            first_line = clean_text(name_li.get_text(" ", strip=True))
            if first_line and not is_placeholder_text(first_line):
                contact["contact_person_name"] = first_line

        lines = [clean_text(li.get_text(" ", strip=True)) for li in container.select("ul.list-none li")]
        lines = [line for line in lines if line]

        if len(lines) >= 2:
            second = lines[1]
            if looks_like_address(second):
                contact["provider_address"] = second
            elif looks_like_role(second) and not is_placeholder_text(second):
                contact["contact_person_role"] = second

        txt = clean_text(container.get_text(" ", strip=True))
        if "Chiffre" in txt:
            m = re.search(r"\b(Chiffre\s+\S+)\b", txt)
            if m:
                contact["contact_chiffre"] = clean_text(m.group(1))
                contact["is_anonymous"] = True
                if not contact["provider_name"]:
                    contact["provider_name"] = contact["contact_chiffre"]

        if contact["contact_person_name"] and not contact["provider_name"]:
            if any(tok in contact["contact_person_name"] for tok in ("AG", "GmbH", "SA", "Sàrl", "Ltd", "Inc", "Immobil", "Real")):
                contact["provider_name"] = contact["contact_person_name"]
                contact["contact_person_name"] = None

    phone = extract_phone_from_embedded_state(html)
    if not phone:
        phone = extract_visible_phone(soup)

    if phone:
        contact["phone"] = phone
        contact["phone_requires_click"] = False

    return contact


def extract_address_region(soup: BeautifulSoup, details_kv: dict[str, str]) -> dict[str, Optional[str]]:
    out: dict[str, Optional[str]] = {
        "address_full": None,
        "street": None,
        "zip": None,
        "city": None,
        "region": None,
    }

    if details_kv.get("Adresse"):
        out["street"] = details_kv["Adresse"]

    if details_kv.get("PLZ/Ort"):
        m = re.search(r"(\d{4,5})\s+(.+)$", details_kv["PLZ/Ort"])
        if m:
            out["zip"] = m.group(1)
            out["city"] = clean_text(m.group(2))
        else:
            out["city"] = details_kv["PLZ/Ort"]

    if details_kv.get("Region"):
        out["region"] = details_kv["Region"]

    if not (out["street"] or out["zip"] or out["city"]):
        for p in soup.find_all("p"):
            if p.find("svg"):
                txt = clean_text(p.get_text(" ", strip=True))
                if re.search(r"\b\d{4,5}\b", txt) and len(txt) <= 140:
                    out["address_full"] = txt
                    break

    if not out["address_full"]:
        parts: list[str] = []
        if out["street"]:
            parts.append(out["street"])
        if out["zip"] and out["city"]:
            parts.append(f"{out['zip']} {out['city']}")
        elif out["zip"]:
            parts.append(out["zip"])
        elif out["city"]:
            parts.append(out["city"])
        if parts:
            out["address_full"] = clean_text(", ".join(parts))

    return out


def extract_description(soup: BeautifulSoup) -> tuple[str, str]:
    title = soup_select_text(soup, "#description h3") or ""
    desc_container = soup.select_one("#description .description")
    desc_text = clean_text(desc_container.get_text(" ", strip=True)) if desc_container else ""
    return title, desc_text


def scrape_project(url: str, html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "lxml")

    pub_raw = soup_select_text(soup, "p.text-xs.text-gray-link") or ""
    published_iso = parse_any_pub_date(pub_raw)

    details_kv = parse_key_value_dl_block(soup)
    price_range, surface_range, room_count = extract_price_surface_rooms(soup, details_kv)
    desc_title, desc_text = extract_description(soup)
    addr = extract_address_region(soup, details_kv)
    contact = extract_contact(soup, html)

    return {
        "url": url,
        "title": soup_select_text(soup, "h1"),
        "published_raw": pub_raw or None,
        "published_date": published_iso,
        "price_range": price_range,
        "surface_range": surface_range,
        "room_count": room_count,
        "description_title": desc_title,
        "description": desc_text or None,
        "address": addr,
        "contact": contact,
        "image_urls": extract_images(soup),
        "details": details_kv,
        "scraped_at_unix": int(datetime.utcnow().timestamp()),
    }
