import unittest
from unittest.mock import patch

import wsgi


class _Cursor:
    def __init__(self, rows):
        self.description = [(name,) for name in (
            "match_id", "tournament", "status", "match_date", "format",
            "team_a", "team_b", "current_score", "fixture", "updated_at",
            "result", "final_score", "confirmed_at",
        )]
        self.rows = rows

    def execute(self, *_args, **_kwargs):
        return None

    def fetchall(self):
        return self.rows

    def close(self):
        return None


class _Connection:
    def __init__(self, rows):
        self._cursor = _Cursor(rows)

    def cursor(self):
        return self._cursor

    def close(self):
        return None


class AdminSelectionTests(unittest.TestCase):
    def test_format_selection_limits_live_score_poller(self):
        with (
            patch.object(wsgi, "_load_admin_selection", return_value={
                "all": False, "formats": ["TEST"], "tournaments": [], "match_ids": []
            }),
            patch.object(wsgi, "_homepage_live_match_ids", {101, 102}),
            patch.object(wsgi, "_schedule_live_match_ids", set()),
            patch.object(wsgi, "_latest_fixtures", {
                "101": {"match_format": "TEST"},
                "102": {"match_format": "T20"},
            }),
            patch.object(wsgi, "_original_set_live_match_ids") as publish,
        ):
            wsgi._refresh_selected_live_ids()
        publish.assert_called_once_with([101])

    def test_all_selection_enables_every_discovered_live_match(self):
        with (
            patch.object(wsgi, "_load_admin_selection", return_value={
                "all": True, "formats": [], "tournaments": [], "match_ids": []
            }),
            patch.object(wsgi, "_homepage_live_match_ids", {101, 102}),
            patch.object(wsgi, "_schedule_live_match_ids", {103}),
            patch.object(wsgi, "_latest_fixtures", {}),
            patch.object(wsgi, "_original_set_live_match_ids") as publish,
        ):
            wsgi._refresh_selected_live_ids()
        publish.assert_called_once_with([101, 102, 103])

    def test_dashboard_lists_only_selected_matches(self):
        rows = [
            ("101", "International", "Upcoming", None, "TEST", "A", "B", None, {}, None, None, None, None),
            ("102", "Franchise", "Upcoming", None, "T20", "C", "D", None, {}, None, None, None, None),
        ]
        with (
            patch.object(wsgi.postgres_store, "database_configured", return_value=True),
            patch.object(wsgi.postgres_store, "_connect", return_value=_Connection(rows)),
            patch.object(wsgi, "_load_admin_selection", return_value={
                "all": False, "formats": ["TEST"], "tournaments": [], "match_ids": []
            }),
        ):
            response = wsgi.app.test_client().get("/api/local-matches?status=upcoming")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [match["match_id"] for match in response.get_json()["data"]["matches"]],
            ["101"],
        )


if __name__ == "__main__":
    unittest.main()
