import unittest
from unittest.mock import patch

import api_fetcher


class FakeResponse:
    def __init__(self, payload, url):
        self.payload = payload
        self.url = url
        self.status_code = 200
        self.content = b"{}"
        self.text = ""

    def json(self):
        return self.payload


class ESPNFetcherTests(unittest.TestCase):
    def test_world_team_aliases_and_root_matching(self):
        for actual, expected in (
            ("Hamburg", "Hamburger"),
            ("1. FC Cologne", "1 Fc Koln"),
            ("SE Palmeiras", "Palmeiras"),
            ("SV Elversberg", "Elversberg"),
            ("Yokohama F. Marinos", "Yokohama"),
            ("Al-Hilal", "Al Hilal"),
        ):
            with self.subTest(actual=actual, expected=expected):
                self.assertTrue(api_fetcher._espn_team_matches(actual, expected))
        for raw, expected in (
            ("Koln", "cologne"),
            ("Nurnberg", "nuremberg"),
            ("Munchen", "munich"),
            ("Wien", "vienna"),
            ("Praha", "prague"),
            ("Moskva", "moscow"),
            ("Kobenhavn", "copenhagen"),
            ("Goteborg", "gothenburg"),
            ("Beograd", "belgrade"),
            ("Hamburger", "hamburg"),
            ("B Monchengladbach", "borussia monchengladbach"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(api_fetcher.resolve_team_name(raw), expected)

    def test_starters_without_explicit_flags_keep_first_eleven_and_skip_subs(self):
        roster = [{
            "team": {"id": "1", "displayName": "Arsenal"},
            "homeAway": "home",
            "roster": [
                {
                    "starter": False,
                    "sub": "true" if index == 6 else "false",
                    "athlete": {"id": str(index), "displayName": f"Player {index}"},
                }
                for index in range(1, 13)
            ],
        }]

        players = api_fetcher._espn_starters(
            roster, "1", "Arsenal", "home"
        )

        self.assertEqual(len(players), 11)
        self.assertEqual(
            [player["player"]["id"] for player in players],
            [str(index) for index in (1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12)],
        )

    def test_cup_match_accepts_five_players_and_youth_opponent(self):
        event = {
            "id": "76543",
            "date": "2026-12-16T19:00Z",
            "status": {"type": {"completed": True, "state": "post"}},
            "league": {"slug": "eng.fa"},
            "competitions": [{
                "competitors": [
                    {
                        "homeAway": "home",
                        "team": {"id": "1", "displayName": "Arsenal"},
                    },
                    {
                        "homeAway": "away",
                        "team": {"id": "2", "displayName": "Liverpool U19"},
                    },
                ],
            }],
        }
        summary = {
            "header": {
                "competitions": [{
                    "competitors": [
                        {
                            "homeAway": "home",
                            "score": "2",
                            "team": {"id": "1", "displayName": "Arsenal"},
                        },
                        {
                            "homeAway": "away",
                            "score": "1",
                            "team": {"id": "2", "displayName": "Liverpool U19"},
                        },
                    ],
                }],
            },
            "rosters": [{
                "team": {"id": "1", "displayName": "Arsenal"},
                "homeAway": "home",
                "roster": [
                    {
                        "starter": False,
                        "athlete": {
                            "id": str(index),
                            "displayName": f"Player {index}",
                            "position": {"abbreviation": "CM"},
                        },
                        "stats": [
                            {"name": "totalShots", "value": 1},
                            {"name": "totalPasses", "value": 10},
                        ],
                    }
                    for index in range(1, 6)
                ],
            }],
        }
        cache_before = dict(api_fetcher.ESPN_DAY_CACHE)
        try:
            api_fetcher.ESPN_DAY_CACHE.clear()
            with patch.object(
                api_fetcher,
                "_espn_get_json",
                side_effect=lambda url, params=None: (
                    summary
                    if url.endswith("/summary")
                    else {"events": [event]}
                    if url.endswith("/eng.fa/scoreboard")
                    else {"events": []}
                ),
            ):
                frame, _, source = api_fetcher.fetch_level_espn(
                    "Arsenal", "Liverpool", "16.12.2026"
                )
            self.assertEqual(source, "API 2 (ESPN)")
            self.assertEqual(int(frame["goals_for"].iloc[0]), 2)
            self.assertEqual(float(frame["passes"].iloc[0]), 50.0)
            self.assertEqual(int(frame["is_match_lineup"].iloc[0]), 1)
            self.assertEqual(
                frame.loc[frame["player_key"] != "", "player_key"].nunique(), 5
            )
        finally:
            api_fetcher.ESPN_DAY_CACHE.clear()
            api_fetcher.ESPN_DAY_CACHE.update(cache_before)

    def test_squad_filter_and_fuzzy_opponent_roots(self):
        for squad in (
            "Club W", "Women FC", "Feminino", "Femenino", "Femminile",
            "Frauen", "Team U17", "Team U-17", "Team U18", "Team U19", "Team U20",
            "Team U21", "Team U23", "Club B", "Club II", "Club 2",
            "Club Reserves",
        ):
            with self.subTest(squad=squad):
                self.assertTrue(api_fetcher.is_bad_squad(squad))
        for actual, expected in (
            ("Ajax", "Ajax"),
            ("Inter d'Escaldes", "d'Escaldes"),
            ("Ajax Amsterdam", "Ajax Amsterdam"),
            ("Bodo/Glimt", "Bodo/Glimt"),
            ("Union St. Gilloise", "St. Gilloise"),
        ):
            with self.subTest(actual=actual, expected=expected):
                self.assertTrue(api_fetcher._opponent_name_matches(actual, expected))

    def test_fetches_real_stats_and_starting_lineup(self):
        scoreboard = {
            "events": [{
                "id": "12345",
                "date": "2026-12-16T19:00Z",
                "status": {"type": {"completed": True, "state": "post"}},
                "league": {"slug": "eng.1"},
                "competitions": [{
                    "competitors": [
                        {
                            "homeAway": "home",
                            "team": {"id": "1", "displayName": "Arsenal"},
                        },
                        {
                            "homeAway": "away",
                            "team": {"id": "2", "displayName": "Liverpool"},
                        },
                    ],
                }],
            }],
        }
        summary = {
            "header": {
                "competitions": [{
                    "competitors": [
                        {
                            "homeAway": "home",
                            "score": "2",
                            "team": {"id": "1", "displayName": "Arsenal"},
                        },
                        {
                            "homeAway": "away",
                            "score": "1",
                            "team": {"id": "2", "displayName": "Liverpool"},
                        },
                    ],
                }],
            },
            "boxscore": {
                "teams": [{
                    "team": {"id": "1", "displayName": "Arsenal"},
                    "statistics": [
                        {"name": "possessionPct", "displayValue": "61%"},
                        {"name": "totalShots", "displayValue": "14"},
                        {"name": "totalPasses", "displayValue": "520"},
                        {"name": "wonCorners", "displayValue": "7"},
                    ],
                }],
            },
            "rosters": [{
                "team": {"id": "1", "displayName": "Arsenal"},
                "homeAway": "home",
                "roster": [
                    {
                        "starter": True,
                        "athlete": {
                            "id": str(index),
                            "displayName": f"Player {index}",
                            "jersey": str(index),
                            "position": {"abbreviation": "GK" if index == 1 else "D"},
                        },
                        "stats": [{"name": "totalShots", "displayValue": "1"}],
                    }
                    for index in range(1, 9)
                ],
            }],
        }

        def fake_get(url, params=None, timeout=None):
            payload = summary if url.endswith("/summary") else scoreboard
            return FakeResponse(payload, url)

        cache_before = dict(api_fetcher.ESPN_DAY_CACHE)
        try:
            api_fetcher.ESPN_DAY_CACHE.clear()
            with patch.object(api_fetcher.requests, "get", side_effect=fake_get) as get:
                frame, match_date, source = api_fetcher.fetch_level_espn(
                    "Arsenal", "Liverpool", "16.12.2026"
                )
            self.assertEqual(source, "API 2 (ESPN)")
            self.assertEqual(match_date, "16.12.2026")
            self.assertEqual(int(frame["goals_for"].iloc[0]), 2)
            self.assertEqual(int(frame["goals_against"].iloc[0]), 1)
            self.assertEqual(float(frame["possession"].iloc[0]), 61.0)
            self.assertEqual(float(frame["passes"].iloc[0]), 520.0)
            self.assertEqual(int(frame["is_match_lineup"].iloc[0]), 1)
            self.assertEqual(get.call_count, 4)
            self.assertTrue(get.call_args_list[0].args[0].endswith("/scoreboard"))
            self.assertEqual(get.call_args_list[0].kwargs["params"]["dates"], "20261216")
            self.assertIn("/eng.1/summary", get.call_args_list[3].args[0])
            self.assertEqual(get.call_args_list[3].kwargs["params"]["event"], "12345")
            self.assertIn("all_20261216", api_fetcher.ESPN_DAY_CACHE)
        finally:
            api_fetcher.ESPN_DAY_CACHE.clear()
            api_fetcher.ESPN_DAY_CACHE.update(cache_before)

    def test_empty_raw_response_does_not_replace_diagnostic(self):
        previous = api_fetcher._LAST_RAW_RESPONSE
        try:
            api_fetcher._LAST_RAW_RESPONSE = {
                "url": "https://example.test/last",
                "status_code": 500,
                "body": {"error": "server error"},
            }
            api_fetcher._record_raw_error("https://example.test/empty", {})
            self.assertEqual(
                api_fetcher._LAST_RAW_RESPONSE["url"],
                "https://example.test/last",
            )
        finally:
            api_fetcher._LAST_RAW_RESPONSE = previous

    def test_api_football_rejects_score_only_match(self):
        responses = {
            "/teams": {
                "response": {
                    "items": [{"tid": "1", "tname": "Arsenal", "fullname": "Arsenal"}],
                },
            },
            "/team/1/matches": {
                "response": {
                    "items": [{
                        "mid": "12345",
                        "status": "2",
                        "datestart": "2026-12-16",
                        "teams": {
                            "home": {"tid": "1", "name": "Arsenal"},
                            "away": {"tid": "2", "name": "Liverpool"},
                        },
                        "result": {"home": "4", "away": "0"},
                    }],
                },
            },
            "/matches/12345/statistics": {"response": {"items": []}},
            "/matches/12345/lineups": {"response": {"lineups": []}},
        }

        def fake_get(url, *args, **kwargs):
            payload = next(
                (value for path, value in responses.items() if path in url), {}
            )
            return FakeResponse(payload, url)

        old_team_ids = dict(api_fetcher.TEAM_ID_CACHE)
        old_matches = dict(api_fetcher.TEAM_MATCHES_CACHE)
        try:
            api_fetcher.TEAM_ID_CACHE.clear()
            api_fetcher.TEAM_MATCHES_CACHE.clear()
            with (
                patch.object(api_fetcher, "_get_api2", side_effect=fake_get),
                patch.object(api_fetcher, "_save_json_dict"),
                patch.object(api_fetcher, "_save_team_matches_cache"),
            ):
                frame, _, _ = api_fetcher.fetch_level_2_apifootball186(
                    "Arsenal", "Liverpool", "16.12.2026"
                )
            self.assertIsNone(frame)
        finally:
            api_fetcher.TEAM_ID_CACHE.clear()
            api_fetcher.TEAM_ID_CACHE.update(old_team_ids)
            api_fetcher.TEAM_MATCHES_CACHE.clear()
            api_fetcher.TEAM_MATCHES_CACHE.update(old_matches)

    def test_unreadable_local_cache_falls_through_all_api_levels(self):
        calls = []

        def no_match(level):
            calls.append(level)
            return None, "16.12.2026", f"{level} unavailable"

        with (
            patch.object(api_fetcher, "cleanup_match_cache"),
            patch.object(api_fetcher, "extract_upcoming_context", return_value={}),
            patch.object(api_fetcher, "find_in_cache", return_value="broken.csv"),
            patch.object(api_fetcher.pd, "read_csv", side_effect=ValueError("bad csv")),
            patch.object(
                api_fetcher, "fetch_level_1_sofascore",
                side_effect=lambda *_: no_match("sofascore"),
            ),
            patch.object(
                api_fetcher, "fetch_level_espn",
                side_effect=lambda *_: no_match("espn"),
            ),
            patch.object(
                api_fetcher, "fetch_level_2_apifootball186",
                side_effect=lambda *_: no_match("football186"),
            ),
            patch.object(api_fetcher, "_save_last_raw_error"),
        ):
            api_fetcher.fetch_all_matches_for_gui([{
                "slot_id": "home",
                "match_idx": 1,
                "team": "Arsenal",
                "opponent": "Liverpool",
                "date": "16.12.2026",
            }])
        self.assertEqual(calls, ["sofascore", "espn", "football186"])


if __name__ == "__main__":
    unittest.main()
