"""Transparent live cricket chase predictions and ball-event normalization.

Probabilities are estimates, not bookmaker odds or official provider predictions.
The model intentionally returns no probability when the match state is insufficient.
"""
import re


def overs_to_balls(overs):
    """Convert cricket notation (19.3 means 19 overs and 3 balls) to legal balls."""
    if overs is None:
        return None
    match = re.fullmatch(r"\s*(\d+)(?:\.(\d))?\s*", str(overs))
    if not match:
        return None
    balls_in_over = int(match.group(2) or 0)
    if balls_in_over > 5:
        return None
    return int(match.group(1)) * 6 + balls_in_over


def _clamp(value, low=0.0, high=100.0):
    return max(low, min(high, float(value)))


def estimate_chase_probability(teams, innings, current_score, match_format=None):
    """Estimate a limited-overs chase probability from the current innings state.

    The lightweight logistic model is deliberately labelled estimated. Test matches,
    first innings, unknown targets, and incomplete score states return None rather
    than presenting unsupported precision.
    """
    if not isinstance(teams, list) or len(teams) != 2 or not isinstance(innings, list) or not innings:
        return None
    fmt = str(match_format or "").strip().lower()
    if fmt and not any(token in fmt for token in ("t20", "odi", "one day", "50 over", "list a")):
        return None
    latest = innings[-1] if isinstance(innings[-1], dict) else {}
    target = latest.get("target")
    score = current_score if isinstance(current_score, dict) else {}
    runs = score.get("runs", latest.get("runs"))
    wickets = score.get("wickets", latest.get("wickets"))
    overs = score.get("overs", latest.get("overs"))
    if not isinstance(target, (int, float)) or not isinstance(runs, (int, float)) or not isinstance(wickets, (int, float)):
        return None
    if target <= 0 or runs < 0 or wickets < 0 or wickets > 10:
        return None
    batting_team = score.get("team") or latest.get("batting_team")
    bowling_team = latest.get("bowling_team")
    if not batting_team or not bowling_team:
        return None
    total_balls = 120 if "t20" in fmt else 300 if fmt else None
    if total_balls is None:
        return None
    balls_bowled = latest.get("legal_balls")
    if not isinstance(balls_bowled, int):
        balls_bowled = overs_to_balls(overs)
    if balls_bowled is None:
        return None
    balls_remaining = max(0, total_balls - balls_bowled)
    runs_needed = max(0, int(target - runs))
    if runs >= target:
        batting_pct = 100.0
    elif wickets >= 10 or balls_remaining == 0:
        batting_pct = 0.0
    else:
        required_rate = runs_needed * 6.0 / balls_remaining
        current_rate = (runs * 6.0 / balls_bowled) if balls_bowled > 0 else 0.0
        wickets_in_hand = 10 - int(wickets)
        # A smooth heuristic combines rate pressure, wickets in hand and time.
        # It is intentionally not described as statistically calibrated.
        logit = (
            0.62 * (current_rate - required_rate)
            + 0.19 * (wickets_in_hand - 5)
            + 0.018 * (balls_remaining - 60)
        )
        batting_pct = _clamp(100.0 / (1.0 + pow(2.718281828, -max(-20.0, min(20.0, logit)))))
    batting_pct = round(batting_pct, 1)
    bowling_pct = round(100.0 - batting_pct, 1)
    return {
        "status": "estimated",
        "model": "limited_overs_chase_v1",
        "format": match_format or "limited_overs",
        "innings": latest.get("innings_number"),
        "current_batting_team": batting_team,
        "probabilities": {
            batting_team: batting_pct,
            bowling_team: bowling_pct,
        },
        "runs_needed": runs_needed,
        "balls_remaining": balls_remaining,
        "required_run_rate": round(runs_needed * 6.0 / balls_remaining, 2) if balls_remaining else 0.0,
        "confidence": "low",
    }


