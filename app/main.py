import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import wraps
from flask import Flask, jsonify, request, has_request_context
from flask_cors import CORS
from markupsafe import escape

from .config import Config
from .utils import setup_logging, success_response, error_response, json_error_response
from .scraper import (
    fetch_page,
    extract_live_matches,
    extract_start_time_from_match_page,
    extract_match_data,
    is_test_match,
    clean_team_name,
    extract_match_format,
    is_softball_match
)

def fetch_match_detail(match_id):
    """Try Cricbuzz URL variants until a scorecard is found, not merely a title."""
    paths = (
        f"/live-cricket-scorecard/{match_id}",
        f"/live-cricket-scores/{match_id}",
        f"/live-cricket-full-commentary/{match_id}",
        f"/cricket-match-facts/{match_id}",
    )
    last_error = "http_404"
    first_valid = None
    best_metadata = None

    for path in paths:
        soup, error = fetch_page(f"{Config.CRICBUZZ_URL}{path}")
        if soup is None:
            last_error = error or last_error
            # One failed URL variant must not prevent checking the others.
            continue

        data = extract_match_data(soup)
        if not data.get("title"):
            continue

        if first_valid is None:
            first_valid = (soup, data)

        # A match shell can have a title but no score. Keep looking so an
        # alternate commentary/facts page can supply the innings score.
        if data.get("scorecard_available"):
            return soup, data, None

        # Retain source-backed metadata, but never derive a score from RR.
        if best_metadata is None:
            best_metadata = dict(data)
        else:
            for key in ("run_rate", "start_time", "match_date"):
                if best_metadata.get(key) is None and data.get(key) is not None:
                    best_metadata[key] = data[key]
            if data.get("status") == "Innings Break":
                best_metadata["status"] = "Innings Break"
            if len(best_metadata.get("teams") or []) < 2 and len(data.get("teams") or []) >= 2:
                best_metadata["teams"] = data["teams"]

    if first_valid is not None:
        soup, data = first_valid
        if best_metadata:
            for key in ("run_rate", "start_time", "match_date", "status", "teams"):
                if data.get(key) in (None, [], "Unknown") and best_metadata.get(key) not in (None, []):
                    data[key] = best_metadata[key]
            # An innings-break label is more specific than a stale LIVE badge.
            if best_metadata.get("status") == "Innings Break":
                data["status"] = "Innings Break"
        data["scorecard_available"] = bool(
            data.get("current_score") or data.get("batting") or data.get("bowling")
        )
        data["scorecard_status"] = "available" if data["scorecard_available"] else "unavailable"
        return soup, data, None

    return None, None, last_error


# Setup logging
setup_logging()
logger = logging.getLogger(__name__)

# Stable per-process snapshot shared by all upcoming pagination requests.
# Without this, page 1 and page 2 can scrape different homepage states and report
# different totals while Cricbuzz is updating its fixture list.
_UPCOMING_SNAPSHOT_TTL = 60
_upcoming_snapshot = None
_upcoming_snapshot_at = 0.0
_upcoming_snapshot_lock = __import__("threading").Lock()


def _get_upcoming_snapshot():
    global _upcoming_snapshot, _upcoming_snapshot_at
    now = time.time()
    with _upcoming_snapshot_lock:
        if _upcoming_snapshot is not None and now - _upcoming_snapshot_at < _UPCOMING_SNAPSHOT_TTL:
            return _upcoming_snapshot, None
        soup, error = fetch_page(f"{Config.CRICBUZZ_URL}/")
        if soup is None:
            return None, error
        fixtures = extract_live_matches(soup)
        _upcoming_snapshot = [
            item for item in fixtures
            if str(item.get("status", "")).strip().lower() == "upcoming"
            and not is_test_match(item.get("title", ""))
            and not is_softball_match(item.get("title", ""))
        ]
        _upcoming_snapshot_at = now
        return _upcoming_snapshot, None


