"""Durable local PostgreSQL storage and transactional webhook outbox.

Termux uses pg8000 (pure Python) so no native libpq wheel is required.
"""
import base64
import hashlib
import json
import logging
import os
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
        cursor.execute("""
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
          score_sequence BIGINT NOT NULL DEFAULT 0,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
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
          event_type TEXT NOT NULL CHECK (event_type IN ('live_score','scorecard','match_result')),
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
        """)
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


def save_fixtures(fixtures):
    if not database_configured():
        return 0
    rows = [row for row in (fixtures or []) if isinstance(row, dict)]
    if not rows:
        return 0
    connection = _connect()
    saved = 0
    try:
        cursor = connection.cursor()
        for fixture in rows:
            match_id = str(fixture.get("id") or fixture.get("match_id") or "").strip()
            teams = fixture.get("teams") or []
            if not match_id:
                continue
            team_a = fixture.get("team_a") or fixture.get("teamA") or (teams[0] if len(teams) > 0 else None)
            team_b = fixture.get("team_b") or fixture.get("teamB") or (teams[1] if len(teams) > 1 else None)
            tournament = fixture.get("tournament") or fixture.get("series") or fixture.get("series_name")
            cursor.execute("""
              INSERT INTO cricket_matches(match_id,tournament,status,match_date,format,team_a,team_b,venue,fixture)
              VALUES(%s,%s,%s,NULLIF(%s,'')::date,%s,%s,%s,%s,%s::jsonb)
              ON CONFLICT(match_id) DO UPDATE SET
                tournament=COALESCE(EXCLUDED.tournament,cricket_matches.tournament),
                status=CASE WHEN cricket_matches.status IN ('COMPLETED','CANCELLED','ABANDONED')
                            THEN cricket_matches.status ELSE COALESCE(EXCLUDED.status,cricket_matches.status) END,
                match_date=COALESCE(EXCLUDED.match_date,cricket_matches.match_date),
                format=COALESCE(EXCLUDED.format,cricket_matches.format),
                team_a=COALESCE(EXCLUDED.team_a,cricket_matches.team_a),
                team_b=COALESCE(EXCLUDED.team_b,cricket_matches.team_b),
                venue=COALESCE(EXCLUDED.venue,cricket_matches.venue),
                fixture=cricket_matches.fixture || EXCLUDED.fixture,
                updated_at=NOW()
            """, (match_id, tournament, fixture.get("status"), str(fixture.get("match_date") or ""),
                  fixture.get("match_format") or fixture.get("format"), team_a, team_b,
                  fixture.get("venue"), _json(fixture)))
            for team in (team_a, team_b):
                if team:
                    cursor.execute("INSERT INTO cricket_teams(team_name) VALUES(%s) ON CONFLICT(team_name) DO UPDATE SET updated_at=NOW()", (str(team),))
            if tournament:
                cursor.execute("INSERT INTO cricket_tournaments(tournament_name) VALUES(%s) ON CONFLICT(tournament_name) DO UPDATE SET updated_at=NOW()", (str(tournament),))
            squad = fixture.get("squad") or fixture.get("squads") or []
            if isinstance(squad, list):
                for entry in squad:
                    if not isinstance(entry, dict):
                        continue
                    team = str(entry.get("team") or entry.get("team_name") or team_a or "")
                    player = str(entry.get("name") or entry.get("player_name") or "").strip()
                    if player and team:
                        cursor.execute("""
                          INSERT INTO cricket_match_squads(match_id,team_name,player_name,player_data)
                          VALUES(%s,%s,%s,%s::jsonb)
                          ON CONFLICT(match_id,team_name,player_name) DO UPDATE SET
                            player_data=EXCLUDED.player_data,updated_at=NOW()
                        """, (match_id, team, player, _json(entry)))
            saved += 1
        connection.commit()
        return saved
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def persist_score_and_enqueue(match_id, fixture, score, live_digest, scorecard_digest=None,
                              live_envelope=None, scorecard_envelope=None):
    """Persist a score transition and its outbound events in one transaction."""
    if not database_configured():
        return {"persisted": False, "sequence": 0, "queued": 0}
    match_id = str(match_id)
    connection = _connect()
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT score_sequence,last_score_hash FROM cricket_matches WHERE match_id=%s FOR UPDATE", (match_id,))
        current = cursor.fetchone()
        if not current:
            save_fixtures([fixture or {"id": match_id}])
            cursor.execute("SELECT score_sequence,last_score_hash FROM cricket_matches WHERE match_id=%s FOR UPDATE", (match_id,))
            current = cursor.fetchone()
        sequence = int(current[0] or 0)
        previous_hash = current[1]
        changed = previous_hash != live_digest
        if changed:
            sequence += 1
            cursor.execute("""
              UPDATE cricket_matches SET current_score=%s::jsonb,last_score_hash=%s,
                score_sequence=%s,status=COALESCE(%s,status),updated_at=NOW()
              WHERE match_id=%s
            """, (_json(score), live_digest, sequence, score.get("status"), match_id))
            cursor.execute("""
              INSERT INTO cricket_score_history(match_id,sequence,score_hash,score)
              VALUES(%s,%s,%s,%s::jsonb)
            """, (match_id, sequence, live_digest, _json(score)))
            if str(score.get("status") or "").upper() in ("COMPLETED","FINISHED","RESULT","ABANDONED","CANCELLED","NO_RESULT"):
                cursor.execute("""
                  INSERT INTO cricket_match_results(match_id,result,final_score)
                  VALUES(%s,%s,%s::jsonb)
                  ON CONFLICT(match_id) DO UPDATE SET result=EXCLUDED.result,
                    final_score=EXCLUDED.final_score,confirmed_at=NOW()
                """, (match_id, score.get("result") or score.get("status"), _json(score)))
        else:
            cursor.execute("UPDATE cricket_matches SET current_score=%s::jsonb,updated_at=NOW() WHERE match_id=%s",
                           (_json(score), match_id))
        queued = 0
        if live_envelope and changed:
            event_id = str(uuid.uuid4())
            cursor.execute("""
              INSERT INTO cricket_webhook_outbox(event_id,match_id,sequence,event_type,digest,envelope)
              VALUES(%s,%s,%s,'live_score',%s,%s)
              ON CONFLICT(match_id,event_type,sequence) DO NOTHING
            """, (event_id, match_id, sequence, live_digest, live_envelope))
            queued += cursor.rowcount
        if scorecard_envelope and scorecard_digest:
            cursor.execute("""
              INSERT INTO cricket_webhook_outbox(event_id,match_id,sequence,event_type,digest,requires_live_digest,envelope)
              VALUES(%s,%s,%s,'scorecard',%s,%s,%s)
              ON CONFLICT(match_id,event_type,sequence) DO NOTHING
            """, (str(uuid.uuid4()), match_id, sequence, scorecard_digest, live_digest, scorecard_envelope))
            queued += cursor.rowcount
        connection.commit()
        return {"persisted": changed, "sequence": sequence, "queued": queued}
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
            WHERE (o.status='PENDING' AND o.next_attempt_at<=COALESCE(%s,NOW()))
               OR (o.status='IN_FLIGHT' AND o.lease_until<NOW())
            AND (o.event_type<>'scorecard' OR EXISTS (
              SELECT 1 FROM cricket_webhook_outbox live
              WHERE live.match_id=o.match_id AND live.event_type='live_score'
                AND live.digest=o.requires_live_digest AND live.status='DELIVERED'
            ))
            ORDER BY CASE o.event_type WHEN 'live_score' THEN 0 ELSE 1 END,
                     o.next_attempt_at,o.created_at
            FOR UPDATE SKIP LOCKED LIMIT %s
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
