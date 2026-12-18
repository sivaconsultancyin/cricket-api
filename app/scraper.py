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


def extract_live_matches(soup):
    """Extract only live match cards and enrich them from embedded metadata."""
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

        title = anchor.get("title") or anchor.get_text(" ", strip=True)
        if not title:
            continue
        title = re.sub(r"^(WATCH NOW|T20I|ODI|Test|FC|T20|OD)\s*", "", title, flags=re.I)
        title = re.sub(r"([a-z])([A-Z])", r"\1 \2", title)
        title = re.sub(
            r"\b((?:[A-Za-z]+\s+){1,4}[A-Za-z]+)\s+\1\b",
            r"\1",
            title,
            flags=re.I
        )
        title = re.sub(r"([A-Za-z])\1{2,}", r"\1", title)
        title = re.sub(r"\s+", " ", title).strip()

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
            "teams": teams[:2],
            "title": title,
            "status": status,
            "start_time": start_time
        })

    unique = {item["id"]: item for item in matches}
    result = list(unique.values())
    logger.info("Extracted %s unique matches", len(result))
    return result

def clean_team_name(name):
    """Clean team name by removing duplicates and extra text."""
    name = re.sub(r'\s+', ' ', name).strip()
    # Remove duplicate words (e.g., "IndiaIndia" -> "India")
    name = re.sub(r'([A-Za-z]+)\1', r'\1', name)
    # Remove common suffixes
    name = re.sub(r'\s+Women$', '', name)
    return name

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
        title = re.sub(r'\\s+', ' ', title).strip()
        title = re.sub(
            r'\\s*[-|]\\s*(Live Cricket Score|Scorecard|Commentary).*$', '',
            title, flags=re.I
        ).strip()

    teams = []
    if title:
        team_match = re.search(r'(.+?)\\s+vs\\s+(.+?)(?:,|$)', title, flags=re.I)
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

    return {
        'title': title,
        'teams': teams,
        'status': status,
        'start_time': start_time,
        'current_score': current_score,
        'run_rate': run_rate,
        'batting': batting,
        'bowling': bowling
    }


def extract_status(soup):
    """Extract match status from scorecard."""
    complete_div = soup.find('div', class_='cb-text-complete')
    if complete_div:
        return complete_div.get_text(strip=True)
    
    live_div = soup.find('div', class_='cb-text-live')
    if live_div:
        return live_div.get_text(strip=True)
    
    preview_div = soup.find('div', class_='cb-text-preview')
    if preview_div:
        return preview_div.get_text(strip=True)
    
    return "Match Stats will Update Soon..."

def extract_current_score(soup):
    """Extract current score from innings header."""
    header = soup.find('div', class_='cb-scrd-hdr-rw')
    if not header:
        return None
    
    score_text = header.get_text(strip=True)
    match = re.search(r'([A-Z]+)\s+(\d+)-(\d+)\s*\((\d+\.?\d*)\)', score_text)
    if match:
        return {
            'team': match.group(1),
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
    
    return bowling, '', title, flags=re.I).strip()

    teams = []
    if title:
        team_match = re.search(r'(.+?)\\s+vs\\s+(.+?)(?:,|$)', title, flags=re.I)
        if team_match:
            teams = [clean_team_name(team_match.group(1)), clean_team_name(team_match.group(2))]
    
    status = extract_status(soup)
    current_score = extract_current_score(soup)
    run_rate = extract_run_rate(soup)
    batting = extract_batting(soup)
    bowling = extract_bowling(soup)
    start_time = extract_start_time_from_match_page(soup)
    
    return {
        'title': title,
        'teams': teams,
        'status': status,
        'start_time': start_time,
        'current_score': current_score,
        'run_rate': run_rate,
        'batting': batting,
        'bowling': bowling
    }

def extract_status(soup):
    """Extract match status from scorecard."""
    complete_div = soup.find('div', class_='cb-text-complete')
    if complete_div:
        return complete_div.get_text(strip=True)
    
    live_div = soup.find('div', class_='cb-text-live')
    if live_div:
        return live_div.get_text(strip=True)
    
    preview_div = soup.find('div', class_='cb-text-preview')
    if preview_div:
        return preview_div.get_text(strip=True)
    
    return "Match Stats will Update Soon..."

def extract_current_score(soup):
    """Extract current score from innings header."""
    header = soup.find('div', class_='cb-scrd-hdr-rw')
    if not header:
        return None
    
    score_text = header.get_text(strip=True)
    match = re.search(r'([A-Z]+)\s+(\d+)-(\d+)\s*\((\d+\.?\d*)\)', score_text)
    if match:
        return {
            'team': match.group(1),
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