def extract_ball_events(payload, match_id=None):
    """Normalize ball commentary only when the provider payload actually includes it."""
    if not isinstance(payload, dict):
        return []
    candidates = []
    for key in ("matchCommentary", "commentaryList", "commentary", "ballByBall", "ball_by_ball", "comwrapper"):
        value = payload.get(key)
        if isinstance(value, list):
            candidates.extend(value)
        elif isinstance(value, dict):
            for nested_key in ("commentaryList", "commentary", "items", "balls", "events", "comwrapper"):
                nested = value.get(nested_key)
                if isinstance(nested, list):
                    candidates.extend(nested)
    events = []
    seen = set()
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        commentary = raw.get("commentary") if isinstance(raw.get("commentary"), dict) else raw
        text = commentary.get("commtxt") or commentary.get("commText") or commentary.get("commentary") or commentary.get("text") or commentary.get("comment")
        over = commentary.get("overnum", commentary.get("overNumber", commentary.get("over", commentary.get("over_num"))))
        ball = commentary.get("ballnbr", commentary.get("ballNumber", commentary.get("ball", commentary.get("ball_num"))))
        score_text = str(commentary.get("batteamscore") or "")
        score_match = re.search(r"(\\d+)\\s*[-/]\\s*(\\d+)", score_text)
        cumulative_runs = commentary.get("cumulativeRuns", commentary.get("scoreAfter", commentary.get("teamScore")))
        if cumulative_runs is None and score_match:
            cumulative_runs = int(score_match.group(1))
        ball_runs = commentary.get("totalRuns", commentary.get("runs", commentary.get("run")))
        wickets = commentary.get("wicketsAfter", commentary.get("wicketCount"))
        if wickets is None and score_match:
            wickets = int(score_match.group(2))
        event = {
            "match_id": match_id,
            "innings": commentary.get("inningsid", commentary.get("inningsNumber", commentary.get("innings", commentary.get("inning")))),
            "over": over,
            "ball": ball,
            "text": str(text).strip() if text else None,
            "batter": commentary.get("batsmanName") or commentary.get("batter"),
            "bowler": commentary.get("bowlerName") or commentary.get("bowler"),
            "ball_runs": ball_runs if isinstance(ball_runs, (int, float)) else None,
            "runs": cumulative_runs if isinstance(cumulative_runs, (int, float)) else None,
            "wickets": wickets if isinstance(wickets, (int, float)) else None,
            "timestamp": commentary.get("timestamp") or commentary.get("eventTime"),
            "event_id": commentary.get("eventId") or commentary.get("id") or (str(commentary.get("inningsid")) + ":" + str(over) + ":" + str(ball) if over is not None and ball is not None else None),
        }
        if event["text"] is None and event["over"] is None and event["event_id"] is None:
            continue
        identity = event["event_id"] or (event["innings"], event["over"], event["ball"], event["text"])
        if identity in seen:
            continue
        seen.add(identity)
        events.append(event)
    return events


def build_probability_timeline(events, teams, innings, match_format=None):
    """Build graph points only for ball events with cumulative score and wickets."""
    if not isinstance(events, list):
        return []
    points = []
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get("runs"), (int, float)) or not isinstance(event.get("wickets"), (int, float)):
            continue
        event_innings = event.get("innings")
        matching = [row for row in (innings or []) if isinstance(row, dict) and
                    (event_innings is None or str(row.get("innings_number")) == str(event_innings))]
        if not matching:
            continue
        state = dict(matching[-1])
        state["runs"] = event["runs"]
        state["wickets"] = event["wickets"]
        over = event.get("over")
        ball = event.get("ball")
        if isinstance(over, (int, float)) and isinstance(ball, (int, float)):
            state["legal_balls"] = int(over) * 6 + int(ball)
            state["overs"] = float(over) + float(ball) / 10.0
        probability = estimate_chase_probability(
            teams, [state], {"team": state.get("batting_team"), "runs": state["runs"],
                             "wickets": state["wickets"], "overs": state.get("overs")},
            match_format,
        )
        if probability:
            points.append({
                "event_id": event.get("event_id"),
                "over": over,
                "ball": ball,
                "team": state.get("batting_team"),
                "probabilities": probability["probabilities"],
                "status": "estimated",
            })
    return points
