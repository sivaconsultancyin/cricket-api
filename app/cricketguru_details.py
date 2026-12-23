"""Public CricketGuru match-page reader.

Only reads pages reachable without authentication. A JavaScript shell is reported
as unavailable data rather than being treated as an empty scorecard or squad.
"""
import logging
import re
import time
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from flask import Blueprint, jsonify

logger = logging.getLogger(__name__)
BASE_URL = "https://www.cricketguru.com"
_TIMEOUT = 10
_HEADERS = {
    "User-Agent": "BigDaddyCricketDataResearch/1.0 (+public-page-reader)",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.8",
}
cricketguru_details_blueprint = Blueprint(
    "cricketguru_details", __name__, url_prefix="/cricketguru"
)


def _safe_match_parts(match_id, slug, tab):
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,120}", match_id or ""):
        return False
    if not re.fullmatch(r"[A-Za-z0-9-]{2,180}", slug or ""):
        return False
    return tab in {"info", "summary", "commentary", "scorecard", "squad", "highlights"}


def _read_public_match_page(match_id, slug, tab):
    if not _safe_match_parts(match_id, slug, tab):
        return {
            "success": False, "provider": "cricketguru_website",
            "error": "invalid_match_path", "data_status": "invalid_request",
        }, 400

    url = f"{BASE_URL}/match-detail/{match_id}/{tab}/{slug}"
    try:
        response = requests.get(
            url, headers=_HEADERS, timeout=_TIMEOUT, allow_redirects=True
        )
        response.raise_for_status()
        final = urlparse(response.url)
        if final.scheme != "https" or final.hostname not in {
            "cricketguru.com", "www.cricketguru.com"
        }:
            raise ValueError("redirect_outside_cricketguru")
        soup = BeautifulSoup(response.text, "lxml")
        page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
        heading = soup.find(["h1", "h2"])
        heading_text = heading.get_text(" ", strip=True) if heading else ""
        visible_text = re.sub(r"\\s+", " ", soup.get_text(" ", strip=True)).strip()
        js_shell = (
            "Please enable JavaScript to continue using this application."
            in visible_text
        )

        # Extract only explicit, visible labels. Do not infer toss or innings.
        fields = {}
        for label in (
            "Series", "Match", "Date & Time", "Venue", "Umpires",
            "Third Umpire", "Match Referee", "Stadium", "City", "Capacity",
        ):
            match = re.search(
                rf"(?:^| )\\b{re.escape(label)}\\s*:?\\s*(.{{1,180}}?)(?=\\s+(?:"
                r"Series|Match|Date & Time|Venue|Umpires|Third Umpire|"
                r"Match Referee|Stadium|City|Capacity|Recent Performance|"
                r"Venue Details|Venue Weather|Updated at)\\b|$)",
                visible_text,
                re.I,
            )
            if match:
                fields[label.lower().replace(" ", "_")] = match.group(1).strip(" :")

        teams = []
        title_match = re.search(
            r"^(.+?)\\s+vs\\s+(.+?)(?:,| \\||$)", page_title or heading_text, re.I
        )
        if title_match:
            teams = [part.strip() for part in title_match.groups()]

        payload = {
            "success": True,
            "provider": "cricketguru_website",
            "match_id": match_id,
            "tab": tab,
            "source_url": url,
            "fetched_at": int(time.time()),
            "page_title": page_title or None,
            "match_title": heading_text or None,
            "teams": teams,
            "fields": fields,
            "javascript_required": bool(js_shell),
            "data_status": (
                "javascript_shell_only" if js_shell
                else "visible_public_page_content" if visible_text
                else "empty_public_page"
            ),
            "visible_text": visible_text[:12000],
        }
        return payload, 200
    except requests.Timeout:
        return {
            "success": False, "provider": "cricketguru_website",
            "match_id": match_id, "tab": tab, "error": "upstream_timeout",
            "data_status": "upstream_unavailable",
        }, 502
    except requests.RequestException as exc:
        logger.warning("CricketGuru match page request failed: %s", exc)
        return {
            "success": False, "provider": "cricketguru_website",
            "match_id": match_id, "tab": tab, "error": "upstream_request_failed",
            "data_status": "upstream_unavailable",
        }, 502
    except ValueError as exc:
        return {
            "success": False, "provider": "cricketguru_website",
            "match_id": match_id, "tab": tab, "error": str(exc),
            "data_status": "invalid_upstream_redirect",
        }, 502


@cricketguru_details_blueprint.get(
    "/match/<match_id>/<tab>/<slug>"
)
def match_page(match_id, tab, slug):
    payload, status = _read_public_match_page(match_id, slug, tab)
    return jsonify(payload), status