# Simple in-memory cache
def cache_ttl(seconds=Config.CACHE_TTL):
    def decorator(func):
        cache = {}
        @wraps(func)
        def wrapper(*args, **kwargs):
            # Include the URL/query string so paginated requests never share a cached response.
            request_key = (request.path, tuple(sorted(request.args.items()))) if has_request_context() else None
            key = (str(args), str(kwargs), request_key)
            if key in cache:
                result, timestamp = cache[key]
                if time.time() - timestamp < seconds:
                    return result
            result = func(*args, **kwargs)
            cache[key] = (result, time.time())
            return result
        return wrapper
    return decorator

def _match_date_iso(start_time):
    """Return an ISO date only when the source provides a parseable date."""
    if not start_time:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(start_time).replace('Z', '+00:00')).date().isoformat()
    except (TypeError, ValueError):
        return None


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    CORS(app, origins=Config.CORS_ORIGINS)

    @app.route('/')
    def home():
        return success_response({
            'api_name': 'Cricket API',
            'version': Config.API_VERSION,
            'endpoints': [
                '/health',
                '/live-matches',
                '/upcoming-matches?page=1&per_page=20',
                '/matches/{id}/live',
                '/matches/{id}/score',
                '/score?id={id} (legacy)',
                '/score/live?id={id} (legacy)'
            ]
        }, message='Cricket API - Scrapes live data from Cricbuzz')

    @app.route('/health')
    def health():
        return success_response({
            'status': 'ok',
            'uptime': int(time.time() - Config.START_TIME),
            'version': Config.API_VERSION,
            'timestamp': int(time.time())
        })

    @app.route('/live-matches', methods=['GET'])
    @cache_ttl(30)
    def live_matches():
        """Return all currently live matches with start times."""
        url = f"{Config.CRICBUZZ_URL}/"
        soup, error = fetch_page(url)
        if soup is None:
            if error == "timeout":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz is not responding')
            elif error == "connection_error":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cannot connect to Cricbuzz')
            else:
                return error_response(500, 'SCRAPER_FAILED', 'Failed to fetch live matches')
        
        # The homepage already contains the live-match listing. Do not make
        # one extra scorecard request per match: that N+1 pattern caused
        # Gunicorn workers and Render health checks to time out.
        matches = extract_live_matches(soup)

        # Homepage cards sometimes omit team names and scheduled time. Enrich
        # only incomplete live entries from their scorecard pages, concurrently
        # and with a small cap so the old N+1 timeout problem cannot return.
        incomplete = [
            m for m in matches
            if str(m.get('status', '')).strip().lower() == 'live'
            and (len(m.get('teams') or []) < 2 or not m.get('start_time'))
        ][:6]

        def enrich_incomplete_match(match):
            match_id = int(match['id'])
            detail_soup, detail, detail_error = fetch_match_detail(match_id)
            if detail_soup is None:
                logger.warning(
                    "Metadata enrichment failed for match %s across Cricbuzz URL variants: %s",
                    match_id, detail_error
                )
                return match_id, None
            return match_id, detail

        if incomplete:
            with ThreadPoolExecutor(max_workers=3) as executor:
                futures = [executor.submit(enrich_incomplete_match, m) for m in incomplete]
                details_by_id = {}
                for future in as_completed(futures):
                    try:
                        match_id, detail = future.result()
                        if detail:
                            details_by_id[match_id] = detail
                    except Exception:
                        logger.exception("Unexpected live match metadata enrichment error")

            for match in matches:
                detail = details_by_id.get(int(match['id']))
                if not detail:
                    continue
                if len(match.get('teams') or []) < 2 and len(detail.get('teams') or []) >= 2:
                    match['teams'] = detail['teams'][:2]
                if not match.get('start_time') and detail.get('start_time'):
                    match['start_time'] = detail['start_time']
                if detail.get('title'):
                    match['title'] = detail['title']

        clean_matches = []
        for m in matches:
            # Apply format filtering again after detail enrichment: Cricbuzz
            # homepage cards can omit the format, while the scorecard title
            # contains the definitive "Only unofficial Test" description.
            if is_test_match(m.get('title', '')):
                logger.info("Excluding Test/first-class match %s after enrichment: %s", m.get('id'), m.get('title'))
                continue
            # Only return matches explicitly identified as currently in play.
            if str(m.get('status', '')).strip().lower() != 'live':
                continue
            try:
                clean_matches.append({
                    'id': int(m['id']),
                    'teams': m.get('teams', [])[:2],
                    'title': m['title'],
                    'status': 'Live',
                    'start_time': m.get('start_time')
                })
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping malformed live match entry: %s", exc)
                continue

        logger.info("Returning %s currently live matches", len(clean_matches))
        return success_response({'matches': clean_matches})

    @app.route('/upcoming-matches', methods=['GET'])
    @cache_ttl(60)
    def upcoming_matches():
        """Return paginated scheduled non-Test matches for the worldwide fixtures view."""
        scheduled, error = _get_upcoming_snapshot()
        if scheduled is None:
            if error == "timeout":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz is not responding')
            elif error == "connection_error":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cannot connect to Cricbuzz')
            return error_response(500, 'SCRAPER_FAILED', 'Failed to fetch upcoming matches')

        try:
            page = max(1, int(request.args.get('page', '1')))
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = min(50, max(1, int(request.args.get('per_page', '20'))))
        except (TypeError, ValueError):
            per_page = 20

        total = len(scheduled)
        total_pages = (total + per_page - 1) // per_page
        start_index = (page - 1) * per_page
        page_matches = scheduled[start_index:start_index + per_page]

        # Enrich every incomplete fixture on this page. The worker pool bounds concurrent
        # Cricbuzz requests; slicing this list silently returned empty metadata for fixtures
        # after the first six on larger pages.
        def enrich(match):
            match_id = int(match['id'])
            detail_soup, detail, detail_error = fetch_match_detail(match_id)
            if detail_soup is None:
                logger.warning("Upcoming metadata enrichment failed for match %s: %s", match_id, detail_error)
                return match_id, None
            # The scorecard page may omit the calendar date. Cricbuzz's match
            # facts page exposes a dedicated Date field, so use it as a
            # date-only fallback rather than deriving a date from clock text.
            if not detail.get('match_date'):
                facts_soup, facts_error = fetch_page(
                    f"{Config.CRICBUZZ_URL}/cricket-match-facts/{match_id}"
                )
                if facts_soup is not None:
                    facts = extract_match_data(facts_soup)
                    if facts.get('match_date'):
                        detail['match_date'] = facts['match_date']
                else:
                    logger.debug("Match facts date lookup failed for %s: %s", match_id, facts_error)
            return match_id, detail

        incomplete = [
            match for match in page_matches
            if len(match.get('teams') or []) < 2 or not match.get('start_time') or not match.get('match_date')
        ]
        details_by_id = {}
        if incomplete:
            with ThreadPoolExecutor(max_workers=3) as executor:
                futures = [executor.submit(enrich, match) for match in incomplete]
                for future in as_completed(futures):
                    try:
                        match_id, detail = future.result()
                        if detail:
                            details_by_id[match_id] = detail
                    except Exception:
                        logger.exception("Unexpected upcoming match metadata enrichment error")

        result = []
        for match in page_matches:
            detail = details_by_id.get(int(match['id']))
            title = (detail or {}).get('title') or match.get('title') or ''
            if is_test_match(title):
                continue
            teams = match.get('teams') or []
            if len(teams) < 2 and detail and len(detail.get('teams') or []) >= 2:
                teams = detail['teams'][:2]
            teams = [clean_team_name(name) for name in teams[:2]]
            start_time = match.get('start_time') or ((detail or {}).get('start_time'))
            try:
                result.append({
                    'id': int(match['id']),
                    'teams': teams,
                    'title': title,
                    'status': 'Upcoming',
                    'match_format': match.get('match_format') or extract_match_format(title),
                    'start_time': start_time,
                    'match_date': match.get('match_date') or ((detail or {}).get('match_date')) or _match_date_iso(start_time)
                })
            except (KeyError, TypeError, ValueError):
                logger.warning("Skipping malformed upcoming match entry: %s", match)
        logger.info("Returning %s upcoming non-Test matches (page %s/%s)", len(result), page, total_pages)
        return success_response({
            'matches': result,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'total_pages': total_pages,
                'has_next': page < total_pages,
                'has_previous': page > 1
            }
        })

    @app.route('/matches/<int:match_id>/live', methods=['GET'])
    @cache_ttl(5)
    def match_live(match_id):
        """Return live score for a specific match."""
        soup, data, error = fetch_match_detail(match_id)
        if soup is None:
            if error == "timeout":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cricbuzz is not responding')
            elif error == "connection_error":
                return error_response(503, 'SERVICE_UNAVAILABLE', 'Cannot connect to Cricbuzz')
            elif error == "http_404":
                return error_response(404, 'MATCH_NOT_FOUND', f'No match found with id {match_id}')
            else:
                return error_response(500, 'SCRAPER_FAILED', 'Failed to fetch match data')

        if not data.get('title'):
            return error_response(404, 'MATCH_NOT_FOUND', f'No match found with id {match_id}')

        response_data = {
            'match_id': match_id,
            'title': data['title'],
            'teams': data.get('teams', []),
            'status': data.get('status') or 'Unknown',
            'scorecard_available': bool(data.get('scorecard_available')),
            'scorecard_status': data.get('scorecard_status') or 'unavailable',
            'scorecard_message': (
                None if data.get('scorecard_available')
                else 'Live scorecard data is not available from Cricbuzz yet.'
            ),
            'start_time': data.get('start_time'),
            'current_score': data.get('current_score'),
            'run_rate': data.get('run_rate'),
            'batting': data.get('batting', []),
            'bowling': data.get('bowling', [])
        }
        return success_response(response_data)

    @app.route('/matches/<int:match_id>/score', methods=['GET'])
    @cache_ttl(5)
    def match_score(match_id):
        """Return detailed scorecard for a specific match."""
        return match_live(match_id)

    # Legacy endpoints
    @app.route('/score', methods=['GET'])
    def score_legacy():
        match_id = escape(request.args.get('id', ''))
        if not match_id:
            return json_error_response()

        try:
            match_id_int = int(match_id)
        except ValueError:
            return json_error_response()

        soup, data, error = fetch_match_detail(match_id_int)
        
        def fallback_response():
            return jsonify({
                'title': 'Data Not Found',
                'update': 'Data Not Found',
                'livescore': 'Data Not Found',
                'runrate': 'Data Not Found',
                'batterone': 'Data Not Found',
                'batsmanonerun': 'Data Not Found',
                'batsmanoneball': 'Data Not Found',
                'batsmanonesr': 'Data Not Found',
                'battertwo': 'Data Not Found',
                'batsmantworun': 'Data Not Found',
                'batsmantwoball': 'Data Not Found',
                'batsmantwosr': 'Data Not Found',
                'bowlerone': 'Data Not Found',
                'bowleroneover': 'Data Not Found',
                'bowleronerun': 'Data Not Found',
                'bowleronewickers': 'Data Not Found',
                'bowleroneeconomy': 'Data Not Found',
                'bowlertwo': 'Data Not Found',
                'bowlertwoover': 'Data Not Found',
                'bowlertworun': 'Data Not Found',
                'bowlertwowickers': 'Data Not Found',
                'bowlertwoeconomy': 'Data Not Found'
            })

        if soup is None:
            return fallback_response()

        if not data.get('title'):
            return fallback_response()

        batting = data.get('batting', [])
        bowling = data.get('bowling', [])
        
        batter_one = batting[0] if len(batting) > 0 else {}
        batter_two = batting[1] if len(batting) > 1 else {}
        bowler_one = bowling[0] if len(bowling) > 0 else {}
        bowler_two = bowling[1] if len(bowling) > 1 else {}
        
        current = data.get('current_score', {})
        livescore = f"{current.get('team', '')} {current.get('runs', 0)}-{current.get('wickets', 0)} ({current.get('overs', 0)})" if current else 'Data Not Found'
        run_rate_val = data.get('run_rate')
        runrate_str = f"CRR: {run_rate_val}" if run_rate_val is not None else 'Data Not Found'

        return jsonify({
            'title': data.get('title', 'Data Not Found'),
            'update': data.get('status', 'Data Not Found'),
            'livescore': livescore,
            'runrate': runrate_str,
            'batterone': batter_one.get('name', 'Data Not Found'),
            'batsmanonerun': str(batter_one.get('runs', 'Data Not Found')),
            'batsmanoneball': f"({batter_one.get('balls', 'Data Not Found')})" if batter_one.get('balls') is not None else 'Data Not Found',
            'batsmanonesr': str(batter_one.get('sr', 'Data Not Found')),
            'battertwo': batter_two.get('name', 'Data Not Found'),
            'batsmantworun': str(batter_two.get('runs', 'Data Not Found')),
            'batsmantwoball': f"({batter_two.get('balls', 'Data Not Found')})" if batter_two.get('balls') is not None else 'Data Not Found',
            'batsmantwosr': str(batter_two.get('sr', 'Data Not Found')),
            'bowlerone': bowler_one.get('name', 'Data Not Found'),
            'bowleroneover': str(bowler_one.get('overs', 'Data Not Found')),
            'bowleronerun': str(bowler_one.get('runs', 'Data Not Found')),
            'bowleronewickers': str(bowler_one.get('wickets', 'Data Not Found')),
            'bowleroneeconomy': str(bowler_one.get('econ', 'Data Not Found')),
            'bowlertwo': bowler_two.get('name', 'Data Not Found'),
            'bowlertwoover': str(bowler_two.get('overs', 'Data Not Found')),
            'bowlertworun': str(bowler_two.get('runs', 'Data Not Found')),
            'bowlertwowickers': str(bowler_two.get('wickets', 'Data Not Found')),
            'bowlertwoeconomy': str(bowler_two.get('econ', 'Data Not Found'))
        })

    @app.route('/score/live', methods=['GET'])
    def live_legacy():
        match_id = escape(request.args.get('id', ''))
        if not match_id:
            return json_error_response()
            
        try:
            match_id_int = int(match_id)
        except ValueError:
            return json_error_response()

        resp = score_legacy()
        data = resp.get_json()
        
        if data.get('title') != 'Data Not Found':
            return jsonify({
                'success': 'true',
                'livescore': {
                    'title': data['title'],
                    'update': data['update'],
                    'current': data['livescore'],
                    'runrate': data['runrate'],
                    'batsman': data['batterone'],
                    'batsmanrun': data['batsmanonerun'],
                    'ballsfaced': data['batsmanoneball'],
                    'sr': data['batsmanonesr'],
                    'batsmantwo': data['battertwo'],
                    'batsmantworun': data['batsmantworun'],
                    'batsmantwoballfaced': data['batsmantwoball'],
                    'batsmantwosr': data['batsmantwosr'],
                    'bowler': data['bowlerone'],
                    'bowlerover': data['bowleroneover'],
                    'bowlerruns': data['bowleronerun'],
                    'bowlerwickets': data['bowleronewickers'],
                    'bowlereconomy': data['bowleroneeconomy'],
                    'bowlertwo': data['bowlertwo'],
                    'bowlertwoover': data['bowlertwoover'],
                    'bowlertworuns': data['bowlertworun'],
                    'bowlertwowickets': data['bowlertwowickers'],
                    'bowlertwoeconomy': data['bowlertwoeconomy']
                }
            })
        else:
            return jsonify({'success': 'false', 'livescore': {}})

    @app.errorhandler(404)
    def not_found(e):
        return error_response(404, 'NOT_FOUND', 'Endpoint not found')

    @app.errorhandler(500)
    def internal_error(e):
        logger.error(f"Internal server error: {e}")
        return error_response(500, 'INTERNAL_ERROR', 'An unexpected error occurred')

    return app

if __name__ == '__main__':
    app = create_app()
    app.run(host=Config.HOST, port=Config.PORT, debug=True)