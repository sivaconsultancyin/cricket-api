import re
import json
from datetime import datetime, timezone
import random
import requests
import logging
from bs4 import BeautifulSoup
from .config import Config

logger = logging.getLogger(__name__)

def get_random_agent():
    return random.choice(Config.USER_AGENTS)

def fetch_page(url):
    headers = {
        'User-Agent': get_random_agent(),
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5',
        'Cache-Control': 'no-cache'
    }
    try:
        resp = requests.get(url, headers=headers, timeout=Config.REQUEST_TIMEOUT)
        resp.raise_for_status()
        logger.debug(f"Fetched {url}, status {resp.status_code}")
        return BeautifulSoup(resp.content, 'lxml'), None
    except requests.exceptions.Timeout:
        logger.error(f"Timeout fetching {url}")
        return None, "timeout"
    except requests.exceptions.ConnectionError:
        logger.error(f"Connection error fetching {url}")
        return None, "connection_error"
    except requests.exceptions.HTTPError as e:
        logger.error(f"HTTP error {e.response.status_code} fetching {url}")
        return None, f"http_{e.response.status_code}"
    except Exception as e:
        logger.error(f"Unexpected error fetching {url}: {e}")
        return None, "unknown"

# ----------------------------------------------------------------------
# Live matches extraction with title cleaning
# ----------------------------------------------------------------------
def _walk_match_metadata(value, match_id):
    """Find structured Cricbuzz match metadata embedded in homepage scripts."""
    if isinstance(value, dict):
        info = value.get("matchInfo") if isinstance(value.get("matchInfo"), dict) else value
        candidate_id = info.get("matchId") or info.get("match_id")
        if str(candidate_id or "") == str(match_id):
            return info
        for child in value.values():
            found = _walk_match_metadata(child, match_id)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _walk_match_metadata(child, match_id)
            if found:
                return found
    return None


def _homepage_match_metadata(soup, match_id):
    """Read structured match details without issuing per-match HTTP requests."""
    for script in soup.find_all("script"):
        raw = script.string or script.get_text()
        if not raw or "matchId" not in raw:
            continue
        candidates = [raw.strip()]
        # Some server-rendered payloads wrap JSON in a JavaScript assignment.
        first = raw.find("{")
        last = raw.rfind("}")
        if first >= 0 and last > first:
            candidates.append(raw[first:last + 1])
        for candidate in candidates:
            try:
                payload = json.loads(candidate)
            except (TypeError, ValueError):
                continue
            found = _walk_match_metadata(payload, match_id)
            if found:
                return found
    return None


def _metadata_team_name(team):
    if isinstance(team, dict):
        return (team.get("teamName") or team.get("name") or
                team.get("teamSName") or team.get("shortName"))
    return team if isinstance(team, str) else None


