"""Fetch public match coordinates and events and export the project CSV format."""

import csv
from datetime import datetime, timezone
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

try:
    import requests
except ImportError:
    requests = None


SOFASCORE_API = "https://api.sofascore.com/api/v1"
FOTMOB_API = "https://www.fotmob.com/api"
STATSBOMB_EVENTS_URL = (
    "https://raw.githubusercontent.com/statsbomb/open-data/master/data/events/"
)
CSV_COLUMNS = (
    "time_sec",
    "frame",
    "object_type",
    "team",
    "track_id",
    "position",
    "field_x",
    "field_y",
    "event",
    "player_name",
    "shirt_number",
)
POSITIONS = {"GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"}
REQUEST_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "football-tactics-analyzer/1.0",
}


class APIError(RuntimeError):
    """Raised when a public data endpoint cannot provide a usable response."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def _get_json(url, params=None):
    if requests is not None:
        try:
            response = requests.get(
                url, params=params, headers=REQUEST_HEADERS, timeout=20
            )
        except requests.RequestException as exc:
            raise APIError(f"Request failed for {url}: {exc}") from exc
        if response.status_code == 403:
            raise APIError(
                f"Access was denied by {urlparse(url).netloc} (HTTP 403).",
                status_code=403,
            )
        try:
            response.raise_for_status()
        except requests.RequestException as exc:
            raise APIError(f"Request failed for {url}: {exc}") from exc
        try:
            return response.json()
        except ValueError as exc:
            raise APIError(f"Endpoint returned invalid JSON: {url}") from exc

    if params:
        url = f"{url}?{urlencode(params)}"
    request = Request(url, headers=REQUEST_HEADERS)
    try:
        with urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code == 403:
            raise APIError(
                f"Access was denied by {urlparse(url).netloc} (HTTP 403).",
                status_code=403,
            ) from exc
        raise APIError(
            f"Request failed for {url}: HTTP {exc.code}",
            status_code=exc.code,
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise APIError(f"Request failed for {url}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise APIError(f"Endpoint returned invalid JSON: {url}") from exc


def _sofa_get(path, params=None):
    return _get_json(f"{SOFASCORE_API}{path}", params=params)


def _date_from_timestamp(value):
    try:
        return datetime.fromtimestamp(int(value), timezone.utc).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _team_key(value):
    return re.sub(r"[\W_]+", "", str(value).casefold(), flags=re.UNICODE)


def _same_team(left, right):
    return _team_key(left) == _team_key(right)


def _parse_input(user_input):
    raw = str(user_input).strip()
    if not raw:
        raise ValueError("Provide a Sofascore match URL or 'Home - Away DD.MM.YYYY'.")

    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        match = re.search(r"/(\d+)/?(?:[?#].*)?$", parsed.path + (
            "?" + parsed.query if parsed.query else ""
        ))
        hostname = (parsed.hostname or "").casefold()
        if not (
            hostname == "sofascore.com"
            or hostname.endswith(".sofascore.com")
        ) or not match:
            raise ValueError("The URL must be a Sofascore match link ending in a numeric ID.")
        return {"match_id": match.group(1)}

    match = re.fullmatch(r"\s*(.+?)\s+-\s+(.+?)\s+(\d{2}\.\d{2}\.\d{4})\s*", raw)
    if not match:
        raise ValueError("Use a Sofascore URL or 'Home - Away DD.MM.YYYY'.")
    try:
        target_date = datetime.strptime(match.group(3), "%d.%m.%Y").date()
    except ValueError as exc:
        raise ValueError(f"Invalid match date: {match.group(3)}") from exc
    return {
        "home": match.group(1).strip(),
        "away": match.group(2).strip(),
        "date": target_date,
    }


def _event_from_search_result(result):
    if not isinstance(result, dict):
        return None
    entity = result.get("entity", result)
    return entity if isinstance(entity, dict) else None


def _find_sofascore_match(home, away, target_date):
    payload = _sofa_get("/search/all", params={"q": f"{home} {away}"})
    for result in payload.get("results", []):
        event = _event_from_search_result(result)
        if not event or not event.get("id"):
            continue
        home_team = event.get("homeTeam") or {}
        away_team = event.get("awayTeam") or {}
        if not (
            _same_team(home_team.get("name", ""), home)
            and _same_team(away_team.get("name", ""), away)
        ):
            continue
        if _date_from_timestamp(event.get("startTimestamp")) == target_date:
            return str(event["id"])
    return None


def _find_fotmob_match(home, away, target_date):
    date_string = target_date.strftime("%Y%m%d")
    payload = _get_json(f"{FOTMOB_API}/matches", params={"date": date_string})
    for league in payload.get("leagues", []):
        for event in league.get("matches", []):
            home_team = event.get("home", {})
            away_team = event.get("away", {})
            if not (
                _same_team(home_team.get("name", ""), home)
                and _same_team(away_team.get("name", ""), away)
            ):
                continue
            if event.get("id"):
                return str(event["id"])
    return None


def _as_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _coordinates(value):
    if not isinstance(value, dict):
        return None
    x = _as_number(value.get("x"))
    y = _as_number(value.get("y"))
    if x is None or y is None:
        return None
    return x, y


def _field_coordinates(coordinates):
    x, y = coordinates
    if not (0 <= x <= 100 and 0 <= y <= 100):
        return None
    return round(x * 1.05, 3), round(y * 0.68, 3)


def _position_for(player, coordinates, is_home):
    raw_position = str(
        player.get("position")
        or player.get("positionName")
        or player.get("role")
        or ""
    ).strip().upper()
    aliases = {
        "G": "GK",
        "GOALKEEPER": "GK",
        "D": "CB",
        "DEFENDER": "CB",
        "M": "CM",
        "MIDFIELDER": "CM",
        "F": "ST",
        "FORWARD": "ST",
        "ATTACKER": "ST",
        "LWB": "LB",
        "RWB": "RB",
    }
    if raw_position in POSITIONS:
        return raw_position
    if raw_position in aliases:
        return aliases[raw_position]

    if coordinates is None:
        return "CM"
    x, y = coordinates
    lateral = "L" if y < 34 else "R" if y > 66 else "C"
    own_half = x < 50 if is_home else x > 50
    if own_half:
        return {"L": "LB", "R": "RB", "C": "CB"}[lateral]
    return {"L": "LW", "R": "RW", "C": "ST"}[lateral]


def _player_fields(entry):
    player = entry.get("player") or entry
    return {
        "id": str(player.get("id") or entry.get("id") or ""),
        "name": player.get("name") or player.get("shortName") or "Unknown",
        "shirt_number": player.get("shirtNumber") or player.get("jerseyNumber") or "",
        "position_data": player,
        "average": _coordinates({
            "x": entry.get("averageX"),
            "y": entry.get("averageY"),
        }),
    }


def _team_entries(payload, team_key):
    value = payload.get(team_key, [])
    if isinstance(value, dict):
        return value.get("players", [])
    return value if isinstance(value, list) else []


def _sofascore_rows(match_id):
    event_payload = _sofa_get(f"/event/{match_id}")
    event = event_payload.get("event", event_payload)
    teams = (
        ("home", "Team_A", event.get("homeTeam") or {}, True),
        ("away", "Team_B", event.get("awayTeam") or {}, False),
    )
    average_payload = _sofa_get(f"/event/{match_id}/average-positions")
    shots_payload = _sofa_get(f"/event/{match_id}/shotmap")

    players = {}
    summary = []
    rows = []
    frame = 0
    for side, team_name, team, is_home in teams:
        team_id = str(team.get("id") or "")
        for entry in _team_entries(average_payload, side):
            player = _player_fields(entry)
            if not player["id"]:
                continue
            position = _position_for(
                player["position_data"], player["average"], is_home
            )
            player.update(
                team=team_name,
                team_id=team_id,
                position=position,
                is_home=is_home,
            )
            players[player["id"]] = player
            if player["average"] is not None:
                field_point = _field_coordinates(player["average"])
                if field_point:
                    summary.append({
                        "team": team_name,
                        "player_name": player["name"],
                        "shirt_number": player["shirt_number"],
                        "position": position,
                        "field_x": field_point[0],
                        "field_y": field_point[1],
                        "points_count": entry.get("pointsCount", ""),
                    })

    heatmap_count = 0
    for player_id, player in players.items():
        try:
            heatmap = _sofa_get(
                f"/event/{match_id}/player/{player_id}/heatmap"
            ).get("heatmap", [])
        except APIError as exc:
            if exc.status_code != 404:
                raise
            heatmap = []
        valid_points = 0
        for point in heatmap:
            coordinates = _coordinates(point)
            field_point = _field_coordinates(coordinates) if coordinates else None
            if field_point is None:
                continue
            frame += 1
            valid_points += 1
            heatmap_count += 1
            rows.append({
                "time_sec": 0,
                "frame": frame,
                "object_type": "player",
                "team": player["team"],
                "track_id": player_id,
                "position": player["position"],
                "field_x": field_point[0],
                "field_y": field_point[1],
                "event": "",
                "player_name": player["name"],
                "shirt_number": player["shirt_number"],
            })
        if not valid_points and player["average"] is not None:
            field_point = _field_coordinates(player["average"])
            if field_point:
                frame += 1
                rows.append({
                    "time_sec": 0,
                    "frame": frame,
                    "object_type": "player",
                    "team": player["team"],
                    "track_id": player_id,
                    "position": player["position"],
                    "field_x": field_point[0],
                    "field_y": field_point[1],
                    "event": "",
                    "player_name": player["name"],
                    "shirt_number": player["shirt_number"],
                })

    shotmap = shots_payload.get("shotmap", [])
    if isinstance(shotmap, dict):
        shotmap = shotmap.get("shots", [])
    for shot in shotmap:
        player_data = shot.get("player") or {}
        player_id = str(player_data.get("id") or "")
        player = players.get(player_id, {})
        coordinates = (
            _coordinates(shot.get("playerCoordinates"))
            or _coordinates(shot.get("coordinates"))
        )
        field_point = _field_coordinates(coordinates) if coordinates else None
        if not field_point:
            continue
        is_home = shot.get("isHome")
        team_name = player.get(
            "team", "Team_A" if is_home is True else "Team_B" if is_home is False else ""
        )
        seconds = _as_number(shot.get("timeSeconds"))
        if seconds is None:
            seconds = (_as_number(shot.get("time")) or 0) * 60
        frame += 1
        rows.append({
            "time_sec": int(seconds),
            "frame": frame,
            "object_type": "event",
            "team": team_name,
            "track_id": player_id,
            "position": player.get("position", ""),
            "field_x": field_point[0],
            "field_y": field_point[1],
            "event": shot.get("shotType") or shot.get("situation") or "shot",
            "player_name": player_data.get("name") or player.get("name", ""),
            "shirt_number": player.get("shirt_number", ""),
        })

    return rows, summary, {
        "match_id": str(match_id),
        "home_team": (event.get("homeTeam") or {}).get("name", "Team_A"),
        "away_team": (event.get("awayTeam") or {}).get("name", "Team_B"),
        "heatmap_points": heatmap_count,
    }


def _fotmob_rows(match_id):
    details = _get_json(
        f"{FOTMOB_API}/matchDetails", params={"matchId": match_id}
    )
    content = details.get("content") or details
    shotmap = content.get("shotmap") or details.get("shotmap") or {}
    shots = shotmap.get("shots", []) if isinstance(shotmap, dict) else shotmap
    rows = []
    for frame, shot in enumerate(shots, start=1):
        coordinates = _coordinates(
            shot.get("playerCoordinates") or shot.get("coordinates") or shot
        )
        field_point = _field_coordinates(coordinates) if coordinates else None
        if not field_point:
            continue
        is_home = shot.get("isHome")
        rows.append({
            "time_sec": int((_as_number(shot.get("min")) or 0) * 60
                            + (_as_number(shot.get("minAdded")) or 0) * 60),
            "frame": frame,
            "object_type": "event",
            "team": "Team_A" if is_home is True else "Team_B" if is_home is False else "",
            "track_id": str(shot.get("playerId") or ""),
            "position": "",
            "field_x": field_point[0],
            "field_y": field_point[1],
            "event": shot.get("shotType") or shot.get("eventType") or "shot",
            "player_name": shot.get("playerName") or "",
            "shirt_number": shot.get("shirtNumber") or "",
        })
    return rows, [], {
        "match_id": str(match_id),
        "home_team": "",
        "away_team": "",
        "heatmap_points": 0,
    }


def _write_outputs(rows, summary):
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise RuntimeError(
            "Writing positions_summary.xlsx requires openpyxl (pip install openpyxl)."
        ) from exc

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title="Positions")
    columns = (
        "team",
        "player_name",
        "shirt_number",
        "position",
        "field_x",
        "field_y",
        "points_count",
    )
    sheet.append(columns)
    for item in summary:
        sheet.append([item.get(column, "") for column in columns])

    with open("match_tracking.csv", "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=CSV_COLUMNS, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
    workbook.save("positions_summary.xlsx")


def fetch_match_data(user_input):
    """Fetch a match and write match_tracking.csv and positions_summary.xlsx."""
    parsed = _parse_input(user_input)
    source = "Sofascore"

    if "match_id" in parsed:
        match_id = parsed["match_id"]
        rows, summary, metadata = _sofascore_rows(match_id)
    else:
        try:
            match_id = _find_sofascore_match(
                parsed["home"], parsed["away"], parsed["date"]
            )
            if not match_id:
                raise APIError("No exact Sofascore match was found for that date.")
            rows, summary, metadata = _sofascore_rows(match_id)
        except APIError as sofa_error:
            source = "FotMob"
            try:
                match_id = _find_fotmob_match(
                    parsed["home"], parsed["away"], parsed["date"]
                )
                if not match_id:
                    raise APIError("No exact FotMob match was found for that date.")
                rows, summary, metadata = _fotmob_rows(match_id)
            except APIError as fotmob_error:
                raise APIError(
                    f"Sofascore failed ({sofa_error}); FotMob fallback failed "
                    f"({fotmob_error})."
                ) from fotmob_error

    _write_outputs(rows, summary)
    metadata.update({
        "source": source,
        "rows": len(rows),
        "summary_rows": len(summary),
        "csv": "match_tracking.csv",
        "xlsx": "positions_summary.xlsx",
    })
    if source == "FotMob":
        metadata["note"] = (
            "FotMob fallback exports available shot events; it does not provide "
            "Sofascore player heatmaps or average positions."
        )
    return metadata


def load_statsbomb_match(match_id):
    """Load one match's open event JSON from the official StatsBomb repository."""
    value = str(match_id).strip()
    if not re.fullmatch(r"\d+", value):
        raise ValueError("StatsBomb match_id must contain only digits.")
    return _get_json(f"{STATSBOMB_EVENTS_URL}{value}.json")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Export public match heatmap and shot data for comparator.py."
    )
    parser.add_argument(
        "match",
        help="Sofascore match URL or 'Home - Away DD.MM.YYYY'",
    )
    args = parser.parse_args()
    result = fetch_match_data(args.match)
    print(
        f"{result['source']}: {result['rows']} rows; "
        f"saved {result['csv']} and {result['xlsx']}"
    )
