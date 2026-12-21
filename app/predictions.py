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
    """Estimate limited-overs win probability; never imply an official forecast."""
    if not isinstance(teams, list) or len(teams) != 2 or not isinstance(innings, list) or not innings:
        return None
    fmt = str(match_format or "").strip().lower()
    if not any(token in fmt for token in ("t20", "odi", "one day", "50 over", "list a")):
        return None
    latest = innings[-1] if isinstance(innings[-1], dict) else {}
    score = current_score if isinstance(current_score, dict) else {}
    runs = score.get("runs", latest.get("runs"))
    wickets = score.get("wickets", latest.get("wickets"))
    overs = score.get("overs", latest.get("overs"))
    batting_team = score.get("team") or latest.get("batting_team")
    bowling_team = latest.get("bowling_team")
    if not isinstance(runs, (int, float)) or not isinstance(wickets, (int, float)):
        return None
    if not batting_team or not bowling_team or wickets < 0 or wickets > 10 or runs < 0:
        return None
    total_balls = 120 if "t20" in fmt else 300
    balls_bowled = latest.get("legal_balls")
    if not isinstance(balls_bowled, int):
        balls_bowled = overs_to_balls(overs)
    if balls_bowled is None or balls_bowled > total_balls:
        return None
    balls_remaining = max(0, total_balls - balls_bowled)
    target = latest.get("target")
    if isinstance(target, (int, float)):
        runs_needed = max(0, int(target - runs))
        if runs >= target:
            batting_pct = 100.0
        elif wickets >= 10 or balls_remaining == 0:
            batting_pct = 0.0
        else:
            required_rate = runs_needed * 6.0 / balls_remaining
            current_rate = (runs * 6.0 / balls_bowled) if balls_bowled > 0 else 0.0
            wickets_in_hand = 10 - int(wickets)
            logit = (
                0.62 * (current_rate - required_rate)
                + 0.19 * (wickets_in_hand - 5)
                + 0.018 * (balls_remaining - 60)
            )
            batting_pct = _clamp(100.0 / (1.0 + pow(2.718281828, -max(-20.0, min(20.0, logit)))))
        model = "limited_overs_chase_v1"
        required_rate = round(runs_needed * 6.0 / balls_remaining, 2) if balls_remaining else 0.0
    elif (latest.get("innings_number") in (1, "1")) and balls_bowled < total_balls:
        # First-innings estimate compares a conservative projected total with a
        # format baseline. This is explicitly low-confidence and not calibrated.
        par_score = 170.0 if "t20" in fmt else 270.0
        uncertainty = 24.0 if "t20" in fmt else 36.0
        current_rate = (runs * 6.0 / balls_bowled) if balls_bowled > 0 else par_score / (total_balls / 6.0)
        wickets_in_hand = 10 - int(wickets)
        projected_total = runs + current_rate * (balls_remaining / 6.0) * (0.55 + 0.045 * wickets_in_hand)
        if balls_bowled == 0:
            projected_total = par_score
        logit = (projected_total - par_score) / uncertainty
        batting_pct = _clamp(100.0 / (1.0 + pow(2.718281828, -max(-20.0, min(20.0, logit)))))
        model = "limited_overs_first_innings_v1"
        runs_needed = None
        required_rate = None
    else:
        return None
    batting_pct = round(batting_pct, 1)
    bowling_pct = round(100.0 - batting_pct, 1)
    result = {
        "status": "estimated",
        "model": model,
        "format": match_format,
        "innings": latest.get("innings_number"),
        "current_batting_team": batting_team,
        "probabilities": {batting_team: batting_pct, bowling_team: bowling_pct},
        "balls_remaining": balls_remaining,
        "confidence": "low",
    }
    if runs_needed is not None:
        result["runs_needed"] = runs_needed
        result["required_run_rate"] = required_rate
    return result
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
        score_match = re.search(r"(\d+)\s*[-/]\s*(\d+)", score_text)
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
