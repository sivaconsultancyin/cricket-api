"""Strict status checks shared by the Cricbuzz live poller and webhook."""

import re


_COMPLETED_STATUS = re.compile(
    r"\\b(complete|completed|result|won|drawn|abandoned|no\\s+result|match\\s+over)\\b",
    re.IGNORECASE,
)
_LIVE_STATUS = re.compile(
    r"\\b(live|in\\s+progress|innings\\s+break|day\\s*[1-5]|stumps|"
    r"lunch|tea|drinks|rain\\s+break)\\b",
    re.IGNORECASE,
)


def _status_text(value):
    if isinstance(value, dict):
        value = value.get("status")
    return re.sub(r"\\s+", " ", str(value or "")).strip()


def is_confirmed_live_match(score, fixture=None):
    """Return True only when Cricbuzz explicitly indicates active match play.

    A completed marker always wins over a stale live badge. A scorecard being
    available is deliberately insufficient: completed matches have scorecards
    too. The fixture status is a fallback for live-feed records whose detail
    endpoint omits its status.
    """
    score_status = _status_text(score)
    fixture_status = _status_text(fixture)

    if _COMPLETED_STATUS.search(score_status) or _COMPLETED_STATUS.search(fixture_status):
        return False

    return bool(
        _LIVE_STATUS.search(score_status)
        or _LIVE_STATUS.search(fixture_status)
    )


__all__ = ["is_confirmed_live_match"]
