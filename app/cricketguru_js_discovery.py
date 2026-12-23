"""Inspect CricketGuru public JavaScript for API and authentication-flow hints.

This endpoint is diagnostic only. It never extracts or returns credentials,
tokens, cookies, or request payloads, and never calls discovered API routes.
"""
import logging
import re
from urllib.parse import urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from flask import Blueprint, jsonify

from app.cricketguru_provider import (
    LIVE_SCORES_URL,
    REQUEST_TIMEOUT,
    _HEADERS,
    _safe_site_url,
    _fetch_public_page,
)

logger = logging.getLogger(__name__)
javascript_discovery_blueprint = Blueprint(
    "cricketguru_javascript_discovery", __name__, url_prefix="/cricketguru"
)

_MAX_SCRIPTS = 8
_MAX_SCRIPT_CHARS = 3_000_000
_ABSOLUTE_URL = re.compile(r"""(?:https?:)?//[A-Za-z0-9.-]+(?::\d+)?/[^\s"'\x60<>\\]*""", re.I)
_API_PATH = re.compile(
    r"""['"\x60]((?:/api/|/v[0-9]+/|/graphql\b|/live[-_/]?matches\b|/matches/)[^'"\x60\s<>\\]*)""",
    re.I,
)
_BASE_URL = re.compile(
    r"""(?:baseURL|apiBaseUrl|apiUrl|API_URL)\s*[:=]\s*['"\x60]([^'"\x60]+)['"\x60]""",
    re.I,
)
_ROUTE_HINT = re.compile(
    r"""['"\x60]((?:/api)?/(?:live[-_/]?matches?|matches?|scores?|scorecard|fixtures?|series|cricket|innings|commentary)(?:/[A-Za-z0-9_.$:{}-]+){0,5}/?)(?:\?[^'"\x60]*)?['"\x60]""",
    re.I,
)
# Only boolean/category hints are returned. Never return matched source text.
_AUTH_HINT_PATTERNS = {
    "google_oauth": re.compile(r"GoogleAuthProvider|accounts\.google\.com|google\.accounts\.oauth", re.I),
    "firebase_auth": re.compile(r"firebase/auth|signInWithPopup|signInWithRedirect|onAuthStateChanged", re.I),
    "identity_token_flow": re.compile(r"getIdToken\s*\(|idToken|identity_token", re.I),
    "bearer_authorization": re.compile(r"Authorization.{0,20}Bearer|Bearer\s*\$\{|Bearer\s*\+", re.I),
    "basic_authorization": re.compile(r"Authorization.{0,20}Basic|btoa\s*\(", re.I),
    "cookie_or_credentials_mode": re.compile(r"withCredentials|credentials\s*:\s*['\"]include['\"]", re.I),
    "oauth_token_exchange": re.compile(r"oauth/token|token_endpoint|access_token", re.I),
}
_MEDIA_HOSTS = {"vimeo.com", "www.vimeo.com", "vzaar.com", "www.vzaar.com"}
_STATIC_HOST_PREFIXES = ("cdn.", "static.", "assets.")


def _clean_candidate(value):
    value = value.replace("\\/", "/").strip()
    if not value or len(value) > 500:
        return None
    if value.startswith("//"):
        value = "https:" + value
    if value.startswith("http://") or value.startswith("https://"):
        parsed = urlparse(value)
        if not parsed.hostname:
            return None
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", "", ""))
    if value.startswith("/") and not value.startswith("//"):
        return value.split("?", 1)[0].split("#", 1)[0]
    return None


def _extract_api_candidates(source):
    """Return API-looking origins/routes, excluding known media and static CDNs."""
    found = set()
    for pattern in (_ABSOLUTE_URL, _API_PATH, _BASE_URL):
        for match in pattern.finditer(source):
            candidate = _clean_candidate(
                match.group(1) if pattern is not _ABSOLUTE_URL else match.group(0)
            )
            if not candidate:
                continue
            parsed = urlparse(candidate)
            host = (parsed.hostname or "").lower()
            path = parsed.path.lower()
            if host in _MEDIA_HOSTS or host.startswith(_STATIC_HOST_PREFIXES):
                continue
            if (
                candidate.startswith("/")
                or host.startswith("api.")
                or any(token in path for token in ("/api/", "/v1/", "/v2/", "/graphql", "/live", "/matches/"))
            ):
                found.add(candidate)
    return sorted(found)


