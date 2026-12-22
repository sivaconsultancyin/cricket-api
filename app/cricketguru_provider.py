"""Polite public-page discovery adapter for CricketGuru.

This first integration deliberately reads only publicly rendered website HTML.
It does not call undocumented/private APIs, bypass authentication, or invent
match data when the website serves a JavaScript-only shell.
"""
import json
import logging
import re
import time
from threading import Lock
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from flask import Blueprint, jsonify

logger = logging.getLogger(__name__)

BASE_URL = "https://www.cricketguru.com"
LIVE_SCORES_URL = BASE_URL + "/live-scores"
REQUEST_TIMEOUT = 10
CACHE_TTL = 30
_HEADERS = {
    "User-Agent": "BigDaddyCricketDataResearch/1.0 (+public-page-reader)",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "en-US,en;q=0.8",
}
_blueprint = Blueprint("cricketguru", __name__, url_prefix="/cricketguru")
_cache_lock = Lock()
_cache = {"expires_at": 0.0, "payload": None}


def _safe_site_url(href):
    url = urljoin(BASE_URL, href or "")
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {
        "cricketguru.com", "www.cricketguru.com"
    }:
        return None
    return url


def _team_names(title):
    if not title:
        return []
    match = re.search(r"^(.+?)\\s+vs\\s+(.+?)(?:,|$)", title, re.I)
    if not match:
        return []
    return [re.sub(r"\\s+", " ", item).strip() for item in match.groups()]


def _match_id_from_url(url):
    path = urlparse(url).path
    match = re.search(r"/match-detail/([^/]+)/(?:info|summary|commentary|scorecard|squad)(?:/|$)", path, re.I)
    return match.group(1) if match else None


def _extract_match_links(soup):
    matches = {}
    for anchor in soup.find_all("a", href=True):
        url = _safe_site_url(anchor["href"])
        if not url:
            continue
        match_id = _match_id_from_url(url)
        if not match_id:
            continue
        title = re.sub(r"\\s+", " ", anchor.get_text(" ", strip=True)).strip()
        if not title:
            title = (anchor.get("title") or "").strip()
        record = matches.setdefault(match_id, {
            "match_id": match_id,
            "title": title or None,
            "teams": _team_names(title),
            "match_url": url,
            "status": "unknown",
            "source": "cricketguru_website",
        })
        if title and (not record["title"] or len(title) > len(record["title"])):
            record["title"] = title
            record["teams"] = _team_names(title)
    return list(matches.values())


def _fetch_public_page():
    response = requests.get(
        LIVE_SCORES_URL,
        headers=_HEADERS,
        timeout=REQUEST_TIMEOUT,
        allow_redirects=True,
    )
    response.raise_for_status()
    final_url = urlparse(response.url)
    if final_url.scheme != "https" or final_url.hostname not in {
        "cricketguru.com", "www.cricketguru.com"
    }:
        raise ValueError("redirect_outside_cricketguru")
    return response.text


def discover_live_scores(force=False):
    now = time.monotonic()
    with _cache_lock:
        if not force and _cache["payload"] is not None and _cache["expires_at"] > now:
            return dict(_cache["payload"])

    try:
        html = _fetch_public_page()
        soup = BeautifulSoup(html, "lxml")
        matches = _extract_match_links(soup)
        scripts = []
        for script in soup.find_all("script", src=True):
            script_url = _safe_site_url(script["src"])
            if script_url:
                scripts.append(script_url)

        # JSON-LD is public structured page metadata when the site supplies it.
        json_ld_blocks = []
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                json_ld_blocks.append(json.loads(script.string or script.get_text()))
            except (TypeError, ValueError):
                continue

        rendered_text = soup.get_text(" ", strip=True)
        js_shell = (
            not matches
            and len(rendered_text) < 1200
            and "Please enable JavaScript" in rendered_text
        )
        payload = {
            "success": True,
            "provider": "cricketguru_website",
            "source_url": LIVE_SCORES_URL,
            "fetched_at": int(time.time()),
            "match_count": len(matches),
            "matches": matches,
            "javascript_required": bool(js_shell),
            "script_urls": scripts[:30],
            "json_ld_count": len(json_ld_blocks),
            "data_status": (
                "javascript_shell_only" if js_shell
                else "public_html_matches_found" if matches
                else "no_match_links_in_public_html"
            ),
        }
    except requests.Timeout:
        payload = {
            "success": False, "provider": "cricketguru_website",
            "error": "upstream_timeout", "match_count": 0, "matches": [],
        }
    except requests.RequestException as exc:
        logger.warning("CricketGuru public page request failed: %s", exc)
        payload = {
            "success": False, "provider": "cricketguru_website",
            "error": "upstream_request_failed", "match_count": 0, "matches": [],
        }
    except ValueError as exc:
        payload = {
            "success": False, "provider": "cricketguru_website",
            "error": str(exc), "match_count": 0, "matches": [],
        }

    with _cache_lock:
        _cache.update(payload=payload, expires_at=time.monotonic() + CACHE_TTL)
    return dict(payload)


@_blueprint.get("/health")
def health():
    return jsonify({
        "success": True,
        "provider": "cricketguru_website",
        "source_url": LIVE_SCORES_URL,
        "mode": "public_html_discovery",
    })


@_blueprint.get("/live-matches")
def live_matches():
    payload = discover_live_scores()
    status = 200 if payload.get("success") else 502
    return jsonify(payload), status


@_blueprint.get("/discover")
def discover():
    payload = discover_live_scores(force=True)
    status = 200 if payload.get("success") else 502
    return jsonify(payload), status


cricketguru_blueprint = _blueprint
