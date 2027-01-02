import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import football_self_learning as model


class PhysicalVectorTests(unittest.TestCase):
    def _profile(self, team, scores, attack_zones):
        items = []
        positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST", "ST"]
        positions_x = [5, 25, 30, 35, 45, 50, 55, 70, 75, 82, 85]
        for i, ((gf, ga), attack_zone) in enumerate(zip(scores, attack_zones)):
            players = pd.DataFrame({
                "object_type": ["player"] * 11,
                "position": positions,
                "field_x": positions_x,
                "field_y": [34, 20, 34, 48, 20, 34, 48, 20, 48, 30, 38],
                "player_key": [f"privateplayer{i}_{j}" for j in range(11)],
                "event": ["pass"] * 11,
                "p_shots": [1] * 11,
                "p_key_passes": [1] * 11,
                "p_rating": [7] * 11,
                "goals_for": [gf] * 11,
                "goals_against": [ga] * 11,
            })
            raw = {
                "att_zone_pct": attack_zone,
                "box_pct": 5.0,
                "shots": 2.0,
                "passes_per_shot": 30.0,
                "passes": 360.0,
                "avg_x": 52.5,
                "poss": 50.0,
                "flank_att_pct": 20.0,
            }
            items.append({
                "dt": pd.Timestamp("2026-08-01") + pd.Timedelta(days=6 * i),
                "date": f"{1 + 6 * i:02d}.08.2026",
                "team": team,
                "df": players,
                "sig": {"raw_info": raw, "stats_vec": np.zeros(7)},
                "raw_info": raw,
            })
        feature_pack = {
            "r_star": "M1",
            "gamma": 0.0,
            "eta_human": 1.0,
            "f_final": 1.0,
            "bridge_alive": True,
            "calendar_eta_adjusted": False,
            "human_note": "PrivatePlayerSurname",
        }
        with (
            patch.object(model, "_compute_zone_grid_6x4", return_value=np.zeros((6, 4))),
            patch.object(model, "_compute_step_levers", return_value={"M1": 0.0, "dominant_flank": "center"}),
            patch.object(model, "_build_squad_interaction_graph", return_value={}),
            patch.object(model, "_select_main_feature_and_human_factor", return_value=feature_pack),
        ):
            return model.analyze_team_steps(
                items,
                {"w_xt": 1.35, "w_eff": 1.0, "w_goals": 1.2, "trap_line": 54.5},
            )

    def test_constant_goal_difference_uses_finite_conversion_fallback(self):
        profile = self._profile("Home", [(1, 0)] * 3, [15.0, 25.0, 35.0])
        self.assertAlmostEqual(profile["physics"]["rho_conv"], 0.3)
        self.assertTrue(all(step["F_t"] > 0 for step in profile["steps"]))
        self.assertTrue(all({"D_t", "C_t", "R_t", "dt_hours"} <= step.keys() for step in profile["steps"]))

    def test_negative_conversion_is_reported_without_player_names(self):
        home = self._profile("Home", [(2, 0), (1, 1), (0, 2)], [15.0, 25.0, 35.0])
        away = self._profile("Away", [(1, 1)] * 3, [25.0, 25.0, 25.0])
        self.assertLess(home["physics"]["rho_conv"], 0.0)
        clash = {
            "attack_mult_a": 1.0, "attack_mult_b": 1.0,
            "clash_a": 0.0, "clash_b": 0.0,
            "reasons_a": [], "reasons_b": [],
        }
        with (
            patch.object(model, "compute_similarity_details", return_value=(0.0, None, None)),
            patch.object(model, "_compute_style_clash_bonus", return_value=clash),
        ):
            result = model.evaluate_positional_matrix(
                home,
                away,
                {"theta_att": 0.45, "theta_def": 0.35, "pi0": 0.05},
                city_name="Test City",
                up_ctx={
                    "city": "Test City", "weather_factor": 0.78,
                    "weather_note": "шторм", "rain_mm": 8.0,
                },
            )
        self.assertIn("ρ_conv=", result["comment"])
        self.assertIn("±", result["comment"])
        self.assertIn("3 игр", result["comment"])
        self.assertNotIn("PrivatePlayerSurname", result["comment"])

    def test_equal_expected_goals_trigger_zero_inflated_draw(self):
        profile_a = self._profile("Home", [(1, 1)] * 3, [25.0] * 3)
        profile_b = self._profile("Away", [(1, 1)] * 3, [25.0] * 3)
        clash = {
            "attack_mult_a": 1.0, "attack_mult_b": 1.0,
            "clash_a": 0.0, "clash_b": 0.0,
            "reasons_a": [], "reasons_b": [],
        }
        with (
            patch.object(model, "compute_similarity_details", return_value=(0.0, None, None)),
            patch.object(model, "_compute_style_clash_bonus", return_value=clash),
        ):
            result = model.evaluate_positional_matrix(
                profile_a,
                profile_b,
                {"theta_att": 0.45, "theta_def": 0.35, "pi0": 0.05},
                city_name="Test City",
                up_ctx={
                    "city": "Test City", "weather_factor": 0.78,
                    "weather_note": "шторм", "rain_mm": 8.0,
                },
            )
        self.assertIn("НИЧЬЯ (Х)", result["sig"])
        self.assertIn("|Δλ|=", result["comment"])
        self.assertIn("ничья", result["comment"])


if __name__ == "__main__":
    unittest.main()
