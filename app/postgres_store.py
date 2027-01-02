"""Durable local PostgreSQL storage and transactional webhook outbox.

Termux uses pg8000 (pure Python) so no native libpq wheel is required.
"""
import base64
import hashlib
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)


def database_configured():
    return bool(os.environ.get("DATABASE_URL", "").strip())


def _connect():
    import pg8000.dbapi
    raw = os.environ.get("DATABASE_URL", "").strip()
    if not raw:
        raise RuntimeError("DATABASE_URL_REQUIRED")
    parsed = urlparse(raw)
    if parsed.scheme not in ("postgres", "postgresql"):
        raise RuntimeError("DATABASE_URL_INVALID")
    query = parse_qs(parsed.query)
    ssl_mode = (query.get("sslmode") or [""])[0].lower()
    connection = pg8000.dbapi.connect(
        user=parsed.username or "",
        password=parsed.password or "",
        host=parsed.hostname or "127.0.0.1",
        port=parsed.port or 5432,
        database=(parsed.path or "/postgres").lstrip("/"),
        ssl_context=True if ssl_mode in ("require", "verify-ca", "verify-full") else None,
        timeout=10,
    )
    connection.autocommit = False
    return connection


def initialize_database():
    if not database_configured():
        if os.environ.get("CRICKET_STORAGE_REQUIRED", "").lower() in ("1", "true", "yes"):
            raise RuntimeError("DATABASE_URL_REQUIRED")
        logger.warning("DATABASE_URL is unset; PostgreSQL persistence is disabled")
        return False
    connection = _connect()
    try:
        cursor = connection.cursor()
        schema_sql = """
        CREATE TABLE IF NOT EXISTS cricket_matches (
          match_id TEXT PRIMARY KEY,
          tournament TEXT,
          status TEXT,
          match_date DATE,
          format TEXT,
          team_a TEXT,
          team_b TEXT,
          venue TEXT,
          fixture JSONB NOT NULL DEFAULT '{}'::jsonb,
          current_score JSONB,
          last_score_hash TEXT,
          last_scorecard_hash TEXT,
          last_fixture_hash TEXT,
          score_sequence BIGINT NOT NULL DEFAULT 0,
          event_sequence BIGINT NOT NULL DEFAULT 0,
          score_collection_started BOOLEAN NOT NULL DEFAULT FALSE,
          started_at TIMESTAMPTZ,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS score_collection_started BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS last_scorecard_hash TEXT;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS last_fixture_hash TEXT;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS last_webhook_fixture_hash TEXT;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS event_sequence BIGINT NOT NULL DEFAULT 0;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS last_webhook_score_hash TEXT;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS last_direct_score_hash TEXT;
        ALTER TABLE cricket_matches ADD COLUMN IF NOT EXISTS last_webhook_scorecard_hash TEXT;
        CREATE TABLE IF NOT EXISTS cricket_teams (
          team_name TEXT PRIMARY KEY,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS cricket_tournaments (
          tournament_name TEXT PRIMARY KEY,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS cricket_match_squads (
          match_id TEXT NOT NULL REFERENCES cricket_matches(match_id) ON DELETE CASCADE,
          team_name TEXT NOT NULL,
          player_name TEXT NOT NULL,
          player_data JSONB NOT NULL DEFAULT '{}'::jsonb,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          PRIMARY KEY(match_id, team_name, player_name)
        );
        CREATE TABLE IF NOT EXISTS cricket_score_history (
          id BIGSERIAL PRIMARY KEY,
          match_id TEXT NOT NULL REFERENCES cricket_matches(match_id) ON DELETE CASCADE,
          sequence BIGINT NOT NULL,
          score_hash TEXT NOT NULL,
          score JSONB NOT NULL,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          UNIQUE(match_id, sequence)
        );
        CREATE TABLE IF NOT EXISTS cricket_match_results (
          match_id TEXT PRIMARY KEY REFERENCES cricket_matches(match_id) ON DELETE CASCADE,
          result TEXT,
          final_score JSONB NOT NULL,
          confirmed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS cricket_webhook_outbox (
          event_id UUID PRIMARY KEY,
          match_id TEXT NOT NULL REFERENCES cricket_matches(match_id) ON DELETE CASCADE,
          sequence BIGINT NOT NULL,
          event_type TEXT NOT NULL CHECK (event_type IN ('fixture','live_score','scorecard','match_result')),
          digest TEXT NOT NULL,
          requires_live_digest TEXT,
          envelope TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','IN_FLIGHT','DELIVERED')),
          attempts INTEGER NOT NULL DEFAULT 0,
          next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          lease_until TIMESTAMPTZ,
          last_error TEXT,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          delivered_at TIMESTAMPTZ,
          UNIQUE(match_id, event_type, sequence)
        );
        ALTER TABLE cricket_webhook_outbox DROP CONSTRAINT IF EXISTS cricket_webhook_outbox_event_type_check;
        ALTER TABLE cricket_webhook_outbox ADD CONSTRAINT cricket_webhook_outbox_event_type_check
          CHECK (event_type IN ('fixture','live_score','scorecard','match_result','match_started'));
        CREATE INDEX IF NOT EXISTS cricket_outbox_due_idx
          ON cricket_webhook_outbox(status, next_attempt_at, lease_until);
        CREATE TABLE IF NOT EXISTS cricket_webhook_attempts (
          id BIGSERIAL PRIMARY KEY,
          event_id UUID NOT NULL REFERENCES cricket_webhook_outbox(event_id) ON DELETE CASCADE,
          attempt_number INTEGER NOT NULL,
          http_status INTEGER,
          error TEXT,
          attempted_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE TABLE IF NOT EXISTS cricket_sync_checkpoints (
          checkpoint_key TEXT PRIMARY KEY,
          checkpoint_value JSONB NOT NULL,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
        for statement in schema_sql.split(";"):
            if statement.strip():
                cursor.execute(statement)
        connection.commit()
        logger.info("Local PostgreSQL schema ready")
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _json(value):
    return json.dumps(value if value is not None else {}, ensure_ascii=False, separators=(",", ":"))



def get_started_match_ids():
    """Restore unfinished, explicitly started score collectors after process restart."""
    if not database_configured():
        return []
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("""
          SELECT m.match_id
          FROM cricket_matches AS m
          WHERE m.score_collection_started=TRUE
            AND NOT EXISTS (
              SELECT 1 FROM cricket_match_results AS r WHERE r.match_id=m.match_id
            )
            AND LOWER(COALESCE(m.status,'')) !~
              '(completed|complete|finished|result|won|drawn|abandoned|cancelled|no[[:space:]]+result|match[[:space:]]+over)'
            AND LOWER(COALESCE(m.current_score->>'status','')) !~
              '(completed|complete|finished|result|won|drawn|abandoned|cancelled|no[[:space:]]+result|match[[:space:]]+over)'
          ORDER BY started_at ASC NULLS LAST, match_id
        """)
        return [int(row[0]) for row in cursor.fetchall()]
    finally:
        connection.close()


def get_match_score(match_id):
    """Read the last persisted fixture and score snapshot without provider I/O."""
    if not database_configured():
        return None
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute(
            """
            SELECT match_id, status, format, team_a, team_b, fixture, current_score,
                   score_collection_started, started_at
            FROM cricket_matches
            WHERE match_id = %s
            """,
            (str(match_id),),
        )
        row = cursor.fetchone()
        if not row:
            return None

        fixture = row[5] or {}
        score = row[6] or {}
        if isinstance(fixture, str):
            fixture = json.loads(fixture)
        if isinstance(score, str):
            score = json.loads(score)
        if not isinstance(fixture, dict):
            fixture = {}
        if not isinstance(score, dict) or not score:
            return None

        data = dict(fixture)
        data.update(score)
        data["match_id"] = str(row[0])
        data["status"] = score.get("status") or row[1] or fixture.get("status") or "Unknown"
        data["match_format"] = score.get("match_format") or row[2] or fixture.get("match_format")
        teams = score.get("teams") or fixture.get("teams")
        if not teams:
            teams = [name for name in (row[3], row[4]) if name]
        data["teams"] = teams
        data["title"] = score.get("title") or fixture.get("title") or "Match"
        data["score_collection_started"] = bool(row[7])
        data["started_at"] = row[8].isoformat() if row[8] else None
        return data
    finally:
        connection.close()


def _fixture_event_digest(fixture, match_id, tournament, match_date, match_format, team_a, team_b):
    """Hash stable fixture identity, not provider commentary that changes each ball."""
    status_text = re.sub(r"\s+", " ", str((fixture or {}).get("status") or "")).strip().casefold()
    if re.search(r"\b(completed|finished|result|won|drawn|abandoned|cancelled|no\s+result)\b", status_text):
        status_bucket = "COMPLETED"
    elif re.search(r"\b(live|in progress|innings? break|stumps|lunch|tea|drinks|bad light|rain delay|need \d+ runs?|require\w*|trail\w*|lead\w*)\b", status_text):
        status_bucket = "LIVE"
    elif re.search(r"\b(upcoming|scheduled|preview)\b", status_text):
        status_bucket = "UPCOMING"
    else:
        status_bucket = "UNKNOWN"
    stable = {
        "match_id": str(match_id),
        "tournament": tournament,
        "match_date": str(match_date or ""),
        "format": str(match_format or ""),
        "team_a": str(team_a or ""),
        "team_b": str(team_b or ""),
        "venue": (fixture or {}).get("venue"),
        "start_time": (fixture or {}).get("start_time") or (fixture or {}).get("startTime"),
        "title": (fixture or {}).get("title"),
        "status": status_bucket,
    }
    encoded = json.dumps(stable, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def save_fixtures(fixtures, enqueue_webhook=False):
    """Upsert fixtures locally; webhook enqueue is opt-in and disabled in local-only mode."""
    enqueue_webhook = bool(enqueue_webhook)
    if not database_configured():
        return 0
    rows = [row for row in (fixtures or []) if isinstance(row, dict)]
    if not rows:
        return 0
    connection = _connect()
    saved = 0
    try:
        cursor = connection.cursor()
        for source_fixture in rows:
            fixture = dict(source_fixture)
            status_text = str(fixture.get("status") or "").strip().casefold()
            if not fixture.get("match_date") and status_text in ("live", "in progress", "in_progress", "innings break", "innings_break"):
                india_tz = timezone(timedelta(hours=5, minutes=30))
                fixture["match_date"] = datetime.now(india_tz).date().isoformat()
            match_id = str(fixture.get("id") or fixture.get("match_id") or "").strip()
            teams = fixture.get("teams") or []
            if not match_id:
                continue
            team_a = fixture.get("team_a") or fixture.get("teamA") or (teams[0] if len(teams) > 0 else None)
            team_b = fixture.get("team_b") or fixture.get("teamB") or (teams[1] if len(teams) > 1 else None)
            tournament = fixture.get("tournament") or fixture.get("series") or fixture.get("series_name")
            match_format = fixture.get("match_format") or fixture.get("format")
            fixture_hash = _fixture_event_digest(
                fixture, match_id, tournament, fixture.get("match_date"),
                match_format, team_a, team_b,
            )
            cursor.execute(
                "SELECT last_fixture_hash,event_sequence,last_webhook_fixture_hash FROM cricket_matches WHERE match_id=%s FOR UPDATE",
                (match_id,),
            )
            previous = cursor.fetchone()
            cursor.execute("""
              INSERT INTO cricket_matches(match_id,tournament,status,match_date,format,team_a,team_b,venue,fixture,last_fixture_hash)
              VALUES(%s,%s,%s,NULLIF(%s,'')::date,%s,%s,%s,%s,%s::jsonb,%s)
              ON CONFLICT(match_id) DO UPDATE SET
                tournament=COALESCE(EXCLUDED.tournament,cricket_matches.tournament),
                status=CASE WHEN UPPER(COALESCE(cricket_matches.status,'')) IN ('COMPLETED','FINISHED','RESULT','CANCELLED','ABANDONED','NO_RESULT')
                            THEN cricket_matches.status ELSE COALESCE(EXCLUDED.status,cricket_matches.status) END,
                match_date=COALESCE(EXCLUDED.match_date,cricket_matches.match_date),
                format=COALESCE(EXCLUDED.format,cricket_matches.format),
                team_a=COALESCE(EXCLUDED.team_a,cricket_matches.team_a),
                team_b=COALESCE(EXCLUDED.team_b,cricket_matches.team_b),
                venue=COALESCE(EXCLUDED.venue,cricket_matches.venue),
                fixture=cricket_matches.fixture || EXCLUDED.fixture,
                updated_at=NOW()
            """, (match_id,tournament,fixture.get("status"),str(fixture.get("match_date") or ""),
                  match_format,team_a,team_b,
                  fixture.get("venue"),_json(fixture),fixture_hash))
            event_sequence = int(previous[1] or 0) if previous else 0
            publishable_fixture = bool(
                fixture.get("match_date") and team_a and team_b
                and (fixture.get("match_format") or fixture.get("format"))
            )
            webhook_fixture_hash = previous[2] if previous else None
            if enqueue_webhook and publishable_fixture and webhook_fixture_hash != fixture_hash:
                event_sequence += 1
                event_id = str(uuid.uuid4())
                payload = {"match_id":match_id,"event_type":"fixture","event_id":event_id,
                           "sequence":event_sequence,"fixture":fixture,"score":{}}
                encoded = base64.b64encode(_json(payload).encode("utf-8")).decode("ascii")
                envelope = _json({"payload":encoded})
                cursor.execute("""
                  INSERT INTO cricket_webhook_outbox(event_id,match_id,sequence,event_type,digest,envelope)
                  VALUES(%s,%s,%s,'fixture',%s,%s)
                """,(event_id,match_id,event_sequence,fixture_hash,envelope))
                cursor.execute("""
                  UPDATE cricket_matches
                  SET last_fixture_hash=%s,last_webhook_fixture_hash=%s,event_sequence=%s
                  WHERE match_id=%s
                """,(fixture_hash,fixture_hash,event_sequence,match_id))
            elif not previous or previous[0] != fixture_hash:
                # Keep the latest local fixture hash even while the sender is
                # disabled. The separate webhook hash ensures it is sent once
                # after the receiver is configured, without queueing backlog now.
                cursor.execute("UPDATE cricket_matches SET last_fixture_hash=%s WHERE match_id=%s",
                               (fixture_hash,match_id))
            for team in (team_a,team_b):
                if team:
                    cursor.execute("INSERT INTO cricket_teams(team_name) VALUES(%s) ON CONFLICT(team_name) DO UPDATE SET updated_at=NOW()",(str(team),))
            if tournament:
                cursor.execute("INSERT INTO cricket_tournaments(tournament_name) VALUES(%s) ON CONFLICT(tournament_name) DO UPDATE SET updated_at=NOW()",(str(tournament),))
            squad=fixture.get("squad") or fixture.get("squads") or []
            if isinstance(squad,list):
                for entry in squad:
                    if not isinstance(entry,dict):
                        continue
                    team=str(entry.get("team") or entry.get("team_name") or team_a or "")
                    player=str(entry.get("name") or entry.get("player_name") or "").strip()
                    if player and team:
                        cursor.execute("""
                          INSERT INTO cricket_match_squads(match_id,team_name,player_name,player_data)
                          VALUES(%s,%s,%s,%s::jsonb)
                          ON CONFLICT(match_id,team_name,player_name) DO UPDATE SET
                            player_data=EXCLUDED.player_data,updated_at=NOW()
                        """,(match_id,team,player,_json(entry)))
            saved+=1
        connection.commit()
        return saved
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

def persist_score_and_enqueue(match_id, fixture, score, live_digest, scorecard_digest=None,
                              live_envelope=None, scorecard_envelope=None, enqueue_webhook=False,
                              webhook_digest=None):
    """Persist full score locally and enqueue explicitly enabled compact metrics."""
    enqueue_webhook = bool(enqueue_webhook)
    webhook_digest = webhook_digest or live_digest
    if not database_configured():
        return {"persisted": False, "sequence": 0, "queued": 0}
    match_id = str(match_id)
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT score_sequence,last_score_hash,last_scorecard_hash,event_sequence,last_webhook_score_hash,last_webhook_scorecard_hash,last_direct_score_hash FROM cricket_matches WHERE match_id=%s FOR UPDATE",(match_id,))
        current=cursor.fetchone()
        if not current:
            teams=(fixture or {}).get("teams") or []
            cursor.execute("""
              INSERT INTO cricket_matches(match_id,tournament,status,match_date,format,team_a,team_b,venue,fixture)
              VALUES(%s,%s,%s,NULLIF(%s,'')::date,%s,%s,%s,%s,%s::jsonb)
              ON CONFLICT(match_id) DO NOTHING
            """,(match_id,(fixture or {}).get("tournament"),(fixture or {}).get("status"),
                 str((fixture or {}).get("match_date") or ""),(fixture or {}).get("match_format") or (fixture or {}).get("format"),
                 (fixture or {}).get("team_a") or (teams[0] if teams else None),
                 (fixture or {}).get("team_b") or (teams[1] if len(teams)>1 else None),
                 (fixture or {}).get("venue"),_json(fixture)))
            cursor.execute("SELECT score_sequence,last_score_hash,last_scorecard_hash,event_sequence,last_webhook_score_hash,last_webhook_scorecard_hash FROM cricket_matches WHERE match_id=%s FOR UPDATE",(match_id,))
            current=cursor.fetchone()
        score_sequence,previous_hash,previous_card_hash,event_sequence,previous_webhook_hash,previous_webhook_card_hash=current[:6]
        previous_direct_hash = current[6] if len(current) > 6 else None
        score_sequence=int(score_sequence or 0)
        event_sequence=int(event_sequence or 0)
        changed=previous_hash!=live_digest
        if changed:
            score_sequence+=1
            cursor.execute("""
              UPDATE cricket_matches SET current_score=%s::jsonb,last_score_hash=%s,
                score_sequence=%s,status=COALESCE(%s,status),updated_at=NOW()
              WHERE match_id=%s
            """,(_json(score),live_digest,score_sequence,score.get("status"),match_id))
            cursor.execute("INSERT INTO cricket_score_history(match_id,sequence,score_hash,score) VALUES(%s,%s,%s,%s::jsonb)",
                           (match_id,score_sequence,live_digest,_json(score)))
            if str(score.get("status") or "").upper() in ("COMPLETED","FINISHED","RESULT","ABANDONED","CANCELLED","NO_RESULT"):
                cursor.execute("""
                  INSERT INTO cricket_match_results(match_id,result,final_score) VALUES(%s,%s,%s::jsonb)
                  ON CONFLICT(match_id) DO UPDATE SET result=EXCLUDED.result,final_score=EXCLUDED.final_score,confirmed_at=NOW()
                """,(match_id,score.get("result") or score.get("status"),_json(score)))
        else:
            cursor.execute("UPDATE cricket_matches SET current_score=%s::jsonb,updated_at=NOW() WHERE match_id=%s",(_json(score),match_id))
        # Do not mark a direct push as delivered until the HTTPS POST succeeds.
        # A failed request must remain eligible for retry on the next score poll.
        push_changed = previous_direct_hash != webhook_digest
        queued=0
        def make_envelope(event_type,event_id,sequence):
            payload={"match_id":match_id,"event_type":event_type,"event_id":event_id,
                     "sequence":sequence,"fixture":fixture or {},"score":score}
            encoded=base64.b64encode(_json(payload).encode("utf-8")).decode("ascii")
            return _json({"payload":encoded})
        queue_live = bool(enqueue_webhook and previous_webhook_hash != webhook_digest)
        if queue_live:
            event_sequence+=1
            event_id=str(uuid.uuid4())
            cursor.execute("""
              INSERT INTO cricket_webhook_outbox(event_id,match_id,sequence,event_type,digest,envelope)
              VALUES(%s,%s,%s,'live_score',%s,%s)
            """,(event_id,match_id,event_sequence,webhook_digest,live_envelope or make_envelope("live_score",event_id,event_sequence)))
            queued+=1
            cursor.execute("UPDATE cricket_matches SET last_webhook_score_hash=%s WHERE match_id=%s",(webhook_digest,match_id))
        card_fields=("batting","bowling","innings","innings_scores","extras","extras_detail","fall_of_wickets","scorecard","scorecard_details")
        has_card=any(score.get(field) not in (None,"",[],{}) for field in card_fields)
        card_changed=False  # Scorecards remain local; BigDaddy receives metrics only.
        if has_card and not enqueue_webhook and scorecard_digest and previous_card_hash!=scorecard_digest:
            cursor.execute("UPDATE cricket_matches SET last_scorecard_hash=%s WHERE match_id=%s",
                           (scorecard_digest,match_id))
        if card_changed:
            event_sequence+=1
            event_id=str(uuid.uuid4())
            cursor.execute("""
              INSERT INTO cricket_webhook_outbox(event_id,match_id,sequence,event_type,digest,requires_live_digest,envelope)
              VALUES(%s,%s,%s,'scorecard',%s,%s,%s)
            """,(event_id,match_id,event_sequence,scorecard_digest,live_digest,
                 scorecard_envelope or make_envelope("scorecard",event_id,event_sequence)))
            queued+=1
            cursor.execute("UPDATE cricket_matches SET last_scorecard_hash=%s,last_webhook_scorecard_hash=%s,event_sequence=%s WHERE match_id=%s",
                           (scorecard_digest,scorecard_digest,event_sequence,match_id))
        elif event_sequence != int(current[3] or 0):
            cursor.execute("UPDATE cricket_matches SET event_sequence=%s WHERE match_id=%s",(event_sequence,match_id))
        connection.commit()
        return {"persisted":changed,"sequence":score_sequence,"queued":queued,"push_changed":push_changed}
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()

def mark_direct_score_pushed(match_id, digest):
    """Persist the digest only after BigDaddy accepted the direct HTTPS POST."""
    if not database_configured():
        return False
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute(
            "UPDATE cricket_matches SET last_direct_score_hash=%s WHERE match_id=%s",
            (str(digest), str(match_id)),
        )
        updated = cursor.rowcount > 0
        connection.commit()
        return updated
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def claim_due_events(limit=3, now=None):
    if not database_configured():
        return []
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("""
          WITH due AS (
            SELECT o.event_id FROM cricket_webhook_outbox o
            WHERE ((o.status='PENDING' AND o.next_attempt_at<=COALESCE(%s,NOW()))
               OR (o.status='IN_FLIGHT' AND o.lease_until<NOW()))
            AND (o.event_type<>'scorecard' OR EXISTS (
              SELECT 1 FROM cricket_webhook_outbox live
              WHERE live.match_id=o.match_id AND live.event_type='live_score'
                AND live.digest=o.requires_live_digest AND live.status='DELIVERED'
            ))
            AND NOT EXISTS (
              SELECT 1 FROM cricket_webhook_outbox prior
              WHERE prior.match_id=o.match_id AND prior.sequence<o.sequence
                AND prior.status<>'DELIVERED'
            )
            ORDER BY CASE o.event_type WHEN 'fixture' THEN 0 WHEN 'live_score' THEN 1 ELSE 2 END,
                     o.next_attempt_at,o.created_at
            LIMIT %s FOR UPDATE SKIP LOCKED
          )
          UPDATE cricket_webhook_outbox o SET status='IN_FLIGHT',
            lease_until=NOW()+INTERVAL '45 seconds'
          FROM due WHERE o.event_id=due.event_id
          RETURNING o.event_id::text,o.match_id,o.sequence,o.event_type,o.envelope,o.attempts
        """, (now, max(1, min(20, int(limit)))))
        rows = cursor.fetchall()
        connection.commit()
        return [{"event_id":r[0],"match_id":r[1],"sequence":r[2],"event_type":r[3],
                 "envelope":r[4],"attempts":r[5]} for r in rows]
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def claim_due_match_started_events(limit=3):
    """Lease only pending match_started events for the direct BigDaddy receiver."""
    if not database_configured():
        return []
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("""
          WITH due AS (
            SELECT event_id FROM cricket_webhook_outbox
            WHERE event_type='match_started'
              AND ((status='PENDING' AND next_attempt_at<=NOW())
                OR (status='IN_FLIGHT' AND lease_until<NOW()))
            ORDER BY next_attempt_at,created_at
            LIMIT %s FOR UPDATE SKIP LOCKED
          )
          UPDATE cricket_webhook_outbox o SET status='IN_FLIGHT',
            lease_until=NOW()+INTERVAL '45 seconds'
          FROM due WHERE o.event_id=due.event_id
          RETURNING o.event_id::text,o.match_id,o.sequence,o.envelope,o.attempts
        """, (max(1, min(20, int(limit))),))
        rows = cursor.fetchall()
        connection.commit()
        return [{
            "event_id": row[0], "match_id": row[1], "sequence": row[2],
            "envelope": row[3], "attempts": row[4],
        } for row in rows]
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def mark_event_delivered(event_id, attempt_number, http_status=202):
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("""
          UPDATE cricket_webhook_outbox SET status='DELIVERED',attempts=%s,
            delivered_at=NOW(),lease_until=NULL,last_error=NULL WHERE event_id=%s
        """, (attempt_number, event_id))
        cursor.execute("""
          INSERT INTO cricket_webhook_attempts(event_id,attempt_number,http_status)
          VALUES(%s,%s,%s)
        """, (event_id, attempt_number, http_status))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def mark_event_retry(event_id, attempt_number, error, delay_seconds, http_status=None):
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("""
          UPDATE cricket_webhook_outbox SET status='PENDING',attempts=%s,
            next_attempt_at=NOW()+(%s * INTERVAL '1 second'),
            lease_until=NULL,last_error=%s WHERE event_id=%s
        """, (attempt_number, max(1, int(delay_seconds)), str(error)[:1000], event_id))
        cursor.execute("""
          INSERT INTO cricket_webhook_attempts(event_id,attempt_number,http_status,error)
          VALUES(%s,%s,%s,%s)
        """, (event_id, attempt_number, http_status, str(error)[:1000]))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def get_storage_status():
    if not database_configured():
        return {"configured": False, "connected": False, "pending_webhooks": 0}
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM cricket_webhook_outbox WHERE status<>'DELIVERED'")
        pending = cursor.fetchone()[0]
        return {"configured": True, "connected": True, "pending_webhooks": int(pending)}
    finally:
        connection.close()


def get_matches_needing_final_check(limit=3):
    """Return stale local LIVE matches so the phone can capture a final result after the live feed drops them."""
    if not database_configured():
        return []
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("""
          SELECT match_id,fixture FROM cricket_matches
          WHERE UPPER(REPLACE(COALESCE(status,''),' ','_')) IN ('LIVE','IN_PROGRESS','INNINGS_BREAK','STUMPS','LUNCH','TEA','UNKNOWN')
            AND match_date <= (NOW() AT TIME ZONE 'Asia/Kolkata')::date
            AND updated_at < NOW()-INTERVAL '3 minutes'
          ORDER BY updated_at ASC
          LIMIT %s
        """, (max(1, min(10, int(limit))),))
        rows = cursor.fetchall()
        result = []
        for match_id, fixture in rows:
            if isinstance(fixture, str):
                try: fixture = json.loads(fixture)
                except Exception: fixture = {}
            result.append({"match_id":str(match_id),"fixture":fixture if isinstance(fixture,dict) else {}})
        return result
    finally:
        connection.close()
