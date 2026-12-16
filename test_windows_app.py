import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import app_windows


class WindowsAppProfileTests(unittest.TestCase):
    def test_statsbomb_event_locations_are_scaled_and_attack_oriented(self):
        profile = app_windows.Profile()
        teams = {10: "Home", 20: "Away", "home_id": 10, "away_id": 20}
        events = [
            {
                "team": {"id": 20},
                "location": [24, 16],
                "period": 1,
                "position": {"name": "Right Midfield"},
                "type": {"name": "Pass"},
            },
            {
                "team": {"id": 10},
                "location": [60, 40],
                "period": 1,
                "position": {"name": "Goalkeeper"},
                "type": {"name": "Shot"},
            },
        ]
        with patch.object(app_windows, "_iter_json_array", return_value=iter(events)):
            app_windows._profile_statsbomb_match(profile, 42, "Away", teams)

        result = profile.as_dict("Away")
        self.assertEqual(result["matches"], 1)
        self.assertEqual(result["position_events"][app_windows.POSITION_INDEX["RM"]], 1)
        self.assertEqual(result["metrics"]["avg_x"], 84.0)
        self.assertEqual(result["passes_per_match"], 1)

    def test_local_csv_filters_team_and_counts_passes_and_shots(self):
        contents = (
            "time_sec;frame;object_type;team;position;field_x;field_y;event\n"
            "0;1;player;Blue;ST;52.5;34;Pass\n"
            "0;2;player;Blue;ST;105;68;Shot\n"
            "0;3;player;Red;GK;0;0;Pass\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "match.csv"
            path.write_text(contents, encoding="utf-8")
            profile = app_windows.Profile()
            app_windows._profile_csv_match(profile, str(path), "Blue")

        result = profile.as_dict("Blue")
        self.assertEqual(result["metrics"]["touches_per_match"], 2)
        self.assertEqual(result["metrics"]["shots_per_match"], 1)
        self.assertEqual(result["passes_per_match"], 1)
        self.assertEqual(result["metrics"]["avg_x"], 78.75)

    def test_identical_profiles_score_as_a_perfect_match(self):
        profile = app_windows.Profile()
        profile.add_event(20, 20, "CM", "Pass")
        profile.finish_match()
        comparison = profile.as_dict("A")

        score, positions = app_windows._similarity(comparison, comparison)

        self.assertEqual(score, 1)
        self.assertTrue(all(row["similarity"] == 1 for row in positions))

    def test_statsbomb_stream_decoder_handles_chunk_boundaries(self):
        response = Mock()
        response.iter_content.return_value = iter(
            [b'[{"event":', b'"pass"},', b'{"event":"shot"}]']
        )
        with patch.object(app_windows.requests, "get", return_value=response):
            events = list(app_windows._iter_json_array("https://example.test/events.json"))

        self.assertEqual(events, [{"event": "pass"}, {"event": "shot"}])
        response.close.assert_called_once()

    def test_report_export_writes_excel_and_csv(self):
        profile = app_windows.Profile()
        profile.add_event(30, 34, "CM", "Pass")
        profile.finish_match()
        result_profile = profile.as_dict("Blue")
        score, positions = app_windows._similarity(result_profile, result_profile)
        result = {
            "team": "Blue",
            "score": score,
            "heat_score": 1,
            "metric_score": 1,
            "positions": positions,
            "profile": result_profile,
        }
        with tempfile.TemporaryDirectory() as directory:
            excel_path = Path(directory) / "report.xlsx"
            csv_path = app_windows._export_report(str(excel_path), [result])

            self.assertTrue(excel_path.is_file())
            self.assertTrue(Path(csv_path).is_file())
            from openpyxl import load_workbook

            workbook = load_workbook(excel_path, read_only=True)
            self.assertEqual(workbook["Рейтинг"].max_row, 2)
            self.assertEqual(workbook["Позиции"].max_row, 11)
            workbook.close()


if __name__ == "__main__":
    unittest.main()
