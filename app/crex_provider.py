"""CREX upcoming-fixture adapter.

The adapter is opt-in: enable CREX_FIXTURES_ENABLED only when the operator
has confirmed the applicable permission or licensed access. It reads the
public schedule page and its linked match-info pages; it does not access
private APIs, credentials, cookies, or authenticated endpoints.
"""
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

CREX_SCHEDULE_URL = "https://crex.com/schedule"
CREX_BASE_URL = "https://crex.com"
REQUEST_TIMEOUT = 4
MAX_MATCH_PAGES = 32
MAX_WORKERS = 8
USER_AGENT = "CricketFixtureReader/1.0"


def _parse_date_heading(text, current_year=None):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return None
    year = current_year or datetime.now(ZoneInfo("Asia/Kolkata")).year
    for candidate in (text, f"{text} {year}"):
        for fmt in ("%a, %d %b %Y", "%A, %d %B %Y", "%d %b %Y",
                    "%a, %d %b", "%A, %d %B", "%d %b"):
            try:
                parsed = datetime.strptime(candidate, fmt)
                return parsed.replace(year=year) if "%Y" not in fmt else parsed
            except ValueError:
                continue
    return None


def _format_from_text(text):
    value = str(text or "").lower()
    if re.search(r"\b(test|five[- ]day)\b", value):
        return "TEST"
    if re.search(r"\b(first[- ]class|four[- ]day)\b", value):
        return "FIRST_CLASS"
    if re.search(r"\b(list\s*a)\b", value):
        return "LIST_A"
    if re.search(r"\b(odi|one[- ]day)\b", value):
        return "ODI"
    if re.search(r"\b(t20i|t20)\b", value):
        return "T20"
    if re.search(r"\b(hundred|100[- ]ball)\b", value):
        return "HUNDRED"
    return None


def _extract_full_teams(soup):
    candidates = []
    for selector in ('meta[property="og:title"]', 'meta[name="twitter:title"]'):
        node = soup.select_one(selector)
        if node and node.get("content"):
            candidates.append(node["content"])
    if soup.title and soup.title.get_text(" ", strip=True):
        candidates.append(soup.title.get_text(" ", strip=True))
    heading = soup.find(["h1", "h2"])
    if heading:
        candidates.append(heading.get_text(" ", strip=True))

    for candidate in candidates:
        cleaned = re.sub(
            r"\s+(?:Live Score|Live Cricket Score|Match Info|Updates|Scorecard|Highlights).*$",
            "", candidate, flags=re.I
        ).strip(" -|")
        parts = re.split(r"\s+vs\.?\s+", cleaned, maxsplit=1, flags=re.I)
        if len(parts) == 2:
            left = re.sub(r"\s+\d+(?:st|nd|rd|th).*?$", "", parts[0], flags=re.I).strip(" ,-")
            right = re.sub(r"\s+\d+(?:st|nd|rd|th).*?$", "", parts[1], flags=re.I).strip(" ,-")
            if left and right and len(left) > 2 and len(right) > 2:
                return [left, right]
    return []


def _match_page_url(href):
    href = str(href or "").strip()
    if href.startswith("/cricket-live-score/"):
        return CREX_BASE_URL + href
    if href.startswith("https://crex.com/cricket-live-score/"):
        return href
    return None


def _slug_id(url):
    slug = str(url or "").rstrip("/").rsplit("/", 1)[-1]
    match = re.search(r"-([A-Za-z0-9]+)$", slug)
    return match.group(1) if match else slug


def _time_from_text(text):
    match = re.search(r"\b(\d{1,2}:\d{2}\s*(?:AM|PM))\b", str(text or ""), re.I)
    return match.group(1).upper().replace(" ", "") if match else None


def parse_crex_schedule(html, now=None):
    """Parse fixture links and their date headings from a CREX schedule HTML page."""
    soup = BeautifulSoup(html or "", "lxml")
    now = now or datetime.now(ZoneInfo("Asia/Kolkata"))
    rows = []
    seen = set()

    for anchor in soup.select('a[href*="/cricket-live-score/"]'):
        url = _match_page_url(anchor.get("href"))
        if not url:
            continue
        match_id = _slug_id(url)
        if not match_id or match_id in seen:
            continue
        seen.add(match_id)

        anchor_text = anchor.get_text(" ", strip=True)
        if not anchor_text:
            continue
        heading = anchor.find_previous(["h2", "h3", "time"])
        heading_text = heading.get_text(" ", strip=True) if heading else ""
        date_value = _parse_date_heading(heading_text, now.year)
        if date_value is None and now.month == 12:
            date_value = _parse_date_heading(heading_text, now.year + 1)
        if date_value and date_value.month < now.month and now.month == 12:
            date_value = date_value.replace(year=now.year + 1)
        time_value = _time_from_text(anchor_text)
        start_time = None
        if date_value and time_value:
            try:
                parsed_time = datetime.strptime(time_value, "%I:%M%p").time()
                start_time = datetime.combine(date_value.date(), parsed_time, tzinfo=ZoneInfo("Asia/Kolkata"))
            except ValueError:
                start_time = None

        rows.append({
            "id": f"CREX-{match_id}",
            "provider_match_id": match_id,
            "match_url": url,
            "card_text": anchor_text,
            "match_date": date_value.date().isoformat() if date_value else None,
            "start_time": start_time.isoformat() if start_time else None,
            "match_format": _format_from_text(anchor_text),
            "status": "Upcoming",
            "source": "CREX",
        })
    return rows


def _enrich_match(row, session=None):
    response = requests.get(
        row["match_url"],
        headers={"Accept": "text/html", "User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")
    teams = _extract_full_teams(soup)
    if len(teams) != 2:
        return None

    title = f"{teams[0]} vs {teams[1]}"
    page_title = ""
    if soup.title:
        page_title = soup.title.get_text(" ", strip=True)
    context = " ".join((row.get("card_text") or "", page_title))
    return {
        **row,
        "teams": teams,
        "title": title,
        "match_format": row.get("match_format") or _format_from_text(context),
        "series": _extract_series(row.get("card_text") or "", teams[1]),
    }


def _extract_series(text, away_team=None):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if away_team and text.lower().endswith(str(away_team).lower()):
        text = text[:-len(str(away_team))].strip()
    match = re.search(
        r"(?:\d+(?:st|nd|rd|th)\s+)?(?:T20I?|ODI|Test|List A|First Class|Hundred)[^,]*,\s*(.+)$",
        text, re.I
    )
    return match.group(1).strip() if match else None


def fetch_crex_upcoming():
    """Fetch CREX fixtures only after explicit operator enablement."""
    if os.environ.get("CREX_FIXTURES_ENABLED", "").strip().lower() not in {"1", "true", "yes"}:
        return []

    response = requests.get(
        CREX_SCHEDULE_URL,
        headers={"Accept": "text/html", "User-Agent": USER_AGENT},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    candidates = parse_crex_schedule(response.text)[:MAX_MATCH_PAGES]
    if not candidates:
        return []

    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(_enrich_match, row): row for row in candidates}
        for future in as_completed(futures):
            try:
                row = future.result()
                if row and row.get("start_time") and len(row.get("teams") or []) == 2:
                    results.append(row)
            except requests.RequestException as exc:
                logger.warning("CREX fixture detail unavailable for %s: %s",
                               futures[future].get("provider_match_id"), exc)
            except Exception:
                logger.exception("CREX fixture parsing failed for %s",
                                 futures[future].get("provider_match_id"))
    return sorted(results, key=lambda item: item["start_time"])