def _extract_route_hints(source):
    """Extract likely cricket-data paths without returning query strings or secrets."""
    routes = set()
    for match in _ROUTE_HINT.finditer(source):
        route = _clean_candidate(match.group(1))
        if route and route.startswith("/"):
            routes.add(route)
    return sorted(routes)[:200]


def _extract_auth_hints(source):
    """Return safe auth-mechanism labels, never tokens, cookies, or source snippets."""
    return sorted(name for name, pattern in _AUTH_HINT_PATTERNS.items() if pattern.search(source))


def inspect_public_javascript():
    try:
        html = _fetch_public_page(LIVE_SCORES_URL)
        soup = BeautifulSoup(html, "lxml")
        script_urls = []
        for tag in soup.find_all("script", src=True):
            safe = _safe_site_url(tag.get("src"))
            if safe and safe not in script_urls:
                script_urls.append(safe)

        inspected = []
        candidates = set()
        route_hints = set()
        auth_hints = set()
        total_chars = 0
        for script_url in script_urls[:_MAX_SCRIPTS]:
            try:
                response = requests.get(
                    script_url,
                    headers={**_HEADERS, "Accept": "application/javascript,text/javascript,*/*"},
                    timeout=REQUEST_TIMEOUT,
                    allow_redirects=False,
                    stream=True,
                )
                if 300 <= response.status_code < 400:
                    inspected.append({"script_url": script_url, "status": "redirect_rejected"})
                    continue
                response.raise_for_status()
                final = urlparse(response.url)
                if final.scheme != "https" or final.hostname not in {
                    "cricketguru.com", "www.cricketguru.com"
                }:
                    inspected.append({"script_url": script_url, "status": "host_rejected"})
                    continue
                remaining = max(0, _MAX_SCRIPT_CHARS - total_chars)
                chunks = []
                size = 0
                for chunk in response.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    accepted = chunk[: remaining - size]
                    chunks.append(accepted)
                    size += len(accepted)
                    if size >= remaining:
                        break
                source = b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")
                total_chars += len(source)
                found = _extract_api_candidates(source)
                routes = _extract_route_hints(source)
                auth = _extract_auth_hints(source)
                candidates.update(found)
                route_hints.update(routes)
                auth_hints.update(auth)
                inspected.append({
                    "script_url": script_url,
                    "status": "inspected",
                    "characters_scanned": len(source),
                    "candidate_count": len(found),
                    "route_hint_count": len(routes),
                    "auth_hint_count": len(auth),
                })
                if total_chars >= _MAX_SCRIPT_CHARS:
                    break

            except requests.Timeout:
                inspected.append({"script_url": script_url, "status": "timeout"})
            except requests.RequestException as exc:
                logger.warning("CricketGuru JavaScript fetch failed: %s", exc)
                inspected.append({"script_url": script_url, "status": "request_failed"})

        return {
            "success": True,
            "provider": "cricketguru_website",
            "source_url": LIVE_SCORES_URL,
            "mode": "public_javascript_bundle_inspection",
            "script_count": len(script_urls),
            "scripts_inspected": len([item for item in inspected if item["status"] == "inspected"]),
            "scripts": inspected,
            "api_candidate_count": len(candidates),
            "api_candidates": sorted(candidates)[:200],
            "api_route_hint_count": len(route_hints),
            "api_route_hints": sorted(route_hints)[:200],
            "auth_flow_hints": sorted(auth_hints),
            "auth_flow_hint_count": len(auth_hints),
            "data_status": "javascript_assets_inspected" if inspected else "no_javascript_assets_found",
            "note": (
                "Auth hints identify code patterns only; no credentials, tokens, cookies, "
                "or private session data are collected. API routes remain unverified."
            ),
        }
    except requests.Timeout:
        return {
            "success": False, "provider": "cricketguru_website",
            "error": "upstream_timeout", "data_status": "upstream_unavailable",
        }
    except requests.RequestException as exc:
        logger.warning("CricketGuru page fetch for JavaScript discovery failed: %s", exc)
        return {
            "success": False, "provider": "cricketguru_website",
            "error": "upstream_request_failed", "data_status": "upstream_unavailable",
        }


@javascript_discovery_blueprint.get("/javascript-discovery")
def javascript_discovery():
    payload = inspect_public_javascript()
    return jsonify(payload), 200 if payload.get("success") else 502