def _metadata_start_time(metadata):
    if not metadata:
        return None
    value = metadata.get("startDate") or metadata.get("startTime") or metadata.get("start_time")
    if value is None:
        return None
    try:
        # Cricbuzz match-list payloads commonly encode startDate in epoch ms.
        numeric = int(value)
        if numeric > 10_000_000_000:
            return datetime.fromtimestamp(numeric / 1000, tz=timezone.utc).isoformat()
        if numeric > 1_000_000_000:
            return datetime.fromtimestamp(numeric, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return str(value).strip() or None


def extract_match_date(metadata=None):
    """Return a source-backed ISO date; never infer a calendar date from a clock-only label."""
    if not isinstance(metadata, dict):
        return None
    value = metadata.get("startDate") or metadata.get("startTime") or metadata.get("start_time")
    if value is None:
        return None
    try:
        numeric = int(value)
        if numeric > 10_000_000_000:
            return datetime.fromtimestamp(numeric / 1000, tz=timezone.utc).date().isoformat()
        if numeric > 1_000_000_000:
            return datetime.fromtimestamp(numeric, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    raw = str(value).strip()
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def _card_team_names(card):
    """Extract both team labels from the match card's dedicated team nodes."""
    names = []
    selectors = (
        "[class*='hmscg-tm-nm']",
        "[class*='team-name']",
        "[data-testid*='team-name']",
    )
    for selector in selectors:
        for element in card.select(selector):
            name = re.sub(r"\s+", " ", element.get_text(" ", strip=True)).strip()
            if name and name not in names:
                names.append(name)
            if len(names) == 2:
                return names
    return names


def is_test_match(title, metadata=None):
    """Return True for Test/first-class formats that this API must not publish."""
    parts = [title or ""]
    if isinstance(metadata, dict):
        for key in ("matchFormat", "format", "matchType", "matchDesc", "seriesName", "matchDescription"):
            value = metadata.get(key)
            if isinstance(value, (str, int)):
                parts.append(str(value))
    text = " ".join(parts)
    return bool(re.search(
        r"\b(?:only\s+)?(?:unofficial\s+)?test\b|\bfirst[- ]class\b|\bfour[- ]day\b",
        text,
        flags=re.I
    ))



def extract_match_date_from_page(soup, title=None, metadata=None):
    """Extract a calendar date only when Cricbuzz explicitly supplies its year/date."""
    date = extract_match_date(metadata)
    if date:
        return date

    # Prefer machine-readable date fields embedded in the page.
    for node in soup.select("time[datetime], meta[content]"):
        raw = node.get("datetime") or node.get("content")
        if not raw:
            continue
        key = (node.get("property") or node.get("name") or "").lower()
        if node.name == "time" or any(token in key for token in ("date", "start")):
            parsed = extract_match_date({"startDate": raw})
            if parsed:
                return parsed

    page_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    month = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    weekday = r"(?:(?:Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?),?\s+)?"
    patterns = (
        rf"Date\s*&\s*Time\s*:?\s*{weekday}({month}\s+\d{{1,2}}(?:,?\s+20\d{{2}})?)",
        rf"\bDate\s*:?\s+{weekday}({month}\s+\d{{1,2}}(?:,?\s+20\d{{2}})?)\b",
        rf"Match starts at\s+({month}\s+\d{{1,2}}(?:,?\s+20\d{{2}})?)\b",
        rf"Date\s*&?\s*Time\s*:?\s*(\d{{1,2}}\s+{month}\s+20\d{{2}})",
    )
    date_text = None
    for pattern in patterns:
        match = re.search(pattern, page_text, flags=re.I)
        if match:
            date_text = match.group(1).strip()
            break
    if not date_text:
        return None

    # Never invent a year: use only one explicitly present in source text/title.
    year_match = re.search(r"\b(20\d{2})\b", date_text) or re.search(r"\b(20\d{2})\b", title or "")
    if not year_match:
        return None
    normalized = re.sub(r",\s*", " ", date_text)
    if not re.search(r"20\d{2}", normalized):
        normalized = f"{normalized} {year_match.group(1)}"
    for fmt in ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(normalized, fmt).date().isoformat()
        except ValueError:
            continue
    return None

def is_softball_match(title, metadata=None):
    """Exclude softball-branded competitions from the cricket fixtures feed."""
    parts = [title or ""]
    if isinstance(metadata, dict):
        for key in ("seriesName", "matchDesc", "matchDescription", "tournamentName", "competitionName"):
            value = metadata.get(key)
            if isinstance(value, str):
                parts.append(value)
    return bool(re.search(r"\bsoftball\b", " ".join(parts), flags=re.I))


def extract_match_format(title, metadata=None):
    """Return a normalized limited-overs format when the source exposes it."""
    if isinstance(metadata, dict):
        for key in ("matchFormat", "format", "matchType"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                normalized = value.strip().upper()
                if "TEST" not in normalized and "FIRST" not in normalized:
                    return normalized
    match = re.search(r"\b(T20I|T20|ODI|OD)\b", title or "", flags=re.I)
    if match:
        value = match.group(1).upper()
        return "ODI" if value == "OD" else value
    if re.search(r"\b(big bash|ipl|premier league|vijay hazare|ranji|super smash|hundred)\b", title or "", re.I):
        return "League/Domestic"
    return None


def extract_live_matches(soup):
    """Extract only live non-Test match cards and enrich them from embedded metadata."""
    matches = []
    all_links = soup.find_all("a", href=True)
    logger.debug("Found %s total links on the page", len(all_links))

    for anchor in all_links:
        href = anchor.get("href", "")
        if "/live-cricket-scores/" not in href:
            continue
        match = re.search(r"/live-cricket-scores/(\d+)", href)
        if not match:
            continue
        match_id = int(match.group(1))

        # Anchor text can accidentally include the entire Next.js page payload
        # when Cricbuzz changes its card markup. Never treat that as a match title.
        raw_title = anchor.get("title") or ""
        title = re.sub(r"\\s+", " ", raw_title).strip()
        if (not title or len(title) > 240 or "self.__next_f" in title
                or "_next/static" in title or "commentaryPageData" in title):
            title = ""
        title = re.sub(r"^(WATCH NOW|T20I|ODI|Test|FC|T20|OD)\\s*", "", title, flags=re.I)
        title = re.sub(r"([a-z])([A-Z])", r"\\1 \\2", title)
        title = re.sub(r"\\s+", " ", title).strip()

        # Inspect only this match card; completion text always beats a LIVE badge.
        status = "Upcoming"
        card = anchor
        for _ in range(5):
            if card is None:
                break
            card_text = card.get_text(" ", strip=True)
            if card_text and len(card_text) <= 700:
                normalized = card_text.lower()
                if re.search(
                    r"\b(won|completed|complete|abandoned|no\s+result|drawn|match\s+over|stumps)\b",
                    normalized
                ):
                    status = "Completed"
                    break
                live_badge = card.find(class_=re.compile(r"cb-text-live|live", re.I))
                if live_badge or re.search(r"\b(live|innings\s+break|in\s+progress)\b", normalized):
                    status = "Live"
                    break
            card = card.parent

        metadata = _homepage_match_metadata(soup, match_id)
        # Some homepage anchors contain only team names. Inspect nearby card
        # text as well as structured metadata to identify unofficial Tests.
        format_context = [title]
        format_card = anchor
        for _ in range(5):
            if format_card is None:
                break
            context_text = format_card.get_text(" ", strip=True)
            if context_text and len(context_text) <= 700:
                format_context.append(context_text)
            format_card = format_card.parent
        # The homepage anchor may omit the format; inspect structured metadata
        # and nearby card text before exposing the fixture to clients.
        if is_test_match(" ".join(format_context), metadata):
            logger.debug("Skipping Test/first-class match %s: %s", match_id, title)
            continue
        if is_softball_match(" ".join(format_context), metadata):
            logger.debug("Skipping softball competition %s: %s", match_id, title)
            continue

        team1 = _metadata_team_name(metadata.get("team1")) if metadata else None
        team2 = _metadata_team_name(metadata.get("team2")) if metadata else None
        teams = [name for name in (team1, team2) if name]
        if len(teams) < 2:
            card = anchor
            for _ in range(5):
                if card is None:
                    break
                teams = _card_team_names(card)
                if len(teams) >= 2:
                    break
                card = card.parent

        # Abbreviations are a last resort only for ordinary senior teams.
        if len(teams) < 2 and not re.search(r"\b(women|u19|under.?19|a team|academy)\b", title, re.I):
            team_map = {
                "IND": "India", "NZ": "New Zealand", "AUS": "Australia",
                "ENG": "England", "SA": "South Africa", "PAK": "Pakistan",
                "SL": "Sri Lanka", "WI": "West Indies", "BAN": "Bangladesh",
                "ZIM": "Zimbabwe", "AFG": "Afghanistan", "IRE": "Ireland"
            }
            codes = re.findall(r"\b(" + "|".join(team_map) + r")\b", title.upper())
            teams = list(dict.fromkeys(team_map[code] for code in codes))[:2]

        # Recover a missing title only from source-backed team/competition metadata.
        if not title and metadata and len(teams) >= 2:
            title = f"{teams[0]} vs {teams[1]}"
            description = metadata.get("matchDesc") or metadata.get("matchDescription")
            series = metadata.get("seriesName") or metadata.get("tournamentName")
            if description:
                title += f", {description}"
            if series and str(series).casefold() not in title.casefold():
                title += f", {series}"
        if not title and len(teams) >= 2:
            title = f"{teams[0]} vs {teams[1]}"
        if not title or len(title) > 240:
            logger.warning("Skipping live match %s without safe title/team metadata", match_id)
            continue

        start_time = _metadata_start_time(metadata)
        if not start_time:
            card = anchor
            for _ in range(5):
                if card is None:
                    break
                time_elem = card.find(["time", "span", "div"], class_=re.compile(r"sch-date|match-time|start-time", re.I))
                if time_elem:
                    start_time = time_elem.get("datetime") or time_elem.get_text(" ", strip=True)
                    if start_time:
                        break
                card = card.parent

        matches.append({
            "id": match_id,
            "teams": [clean_team_name(name) for name in teams[:2]],
            "match_format": extract_match_format(title, metadata),
            "match_date": extract_match_date(metadata),
            "title": title,
            "status": status,
            "start_time": start_time
        })

    unique = {item["id"]: item for item in matches}
    result = list(unique.values())
    logger.info("Extracted %s unique matches", len(result))
    return result

def clean_team_name(name):
    """Normalize known source spelling variants without changing valid names."""
    name = re.sub(r'\s+', ' ', str(name or '')).strip()
    aliases = {
        "puduchery": "Puducherry",
        "utar pradesh": "Uttar Pradesh",
        "asam": "Assam",
    }
    # Explicit aliases are safer than global repeated-letter removal.
    return aliases.get(name.casefold(), name)

# ----------------------------------------------------------------------
# Start time extraction from match page (for enrichment)
# ----------------------------------------------------------------------
def extract_start_time_from_match_page(soup):
    """Extract start time from the match scorecard page."""
    # Look for Date & Time in the info section
    info_items = soup.find_all('div', class_='cb-col')
    for item in info_items:
        text = item.get_text()
        if 'Date & Time' in text or 'Start Time' in text:
            # Extract the time part
            time_match = re.search(r'(\d{1,2}:\d{2}\s*(?:AM|PM).*?LOCAL)', text, re.I)
            if time_match:
                return time_match.group(1)
    
    # Fallback: look for time pattern
    time_pattern = re.compile(r'\d{1,2}:\d{2}\s*(?:AM|PM).*?LOCAL', re.I)
    time_elem = soup.find(string=time_pattern)
    if time_elem:
        return time_elem.strip()
    
    return None

# ----------------------------------------------------------------------
# Scorecard data extraction (unchanged)
# ----------------------------------------------------------------------
def extract_match_data(soup):
    """Extract match details from scorecard, commentary, or match-facts pages."""
    title_elem = soup.find('h1', class_='cb-nav-hdr') or soup.find('h1')
    title = title_elem.get_text(" ", strip=True) if title_elem else None
    if not title:
        og_title = soup.find('meta', property='og:title') or soup.find(
            'meta', attrs={'name': 'twitter:title'}
        )
        title = og_title.get('content', '').strip() if og_title else None
    if not title and soup.title:
        title = soup.title.get_text(" ", strip=True).split("|")[0].strip()

    if title:
        title = re.sub(r'\s+', ' ', title).strip()
        title = re.sub(
            r'\s*[-|]\s*(Live Cricket Score|Scorecard|Commentary).*$', '',
            title, flags=re.I
        ).strip()

    teams = []
    if title:
        team_match = re.search(r'(.+?)\s+vs\s+(.+?)(?:,|$)', title, flags=re.I)
        if team_match:
            teams = [
                clean_team_name(team_match.group(1)),
                clean_team_name(team_match.group(2))
            ]

    status = extract_status(soup)
    current_score = extract_current_score(soup)
    run_rate = extract_run_rate(soup)
    batting = extract_batting(soup)
    bowling = extract_bowling(soup)
    start_time = extract_start_time_from_match_page(soup)
    match_date = extract_match_date_from_page(soup, title=title)
    scorecard_available = bool(current_score or batting or bowling)

    return {
        'title': title,
        'teams': teams,
        'status': status,
        'scorecard_available': scorecard_available,
        'scorecard_status': 'available' if scorecard_available else 'unavailable',
        'start_time': start_time,
        'match_date': match_date,
        'current_score': current_score,
        'run_rate': run_rate,
        'batting': batting,
        'bowling': bowling
    }


def extract_status(soup):
    """Extract match status, including the innings interval state."""
    page_text = re.sub(r'\s+', ' ', soup.get_text(" ", strip=True))
    innings_break = soup.find(
        string=re.compile(r'innings?\s+break|break\s+between\s+innings', re.I)
    )
    if innings_break:
        return re.sub(r'\s+', ' ', str(innings_break)).strip()
    if re.search(r'\binnings?\s+break\b|\bbreak\s+between\s+innings\b', page_text, re.I):
        return "Innings Break"

    complete_div = soup.find('div', class_='cb-text-complete')
    if complete_div:
        return complete_div.get_text(" ", strip=True)

    live_div = soup.find('div', class_='cb-text-live')
    if live_div:
        return live_div.get_text(" ", strip=True)

    preview_div = soup.find('div', class_='cb-text-preview')
    if preview_div:
        return preview_div.get_text(" ", strip=True)

    return "Unknown"


def extract_current_score(soup):
    """Extract the latest visible innings score across Cricbuzz scorecard layouts."""
    # Prefer the canonical scorecard header, but Cricbuzz sometimes moves the
    # score into alternate column/text nodes during the innings interval.
    candidates = []
    for selector in (
        'div.cb-scrd-hdr-rw',
        '[class*="scrd-hdr"]',
        '[class*="score-card"]',
        '[class*="scorecard"]',
    ):
        for element in soup.select(selector):
            text = re.sub(r'\s+', ' ', element.get_text(" ", strip=True))
            if text and text not in candidates:
                candidates.append(text)

    # Fall back only to text nodes that actually contain a cricket score.
    for node in soup.find_all(string=re.compile(r'\d+\s*-\s*\d+\s*\(\d', re.I)):
        text = re.sub(r'\s+', ' ', str(node)).strip()
        if text and text not in candidates:
            candidates.append(text)

    patterns = (
        re.compile(r'([A-Z][A-Z0-9]{1,9})\s+(\d+)\s*-\s*(\d+)\s*\((\d+(?:\.\d+)?)\)'),
        re.compile(r'([A-Za-z][A-Za-z .&\'-]{1,30}?)\s+(\d+)\s*-\s*(\d+)\s*\((\d+(?:\.\d+)?)\)'),
    )
    for score_text in candidates:
        for pattern in patterns:
            match = pattern.search(score_text)
            if match:
                return {
                    'team': re.sub(r'\s+', ' ', match.group(1)).strip(),
                    'runs': int(match.group(2)),
                    'wickets': int(match.group(3)),
                    'overs': float(match.group(4))
                }
    return None

def extract_run_rate(soup):
    """Extract run rate from scorecard."""
    rr_text = soup.find(string=re.compile(r'RR:\s*(\d+\.?\d*)'))
    if rr_text:
        match = re.search(r'RR:\s*(\d+\.?\d*)', rr_text)
        if match:
            return float(match.group(1))
    return None

def extract_batting(soup):
    """Extract batting stats from scorecard."""
    batting = []
    batting_rows = soup.find_all('div', class_='cb-scrd-itms')
    
    for row in batting_rows:
        if row.find(string=re.compile(r'Overs|Maidens|Runs|Wkts|Econ')):
            continue
            
        cells = row.find_all('div', class_=lambda c: c and 'cb-col' in c)
        if len(cells) < 6:
            continue
        
        name_link = cells[0].find('a')
        name = name_link.get_text(strip=True) if name_link else cells[0].get_text(strip=True)
        name = name.replace(' *', '').replace('†', '').strip()
        
        try:
            runs = int(cells[1].get_text(strip=True)) if cells[1].get_text(strip=True).isdigit() else 0
            balls = int(cells[2].get_text(strip=True)) if cells[2].get_text(strip=True).isdigit() else 0
            fours = int(cells[3].get_text(strip=True)) if cells[3].get_text(strip=True).isdigit() else 0
            sixes = int(cells[4].get_text(strip=True)) if cells[4].get_text(strip=True).isdigit() else 0
            sr_text = cells[5].get_text(strip=True)
            sr = float(sr_text) if sr_text.replace('.', '').isdigit() else 0.0
            
            if runs > 0 or balls > 0:
                batting.append({
                    'name': name,
                    'runs': runs,
                    'balls': balls,
                    'fours': fours,
                    'sixes': sixes,
                    'sr': sr
                })
        except (ValueError, IndexError):
            continue
    
    # Remove duplicates
    unique = []
    seen = set()
    for b in batting:
        if b['name'] not in seen:
            seen.add(b['name'])
            unique.append(b)
    
    return unique

def extract_bowling(soup):
    """Extract bowling stats from scorecard."""
    bowling = []
    all_rows = soup.find_all('div', class_='cb-scrd-itms')
    
    for row in all_rows:
        cells = row.find_all('div', class_=lambda c: c and 'cb-col' in c)
        if len(cells) < 6:
            continue
        
        name_link = cells[0].find('a', href=lambda h: h and '/profiles/' in h)
        if not name_link:
            continue
            
        name = name_link.get_text(strip=True)
        
        try:
            overs_text = cells[1].get_text(strip=True)
            if not overs_text.replace('.', '').isdigit():
                continue
                
            overs = float(overs_text)
            maidens = int(cells[2].get_text(strip=True)) if cells[2].get_text(strip=True).isdigit() else 0
            runs = int(cells[3].get_text(strip=True)) if cells[3].get_text(strip=True).isdigit() else 0
            wickets = int(cells[4].get_text(strip=True)) if cells[4].get_text(strip=True).isdigit() else 0
            econ_text = cells[5].get_text(strip=True)
            econ = float(econ_text) if econ_text.replace('.', '').isdigit() else 0.0
            
            if overs > 0 or wickets > 0:
                bowling.append({
                    'name': name,
                    'overs': overs,
                    'maidens': maidens,
                    'runs': runs,
                    'wickets': wickets,
                    'econ': econ
                })
        except (ValueError, IndexError):
            continue
    
    return bowling