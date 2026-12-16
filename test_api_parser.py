import csv
import importlib.util
import os
import tempfile
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

import api_parser


class APIParserTests(unittest.TestCase):
    @staticmethod
    def _sample_payloads():
        return {
            "/event/123": {
                "event": {
                    "homeTeam": {"id": 1, "name": "Home"},
                    "awayTeam": {"id": 2, "name": "Away"},
                }
            },
            "/event/123/average-positions": {
                "home": [{
                    "player": {
                        "id": 11,
                        "name": "Keeper",
                        "shirtNumber": 1,
                        "position": "G",
                    },
                    "averageX": 5,
                    "averageY": 50,
                }],
                "away": [],
            },
            "/event/123/player/11/heatmap": {
                "heatmap": [{"x": x, "y": 40} for x in range(10, 70, 10)]
            },
            "/event/123/shotmap": {
                "shotmap": [{
                    "player": {"id": 11, "name": "Keeper"},
                    "playerCoordinates": {"x": 20, "y": 40},
                    "timeSeconds": 120,
                    "shotType": "saved",
                    "isHome": True,
                }]
            },
        }

    def test_parse_match_url_and_search_input(self):
        self.assertEqual(
            api_parser._parse_input(
                "https://www.sofascore.com/football/match/teams/12345678"
            ),
            {"match_id": "12345678"},
        )
        parsed = api_parser._parse_input("Легия - Ракув 16.12.2026")
        self.assertEqual(parsed["home"], "Легия")
        self.assertEqual(parsed["away"], "Ракув")
        self.assertEqual(parsed["date"].isoformat(), "2026-12-16")

    def test_sofascore_search_requires_exact_date_and_teams(self):
        matching_time = int(
            datetime(2026, 12, 16, tzinfo=timezone.utc).timestamp()
        )
        payload = {
            "results": [
                {"entity": {
                    "id": 1,
                    "homeTeam": {"name": "Legia"},
                    "awayTeam": {"name": "Rakow"},
                    "startTimestamp": matching_time - 86400,
                }},
                {"entity": {
                    "id": 2,
                    "homeTeam": {"name": "Legia"},
                    "awayTeam": {"name": "Rakow"},
                    "startTimestamp": matching_time,
                }},
            ]
        }
        with patch("api_parser._sofa_get", return_value=payload):
            match_id = api_parser._find_sofascore_match(
                "Legia", "Rakow", date(2026, 12, 16)
            )
        self.assertEqual(match_id, "2")

    def test_rejects_non_sofascore_url_and_invalid_statsbomb_id(self):
        with self.assertRaises(ValueError):
            api_parser._parse_input("https://example.com/match/12345")
        with self.assertRaises(ValueError):
            api_parser._parse_input("https://notsofascore.com/match/12345")
        with self.assertRaises(ValueError):
            api_parser.load_statsbomb_match("../123")

    def test_urllib_fallback_parses_json(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{"ok": true}'

        with patch("api_parser.requests", None), patch(
            "api_parser.urlopen", return_value=FakeResponse()
        ) as urlopen:
            payload = api_parser._get_json(
                "https://api.example.test/search", params={"q": "a team"}
            )
        self.assertEqual(payload, {"ok": True})
        self.assertIn("q=a+team", urlopen.call_args.args[0].full_url)

    def test_sofascore_data_is_normalized_to_project_rows(self):
        payloads = self._sample_payloads()
        with patch(
            "api_parser._sofa_get",
            side_effect=lambda path, params=None: payloads[path],
        ):
            rows, summary, metadata = api_parser._sofascore_rows("123")
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[0]["field_x"], 10.5)
        self.assertEqual(rows[0]["field_y"], 27.2)
        self.assertEqual(rows[0]["position"], "GK")
        self.assertEqual(rows[-1]["object_type"], "event")
        self.assertEqual(rows[-1]["time_sec"], 120)
        self.assertEqual(summary[0]["team"], "Team_A")
        self.assertEqual(metadata["heatmap_points"], 6)

    @unittest.skipUnless(
        importlib.util.find_spec("openpyxl"),
        "openpyxl is required to exercise xlsx output",
    )
    def test_fetch_writes_comparator_compatible_files(self):
        payloads = self._sample_payloads()

        def fake_get(path, params=None):
            return payloads[path]

        old_cwd = os.getcwd()
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                os.chdir(temp_dir)
                with patch("api_parser._sofa_get", side_effect=fake_get):
                    result = api_parser.fetch_match_data(
                        "https://www.sofascore.com/football/match/teams/123"
                    )

                with open("match_tracking.csv", newline="", encoding="utf-8-sig") as file:
                    reader = csv.DictReader(file, delimiter=";")
                    self.assertEqual(reader.fieldnames, list(api_parser.CSV_COLUMNS))
                    rows = list(reader)
                self.assertEqual(result["source"], "Sofascore")
                self.assertEqual(result["heatmap_points"], 6)
                self.assertEqual(rows[0]["team"], "Team_A")
                self.assertEqual(rows[0]["position"], "GK")
                self.assertEqual(rows[0]["player_name"], "Keeper")
                self.assertEqual(rows[-1]["object_type"], "event")
                self.assertEqual(rows[-1]["field_x"], "21.0")
                self.assertTrue(os.path.isfile("positions_summary.xlsx"))
        finally:
            os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
