import csv
import os
import tempfile
import unittest

import app_windows


class WindowsAppAnalysisTests(unittest.TestCase):
    def test_statsbomb_events_are_scaled_and_positioned(self):
        events = [
            {
                "team": {"name": "Home"},
                "player": {"position": {"name": "Center Forward"}},
                "location": [60, 40],
                "period": 1,
                "type": {"name": "Shot"},
            },
            {
                "team": {"name": "Away"},
                "player": {"position": {"name": "Right Back"}},
                "location": [60, 40],
                "period": 1,
                "type": {"name": "Pass"},
            },
        ]
        home = app_windows.statsbomb_profile(events, "Home", is_home=True)
        away = app_windows.statsbomb_profile(events, "Away", is_home=False)
        self.assertEqual(home["heat"][app_windows.POSITION_INDEX["ST"]].sum(), 1)
        self.assertEqual(away["heat"][app_windows.POSITION_INDEX["RB"]].sum(), 1)
        self.assertEqual(home["shots"], 1)
        self.assertEqual(away["passes"], 1)
        self.assertAlmostEqual(home["x_sum"], 52.5)

    def test_local_semicolon_csv_and_identical_profile_scoring(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "match.csv")
            with open(path, "w", newline="", encoding="utf-8") as file:
                writer = csv.writer(file, delimiter=";")
                writer.writerow(("team", "position", "field_x", "field_y", "event"))
                writer.writerow(("Example FC", "CB", 30, 34, "pass"))
                writer.writerow(("Example FC", "ST", 80, 20, "shot"))
            profile = app_windows.local_csv_profiles(path)["Example FC"]

        self.assertEqual(profile["passes"], 1)
        self.assertEqual(profile["shots"], 1)
        combined = app_windows.combine_profiles([profile, profile, profile])
        comparison = app_windows.compare_profiles(combined, combined)
        self.assertAlmostEqual(comparison["score"], 100)
        self.assertAlmostEqual(combined["matches"], 3)

    def test_local_csv_rejects_missing_required_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "bad.csv")
            with open(path, "w", newline="", encoding="utf-8") as file:
                file.write("team,position,x_coord,y_coord\nHome,CB,10,20\n")
            with self.assertRaisesRegex(ValueError, "field_x"):
                app_windows.local_csv_profiles(path)

    def test_three_match_profile_averages_games_not_event_volume(self):
        first = app_windows._empty_profile()
        second = app_windows._empty_profile()
        app_windows._add_observation(first, "ST", 84, 20, "shot")
        for _ in range(100):
            app_windows._add_observation(second, "CB", 21, 48, "pass")
        combined = app_windows.combine_profiles([first, second])
        self.assertAlmostEqual(combined["avg_x"], 52.5)
        self.assertAlmostEqual(
            combined["heat"][app_windows.POSITION_INDEX["ST"]].sum(), 1
        )
        self.assertAlmostEqual(
            combined["heat"][app_windows.POSITION_INDEX["CB"]].sum(), 1
        )


if __name__ == "__main__":
    unittest.main()
