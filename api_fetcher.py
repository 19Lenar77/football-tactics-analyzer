from datetime import datetime, timedelta
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
import numpy as np
import pandas as pd
import requests


def _load_json_dict(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def _get_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = _get_base_dir()
CACHE_DIR = os.path.join(BASE_DIR, "match_cache")
os.makedirs(CACHE_DIR, exist_ok=True)

KEYS_FILE = os.path.join(BASE_DIR, "api_keys.json")
TEAM_ID_FILE = os.path.join(CACHE_DIR, "_team_ids.json")
CITY_CACHE_FILE = os.path.join(CACHE_DIR, "_team_cities.json")
TEAM_MATCHES_FILE = os.path.join(CACHE_DIR, "_team_matches_cache.json")
API_QUOTA_LOCK_FILE = os.path.join(CACHE_DIR, "_api_quota_lock.json")

_DEFAULT_KEYS = {
    "rapidapi_keys": [],
}


def load_api_keys():
    if not os.path.exists(KEYS_FILE):
        try:
            with open(KEYS_FILE, "w", encoding="utf-8") as f:
                json.dump(_DEFAULT_KEYS, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return list(_DEFAULT_KEYS["rapidapi_keys"])
    try:
        with open(KEYS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        r_keys = [str(k).strip() for k in (data.get("rapidapi_keys") or []) if str(k).strip()]
        if not r_keys:
            r_keys = list(_DEFAULT_KEYS["rapidapi_keys"])
        return r_keys
    except Exception:
        return list(_DEFAULT_KEYS["rapidapi_keys"])


RAPIDAPI_KEYS = load_api_keys()
CURRENT_KEY_IDX = 0
API_1_EXHAUSTED = False
API_2_EXHAUSTED = False

HOST_1 = "sofascore.p." + "rapidapi.com"
HOST_2 = "api-football186.p." + "rapidapi.com"

_TEAM_MATCHES_CACHE_TTL = 12 * 60 * 60


def _load_team_matches_cache():
    saved = _load_json_dict(TEAM_MATCHES_FILE)
    try:
        cache_age = time.time() - float(saved.get("ts", 0) or 0)
    except (TypeError, ValueError):
        return {}
    if cache_age > _TEAM_MATCHES_CACHE_TTL:
        return {}
    data = saved.get("data", {})
    return data if isinstance(data, dict) else {}


TEAM_MATCHES_CACHE = _load_team_matches_cache()
WEATHER_DAY_CACHE = {}
ESPN_DAY_CACHE = {}
_LAST_API2_TS = 0.0
_LAST_RAW_RESPONSE = None


def _save_json_dict(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _save_last_raw_error():
    if _LAST_RAW_RESPONSE is not None:
        _save_json_dict(os.path.join(CACHE_DIR, "_last_raw_error.json"), _LAST_RAW_RESPONSE)


def _record_raw_error(url, payload, status_code=200):
    global _LAST_RAW_RESPONSE
    if payload is None or payload == {} or payload == [] or payload == "":
        return
    _LAST_RAW_RESPONSE = {
        "url": url,
        "status_code": status_code,
        "body": payload,
    }


def _save_team_matches_cache():
    _save_json_dict(TEAM_MATCHES_FILE, {"ts": time.time(), "data": TEAM_MATCHES_CACHE})


def _today_quota_locks():
    today = datetime.now().strftime("%Y-%m-%d")
    saved = _load_json_dict(API_QUOTA_LOCK_FILE)
    if saved.get("date") != today:
        saved = {"date": today, "locked": []}
        _save_json_dict(API_QUOTA_LOCK_FILE, saved)
    locks = saved.get("locked", [])
    return today, locks if isinstance(locks, list) else []


def _quota_pair(host, key):
    return {"host": str(host or ""), "key_suffix": str(key or "")[-6:]}


def _quota_is_locked(host, key):
    pair = _quota_pair(host, key)
    _, locks = _today_quota_locks()
    return pair in locks


def _lock_quota(host, key):
    today, locks = _today_quota_locks()
    pair = _quota_pair(host, key)
    if pair not in locks:
        locks.append(pair)
    _save_json_dict(API_QUOTA_LOCK_FILE, {"date": today, "locked": locks})


class _QuotaBlockedResponse:
    status_code = 429
    content = b""

    @staticmethod
    def json():
        return {}


def _quota_aware_get(url, headers=None, **kwargs):
    global _LAST_RAW_RESPONSE
    headers = headers if headers is not None else {}
    host = headers.get("x-rapidapi-host") or urllib.parse.urlparse(url).hostname or ""
    key_header = "x-rapidapi-key"
    key = headers.get(key_header, "")
    if host in (HOST_1, HOST_2):
        key_pool = RAPIDAPI_KEYS
    else:
        key_pool = [key] if key else []

    candidates = list(dict.fromkeys([key] + [candidate for candidate in key_pool if candidate != key]))
    last_blocked = False
    for candidate in candidates:
        if not candidate or _quota_is_locked(host, candidate):
            continue
        request_headers = dict(headers)
        request_headers[key_header] = candidate
        try:
            response = requests.get(url, headers=request_headers, **kwargs)
        except Exception as error:
            _record_raw_error(url, {"error": str(error)}, 0)
            raise
        try:
            payload = response.json() if response.content else {}
        except (ValueError, AttributeError):
            payload = getattr(response, "text", "")
        if response.status_code != 200:
            _record_raw_error(
                getattr(response, "url", url),
                payload or {"error": f"HTTP {response.status_code}"},
                response.status_code,
            )
        limited = response.status_code in (403, 429) or _api_response_is_limited(payload)
        if limited:
            _lock_quota(host, candidate)
            last_blocked = True
            continue
        headers[key_header] = candidate
        return response
    return _QuotaBlockedResponse() if last_blocked or candidates else None


TEAM_ID_CACHE = _load_json_dict(TEAM_ID_FILE)
TEAM_CITY_CACHE = _load_json_dict(CITY_CACHE_FILE)
_today_quota_locks()


def cleanup_match_cache(max_age_days=75, max_total_mb=50.0):
    """Удаляет устаревшие матчи (>75 дней) и удерживает объём кэша в пределах 50 МБ."""
    if not os.path.exists(CACHE_DIR):
        return 0
    now_dt = datetime.now()
    cutoff_dt = now_dt - timedelta(days=max_age_days)
    removed = 0
    files_info = []

    for fname in os.listdir(CACHE_DIR):
        if not fname.endswith(".csv"):
            continue
        fpath = os.path.join(CACHE_DIR, fname)
        try:
            st = os.stat(fpath)
            mtime_dt = datetime.fromtimestamp(st.st_mtime)
            m_dt = re.search(r"(\d{2}-\d{2}-20\d{2})", fname)
            match_dt = datetime.strptime(m_dt.group(1), "%d-%m-%Y") if m_dt else mtime_dt
            if match_dt < cutoff_dt or mtime_dt < cutoff_dt:
                os.remove(fpath)
                removed += 1
            else:
                files_info.append((st.st_atime, st.st_size, fpath))
        except Exception:
            continue

    total_bytes = sum(x[1] for x in files_info)
    limit_bytes = int(max_total_mb * 1024 * 1024)
    if total_bytes > limit_bytes:
        files_info.sort(key=lambda x: x[0])
        for _, fsize, fpath in files_info:
            if total_bytes <= limit_bytes:
                break
            try:
                os.remove(fpath)
                total_bytes -= fsize
                removed += 1
            except Exception:
                continue
    return removed


def clear_all_cache():
    """Удаляет матчевые и API-кэши, сохраняя справочник городов."""
    global API_1_EXHAUSTED, API_2_EXHAUSTED, CURRENT_KEY_IDX, _LAST_API2_TS
    removed = 0
    if os.path.exists(CACHE_DIR):
        for fname in os.listdir(CACHE_DIR):
            if fname.endswith(".csv") or fname in (
                "_team_ids.json", "_team_matches_cache.json", "_api_quota_lock.json"
            ):
                os.remove(os.path.join(CACHE_DIR, fname))
                removed += 1
    TEAM_ID_CACHE.clear()
    TEAM_MATCHES_CACHE.clear()
    ESPN_DAY_CACHE.clear()
    WEATHER_DAY_CACHE.clear()
    API_1_EXHAUSTED = False
    API_2_EXHAUSTED = False
    CURRENT_KEY_IDX = 0
    _LAST_API2_TS = 0.0
    return removed
POS_MAP = {
    "G": "GK", "GK": "GK", "GOALKEEPER": "GK",
    "D": "CB", "DF": "CB", "DEFENDER": "CB", "DEFENCE": "CB",
    "DL": "LB", "LB": "LB", "LWB": "LB", "LEFT-BACK": "LB", "LEFT BACK": "LB",
    "DR": "RB", "RB": "RB", "RWB": "RB", "RIGHT-BACK": "RB", "RIGHT BACK": "RB",
    "DC": "CB", "CB": "CB", "CENTRE-BACK": "CB", "CENTER-BACK": "CB",
    "M": "CM", "MF": "CM", "MIDFIELDER": "CM", "MIDFIELD": "CM",
    "ML": "LM", "LM": "LM", "LEFT MIDFIELD": "LM",
    "MR": "RM", "RM": "RM", "RIGHT MIDFIELD": "RM",
    "MC": "CM", "CM": "CM", "DM": "CM", "CDM": "CM", "AM": "CM", "CAM": "CM",
    "CENTRAL MIDFIELD": "CM", "DEFENSIVE MIDFIELD": "CM", "ATTACKING MIDFIELD": "CM",
    "AML": "LW", "LW": "LW", "LEFT WINGER": "LW",
    "AMR": "RW", "RW": "RW", "RIGHT WINGER": "RW",
    "F": "ST", "FW": "ST", "ST": "ST", "CF": "ST",
    "FORWARD": "ST", "ATTACKER": "ST", "OFFENCE": "ST", "CENTRE-FORWARD": "ST", "CENTER-FORWARD": "ST",
}

RAW_ALIASES = {
    "tottenham": "tottenham hotspur",
    "spurs": "tottenham hotspur",
    "man utd": "manchester united",
    "manchester utd": "manchester united",
    "man city": "manchester city",
    "nottingham": "nottingham forest",
    "nottm forest": "nottingham forest",
    "wolves": "wolverhampton wanderers",
    "wolverhampton": "wolverhampton wanderers",
    "west ham": "west ham united",
    "brighton": "brighton hove albion",
    "newcastle": "newcastle united",
    "newcastle utd": "newcastle united",
    "leicester": "leicester city",
    "leeds": "leeds united",
    "sheffield utd": "sheffield united",
    "sheffield wed": "sheffield wednesday",
    "ipswich": "ipswich town",
    "luton": "luton town",
    "norwich": "norwich city",
    "coventry": "coventry city",
    "hull": "hull city",
    "stoke": "stoke city",
    "swansea": "swansea city",
    "cardiff": "cardiff city",
    "west brom": "west bromwich albion",
    "qpr": "queens park rangers",
    "blackburn": "blackburn rovers",
    "bolton": "bolton wanderers",
    "bournemouth": "afc bournemouth",
    "psg": "paris saint germain",
    "inter": "inter milan",
    "ac milan": "milan",
    "atletico": "atletico madrid",
    "athletic bilbao": "athletic club",
    "sporting": "sporting cp",
    "al ahli": "al ahly",
    "adelaide utd": "adelaide united",
    "central coast": "central coast mariners",
    "western sydney": "western sydney wanderers",
}


def norm_team(s):
    s = str(s).lower().replace("ö", "o").replace("ü", "u").replace("ä", "a").replace("ß", "ss")
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    return "".join(c for c in s if c.isalnum() or c == " ").strip()


TEAM_ALIASES = {norm_team(k): norm_team(v) for k, v in RAW_ALIASES.items()}


def resolve_team_name(raw_name):
    base = norm_team(raw_name)
    if base in TEAM_ALIASES:
        return TEAM_ALIASES[base]
    expanded = re.sub(r"\butd\b", "united", base)
    expanded = re.sub(r"\bst\b", "saint", expanded)
    expanded = re.sub(r"\batl\b", "atletico", expanded)
    expanded = re.sub(r"\bdep\b", "deportivo", expanded)
    expanded = re.sub(r"\bb monchengladbach\b", "borussia monchengladbach", expanded)
    expanded = re.sub(r"\balhilal\b", "al hilal", expanded)
    exonyms = {
        "koln": "cologne",
        "nurnberg": "nuremberg",
        "munchen": "munich",
        "wien": "vienna",
        "praha": "prague",
        "moskva": "moscow",
        "kobenhavn": "copenhagen",
        "goteborg": "gothenburg",
        "beograd": "belgrade",
        "hamburger": "hamburg",
    }
    expanded = " ".join(exonyms.get(word, word) for word in expanded.split())
    return TEAM_ALIASES.get(expanded, expanded)


def get_core_words(clean_name):
    stop = {
        "fc", "cf", "sc", "ac", "afc", "fk", "sk", "bk", "if",
        "united", "city", "town", "rovers", "wanderers", "athletic",
        "sporting", "real", "club", "hotspur", "albion", "hove",
        "de", "la", "el", "al",
    }
    words = [w for w in clean_name.split() if len(w) > 2 and w not in stop]
    return words if words else [w for w in clean_name.split() if len(w) > 2]


def is_bad_squad(name_str):
    normalized_name = norm_team(name_str)
    tokens = normalized_name.split()
    bad_tokens = {
        "w", "women", "womens", "feminino", "femenino", "femminile", "frauen",
        "u17", "u18", "u19", "u20", "u21", "u23", "b", "ii", "2", "reserves",
    }
    return bool(
        any(token in bad_tokens for token in tokens)
        or re.search(r"\bu\s?(?:17|18|19|20|21|23)\b", normalized_name)
    )


def _opponent_name_matches(actual_name, expected_name):
    return _team_name_matches(actual_name, expected_name)


def _team_name_matches(actual_name, expected_name):
    actual = resolve_team_name(actual_name)
    expected = resolve_team_name(expected_name)
    actual_words = actual.split()
    expected_words = get_core_words(expected)
    return bool(
        actual_words
        and expected_words
        and all(
            any(
                word == actual_word
                or (
                    len(word) >= 5
                    and (
                        actual_word.startswith(word[:5])
                        or (
                            len(actual_word) >= 5
                            and word.startswith(actual_word[:5])
                        )
                    )
                )
                for actual_word in actual_words
            )
            for word in expected_words
        )
    )


def extract_birth_year(p_item, pi):
    for src in (pi, p_item):
        if not isinstance(src, dict):
            continue
        ts = src.get("dateOfBirthTimestamp")
        if ts is not None and str(ts).lstrip("-").isdigit():
            try:
                yr = datetime.utcfromtimestamp(int(ts)).year
                if 1970 <= yr <= 2012:
                    return str(yr)
            except Exception:
                pass
        dob = str(src.get("dateOfBirth") or src.get("birth_date") or src.get("dob") or "").strip()
        if len(dob) >= 4 and dob[:4].isdigit():
            yr = int(dob[:4])
            if 1970 <= yr <= 2012:
                return str(yr)
        age = src.get("age")
        if age is not None and str(age).isdigit():
            yr = datetime.utcnow().year - int(age)
            if 1970 <= yr <= 2012:
                return str(yr)
    return ""


def make_player_key(raw_name, jersey="", pos_short="", birth_year=""):
    """Кросс-API ключ игрока: фамилия_инициал_номер_позиция[_год]."""
    clean_n = norm_team(raw_name)
    particles = {"jr", "sr", "de", "da", "do", "dos", "das", "del", "van", "von", "el", "al", "bin", "ben"}
    parts = [w for w in clean_n.split() if w not in particles]
    if not parts:
        return ""
    base_name = parts[0] if len(parts) == 1 else f"{parts[-1]}_{parts[0][0]}"

    j_str = "".join(c for c in str(jersey or "") if c.isdigit())
    p_str = str(pos_short or "").strip().lower()
    y_str = "".join(c for c in str(birth_year or "") if c.isdigit())

    tokens = [base_name]
    if j_str:
        tokens.append(j_str)
    if p_str:
        tokens.append(p_str)
    if len(y_str) == 4:
        tokens.append(y_str)
    return "_".join(tokens)


def select_best_eleven(players_lin):
    """Отбирает 11 игроков стартового состава матча."""
    if not players_lin:
        return []
    starters = []
    seen_ids = set()
    seen_names = set()
    for p_item in players_lin:
        if not isinstance(p_item, dict):
            continue
        if str(p_item.get("substitute", "")).lower() in ("1", "true", "yes"):
            continue
        if str(p_item.get("role", p_item.get("status", ""))).lower() in ("sub", "substitute", "bench"):
            continue
        pi = p_item.get("player", {}) if isinstance(p_item.get("player"), dict) else {}
        player_id = pi.get("id", p_item.get("id"))
        if player_id not in (None, "", 0, "0"):
            player_id_key = str(player_id)
            if player_id_key in seen_ids:
                continue
            seen_ids.add(player_id_key)
        name = pi.get("name") or p_item.get("name") or p_item.get("player_name") or p_item.get("pname") or ""
        name_key = norm_team(name)
        if name_key:
            if name_key in seen_names:
                continue
            seen_names.add(name_key)
        starters.append(p_item)
    if 8 <= len(starters) <= 11:
        return starters[:11]

    pool = starters
    if len(pool) <= 11:
        return pool

    quotas = {"GK": 1, "LB": 1, "CB": 2, "RB": 1, "LM": 1, "CM": 2, "RM": 1, "LW": 1, "RW": 0, "ST": 1}
    buckets = {k: [] for k in quotas}
    for p_item in pool:
        pi = p_item.get("player", {}) if isinstance(p_item.get("player"), dict) else {}
        raw_pos = str(p_item.get("position") or pi.get("position") or p_item.get("pos") or pi.get("pos") or "CM").strip().upper()
        pos_s = POS_MAP.get(raw_pos, "CM")
        if pos_s in buckets:
            buckets[pos_s].append(p_item)

    chosen = []
    used_ids = set()
    for pos_s, q_cnt in quotas.items():
        for item in buckets[pos_s][:q_cnt]:
            chosen.append(item)
            used_ids.add(id(item))
    for item in pool:
        if len(chosen) >= 11:
            break
        if id(item) not in used_ids:
            chosen.append(item)
            used_ids.add(id(item))
    return chosen[:11]


def _assign_line_positions(eleven):
    """Распределяет общие позиции защитников, полузащитников и форвардов по линии."""
    assigned = [dict(player) for player in eleven]
    groups = (
        ({"CB"}, 3, 4, "LB", "RB"),
        ({"CM"}, 3, 4, "LM", "RM"),
        ({"ST"}, 2, 3, "LW", "RW"),
    )
    positions = []
    for player in assigned:
        pi = player.get("player", {}) if isinstance(player.get("player"), dict) else {}
        raw_pos = str(
            player.get("position") or pi.get("position") or player.get("pos") or pi.get("pos") or "CM"
        ).strip().upper()
        positions.append(POS_MAP.get(raw_pos, "CM"))

    for position_set, minimum, maximum, left_pos, right_pos in groups:
        matching = [idx for idx, pos in enumerate(positions) if pos in position_set]
        if minimum <= len(matching) <= maximum:
            positions[matching[0]] = left_pos
            positions[matching[-1]] = right_pos

    for player, position in zip(assigned, positions):
        player["position"] = position
    return assigned


def build_full_pitch_df(
    team,
    real_date,
    event_seed,
    poss=50.0,
    shots=10.0,
    passes=350.0,
    crosses=14.0,
    players_lin=None,
    gf=-1,
    ga=-1,
    is_match_lineup=True,
):
    rng = np.random.default_rng(int(event_seed))
    rows = []
    poss_shift = (poss - 50.0) * 0.55
    flank_wide = min(max(18.0 + crosses * 0.45, 18.0), 27.0)
    base_map = {
        "GK": (6.0, 34.0), "LB": (26.0, 34.0 - flank_wide), "CB": (22.0, 34.0), "RB": (26.0, 34.0 + flank_wide),
        "LM": (52.0, 34.0 - flank_wide), "CM": (50.0, 34.0), "RM": (52.0, 34.0 + flank_wide),
        "LW": (80.0, 34.0 - flank_wide * 0.85), "RW": (80.0, 34.0 + flank_wide * 0.85), "ST": (90.0, 34.0),
    }

    lineup_flag = 1 if (players_lin and is_match_lineup) else 0
    eleven = _assign_line_positions(select_best_eleven(players_lin)) if lineup_flag == 1 else []
    if eleven:
        for idx_p, p_item in enumerate(eleven):
            pi = p_item.get("player", {}) if isinstance(p_item.get("player"), dict) else {}
            st = p_item.get("statistics", {}) if isinstance(p_item.get("statistics"), dict) else {}
            raw_pos = str(p_item.get("position") or pi.get("position") or p_item.get("pos") or pi.get("pos") or "CM").strip().upper()
            pos_short = POS_MAP.get(raw_pos, "CM")
            bx, by = base_map.get(pos_short, (52.5, 34.0))

            p_name = pi.get("name") or p_item.get("name") or p_item.get("player_name") or p_item.get("pname") or ""
            p_jersey = (
                p_item.get("jerseyNumber") or p_item.get("shirtNumber") or p_item.get("number")
                or pi.get("jerseyNumber") or pi.get("shirtNumber") or pi.get("number") or ""
            )
            b_year = extract_birth_year(p_item, pi)
            p_key = make_player_key(p_name, p_jersey, pos_short, b_year)
            if not p_key or p_key.lower() in ("player", "0"):
                p_key = f"player_{pi.get('id') or idx_p + 1}_{pos_short.lower()}"

            p_touches = float(st.get("touches", 25) or 25)
            p_shots = float(st.get("totalScoringAttempt", st.get("shots", 0)) or 0)
            if p_shots == 0:
                p_shots = sum(
                    float(st.get(stat_name, 0) or 0)
                    for stat_name in ("onTargetScoringAttempt", "shotOffTarget", "blockedScoringAttempt")
                )
            p_key_passes = float(st.get("keyPass", st.get("keyPasses", 0)) or 0) + float(st.get("totalCross", st.get("crosses", 0)) or 0) * 0.5
            p_rating = float(st.get("rating", 0.0) or 0.0)
            p_crosses = float(st.get("totalCross", st.get("crosses", 0)) or 0)

            ax = np.clip(bx + poss_shift + (p_touches - 25.0) * 0.15 + p_shots * 2.5, 3.0, 102.0)
            ay = np.clip(by + (p_crosses * 1.2 if by > 34.0 else -p_crosses * 1.2), 3.0, 65.0)
            pts_cnt = max(int(p_touches // 1.5), 15)

            xs = np.clip(rng.normal(ax, 8.5, pts_cnt), 1.0, 104.0)
            ys = np.clip(rng.normal(ay, 8.5, pts_cnt), 1.0, 67.0)
            for i in range(pts_cnt):
                rows.append([
                    i, i, "player", team, real_date, pi.get("id", idx_p), pos_short,
                    round(float(xs[i]), 2), round(float(ys[i]), 2), "stat_pos",
                    poss, passes, gf, ga, p_key,
                    round(p_shots, 2), round(p_key_passes, 2), round(p_rating, 2), 1,
                ])
    else:
        for idx_p, (pos_short, (bx, by)) in enumerate(base_map.items()):
            ax = np.clip(bx + poss_shift, 3.0, 102.0)
            ay = np.clip(by, 3.0, 65.0)
            xs = np.clip(rng.normal(ax, 8.5, 20), 1.0, 104.0)
            ys = np.clip(rng.normal(ay, 8.5, 20), 1.0, 67.0)
            for i in range(20):
                rows.append([
                    i, i, "player", team, real_date, idx_p, pos_short,
                    round(float(xs[i]), 2), round(float(ys[i]), 2), "stat_pos",
                    poss, passes, gf, ga, "", 0.0, 0.0, 0.0, 0,
                ])

    for _ in range(int(max(shots, 1))):
        rows.append([
            0, 0, "player", team, real_date, 0, "ST",
            round(float(rng.normal(93.0, 5.0)), 2), round(float(rng.normal(34.0, 10.0)), 2), "shot",
            poss, passes, gf, ga, "", 0.0, 0.0, 0.0, lineup_flag,
        ])

    cols = [
        "time_sec", "frame", "object_type", "team", "date", "track_id", "position",
        "field_x", "field_y", "event", "possession", "passes", "goals_for", "goals_against",
        "player_key", "p_shots", "p_key_passes", "p_rating", "is_match_lineup",
    ]
    return pd.DataFrame(rows, columns=cols)
def get_open_meteo_day(city_name, date_str="", is_forecast=True):
    """Возвращает (осадки_мм, порывы_ветра_кмч) по городу и дате ДД.ММ.ГГГГ (0 ключей)."""
    city = str(city_name or "").strip()
    if not city:
        return 0.0, 0.0
    ck = f"{city.lower()}_{str(date_str).strip()}_{int(bool(is_forecast))}"
    if ck in WEATHER_DAY_CACHE:
        return WEATHER_DAY_CACHE[ck]

    try:
        q = urllib.parse.quote(city)
        g_host = "geocoding-api." + "open-meteo.com"
        geo_url = f"https://{g_host}/v1/search?name={q}&count=1&language=en&format=json"
        req = urllib.request.Request(geo_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            g_data = json.loads(resp.read().decode("utf-8"))
        results = g_data.get("results") or []
        if not results:
            WEATHER_DAY_CACHE[ck] = (0.0, 0.0)
            return 0.0, 0.0
        lat, lon = results[0]["latitude"], results[0]["longitude"]

        iso_day = ""
        m_dt = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", str(date_str or "").strip())
        if m_dt:
            iso_day = f"{m_dt.group(3)}-{m_dt.group(2)}-{m_dt.group(1)}"

        fc_host = "api." + "open-meteo.com"
        ar_host = "archive-api." + "open-meteo.com"
        if iso_day:
            base_w = f"https://{fc_host}/v1/forecast" if is_forecast else f"https://{ar_host}/v1/archive"
            w_url = (
                f"{base_w}?latitude={lat}&longitude={lon}"
                f"&daily=precipitation_sum,wind_gusts_10m_max&timezone=auto&start_date={iso_day}&end_date={iso_day}"
            )
        else:
            w_url = (
                f"https://{fc_host}/v1/forecast?latitude={lat}&longitude={lon}"
                f"&daily=precipitation_sum,wind_gusts_10m_max&timezone=auto&forecast_days=2"
            )

        req2 = urllib.request.Request(w_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req2, timeout=6) as resp2:
            w_data = json.loads(resp2.read().decode("utf-8"))
        daily = w_data.get("daily") or {}
        prec = float((daily.get("precipitation_sum") or [0.0])[0] or 0.0)
        gust = float((daily.get("wind_gusts_10m_max") or [0.0])[0] or 0.0)
        WEATHER_DAY_CACHE[ck] = (round(prec, 1), round(gust, 1))
        return WEATHER_DAY_CACHE[ck]
    except Exception:
        WEATHER_DAY_CACHE[ck] = (0.0, 0.0)
        return 0.0, 0.0


REGION_NAMES = {
    norm_team(name)
    for name in (
        "lombardy", "tuscany", "catalonia", "campania", "apulia", "galicia",
        "saarland", "bavaria", "west midlands", "north rhine westphalia",
        "east sussex", "west yorkshire", "tyne and wear", "greater manchester",
        "merseyside", "nottinghamshire",
    )
}


CLUB_CITIES = {
    "atalanta": "Bergamo",
    "b monchengladbach": "Monchengladbach",
    "borussia monchengladbach": "Monchengladbach",
    "schalke": "Gelsenkirchen",
    "elversberg": "Spiesen-Elversberg",
    "espanyol": "Barcelona",
    "juventus": "Turin",
    "inter milan": "Milan",
    "lazio": "Rome",
    "as roma": "Rome",
    "bologna": "Bologna",
    "udinese": "Udine",
    "sassuolo": "Reggio Emilia",
    "cagliari": "Cagliari",
    "como": "Como",
    "venezia": "Venice",
    "athletic club": "Bilbao",
    "real sociedad": "San Sebastian",
    "celta vigo": "Vigo",
    "real betis": "Seville",
    "sevilla": "Seville",
}


def resolve_team_city(team_name):
    """Определяет город домашней команды (0 платных токенов: локальный кэш -> Wikipedia API)."""
    clean_k = resolve_team_name(team_name)
    if clean_k in CLUB_CITIES:
        return CLUB_CITIES[clean_k]
    if not clean_k:
        return ""
    cached_val = str(TEAM_CITY_CACHE.get(clean_k, "")).strip()
    if (
        cached_val
        and norm_team(cached_val) not in REGION_NAMES
        and norm_team(cached_val) != clean_k
        and norm_team(cached_val) not in clean_k.split()
    ):
        return cached_val

    city_found = ""
    try:
        q = urllib.parse.quote(f"{team_name} football club")
        w_host = "en." + "wikipedia.org"
        w_url = (
            f"https://{w_host}/w/api.php?action=query&generator=search&gsrsearch={q}"
            f"&gsrlimit=2&prop=extracts&exintro=1&explaintext=1&format=json"
        )
        req = urllib.request.Request(w_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        pages = (data.get("query") or {}).get("pages") or {}
        for p_obj in sorted(pages.values(), key=lambda x: x.get("index", 99)):
            intro = str(p_obj.get("extract", ""))[:800]
            m_loc = re.search(
                r"(?:based in|located in|from|in)\s+(?:[A-Z][a-zA-Z\s\-]+,\s*)?([A-Z][a-zA-Z\s\-]{2,24}?),\s*(?:England|Spain|Italy|Germany|France|Netherlands|Portugal|Belgium|Scotland|Russia)",
                intro,
            )
            if not m_loc:
                m_loc = re.search(
                    r"(?:based in|located in|from)\s+(?:[A-Z][a-zA-Z\s\-]+,\s*)?([A-Z][a-zA-Z\s\-]{2,24}?)(?:,|\.|;|\s+that|\s+which|\s+who|\s+and)",
                    intro,
                )
            if m_loc:
                cand = m_loc.group(1).strip()
                if (
                    len(cand) >= 3
                    and norm_team(cand) not in REGION_NAMES
                    and norm_team(cand) not in (
                        "england", "spain", "italy", "germany", "france", "russia"
                    )
                ):
                    city_found = cand
                    break
    except Exception:
        pass

    if not city_found:
        cores = get_core_words(clean_k)
        if cores:
            city_found = cores[0].title()

    TEAM_CITY_CACHE[clean_k] = city_found
    _save_json_dict(CITY_CACHE_FILE, TEAM_CITY_CACHE)
    return city_found
def extract_upcoming_context(up_info):
    """Формирует контекст 6-го матча (хозяин, дата, город, погода) из блока upcoming_match."""
    if not up_info or not isinstance(up_info, dict):
        return {}
    home_t = str(up_info.get("home_team", "")).strip()
    up_url = str(up_info.get("url", "")).strip()
    if not home_t and not up_url:
        return {}

    up_date = str(up_info.get("date", "")).strip()
    if not up_date and up_url:
        try:
            req = urllib.request.Request(up_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=6) as resp:
                html_txt = resp.read().decode("utf-8", errors="ignore")
            m_d = re.search(r"(\d{2}\.\d{2}\.20\d{2})", html_txt)
            if m_d:
                up_date = m_d.group(1)
        except Exception:
            pass

    city = resolve_team_city(home_t)
    prec, gust = get_open_meteo_day(city, up_date, is_forecast=True)
    if prec >= 5.0 or gust >= 45.0:
        w_mult = 0.78
        w_note = f"тяжёлая погода в г. {city} (осадки {prec:.1f} мм, порывы ветра {gust:.0f} км/ч) нивелирует разницу в технике паса"
    elif prec >= 2.5 or gust >= 35.0:
        w_mult = 0.89
        w_note = f"влажное поле / ветер в г. {city} (осадки {prec:.1f} мм, ветер {gust:.0f} км/ч) усложняет комбинационную игру"
    else:
        w_mult = 1.0
        w_note = ""

    return {
        "home_team": home_t,
        "date": up_date,
        "city": city,
        "precip_mm": prec,
        "wind_kmh": gust,
        "weather_factor": w_mult,
        "weather_note": w_note,
    }


def fetch_level_1_sofascore(team, opponent, exact_date):
    global API_1_EXHAUSTED, CURRENT_KEY_IDX
    if not RAPIDAPI_KEYS:
        return None, exact_date, "Нет ключей RapidAPI"
    if CURRENT_KEY_IDX >= len(RAPIDAPI_KEYS):
        CURRENT_KEY_IDX = 0
    API_1_EXHAUSTED = False

    team_clean = resolve_team_name(team)
    core_words = get_core_words(team_clean)
    target_dt = None
    try:
        target_dt = datetime.strptime(exact_date.strip(), "%d.%m.%Y").date()
    except Exception:
        pass

    cand_ids = list(TEAM_ID_CACHE.get(f"s1_list_{team_clean}", []))
    if not cand_ids:
        search_queries = [team_clean]
        if core_words and core_words[0] != team_clean:
            search_queries.append(core_words[0])

        while len(RAPIDAPI_KEYS) > CURRENT_KEY_IDX and not cand_ids:
            r_key = RAPIDAPI_KEYS[CURRENT_KEY_IDX]
            headers = {"x-rapidapi-key": r_key, "x-rapidapi-host": HOST_1}
            switch_key = False

            for q_str in search_queries:
                try:
                    r = _quota_aware_get(
                        "https://" + HOST_1 + "/search",
                        headers=headers,
                        params={"q": q_str, "type": "teams", "page": 0},
                        timeout=12,
                    )
                    if r.status_code in (429, 403):
                        CURRENT_KEY_IDX += 1
                        switch_key = True
                        break
                    if r.status_code == 200:
                        for item in r.json().get("results", []):
                            ent = item.get("entity", {})
                            nm_low = norm_team(ent.get("name", ""))
                            tid = ent.get("id")
                            if not is_bad_squad(nm_low) and tid and tid not in cand_ids:
                                if _team_name_matches(nm_low, team_clean):
                                    cand_ids.append(tid)
                    if cand_ids:
                        break
                    time.sleep(0.2)
                except Exception:
                    pass

            if not switch_key:
                break

        if CURRENT_KEY_IDX >= len(RAPIDAPI_KEYS):
            API_1_EXHAUSTED = True
            return None, exact_date, "429 Лимит Sofascore (все ключи)"
        if cand_ids:
            TEAM_ID_CACHE[f"s1_list_{team_clean}"] = cand_ids[:1]
            _save_json_dict(TEAM_ID_FILE, TEAM_ID_CACHE)

    if not cand_ids:
        return None, exact_date, f"Команда {team} ({team_clean}) не найдена в API 1"

    headers = {"x-rapidapi-key": RAPIDAPI_KEYS[CURRENT_KEY_IDX], "x-rapidapi-host": HOST_1}
    matched_team_id, event_id, is_home, real_date, gf_val, ga_val = None, None, True, exact_date, -1, -1

    cand_ids = cand_ids[:1]
    for tid in cand_ids:
        if tid not in TEAM_MATCHES_CACHE:
            events_pool = []
            for pg in range(3):
                time.sleep(0.25)
                try:
                    r_m = _quota_aware_get(
                        "https://" + HOST_1 + "/teams/get-last-matches",
                        headers=headers,
                        params={"teamId": tid, "pageIndex": pg},
                        timeout=12,
                    )
                    if r_m.status_code in (429, 403):
                        CURRENT_KEY_IDX += 1
                        if CURRENT_KEY_IDX < len(RAPIDAPI_KEYS):
                            headers["x-rapidapi-key"] = RAPIDAPI_KEYS[CURRENT_KEY_IDX]
                            r_m = _quota_aware_get(
                                "https://" + HOST_1 + "/teams/get-last-matches",
                                headers=headers,
                                params={"teamId": tid, "pageIndex": pg},
                                timeout=12,
                            )
                        else:
                            API_1_EXHAUSTED = True
                            return None, exact_date, "429 Лимит Sofascore"
                    if r_m.status_code == 200:
                        events_pool.extend(r_m.json().get("events", []))
                except Exception:
                    pass
            TEAM_MATCHES_CACHE[tid] = events_pool
            _save_team_matches_cache()

        stage_one_matches = []
        exact_date_matches = []
        for ev in TEAM_MATCHES_CACHE.get(tid, []):
            home = ev.get("homeTeam", {}) or {}
            away = ev.get("awayTeam", {}) or {}
            home_name = home.get("name", "")
            away_name = away.get("name", "")
            home_is_team = str(home.get("id", "")) == str(tid) or _team_name_matches(home_name, team)
            away_is_team = str(away.get("id", "")) == str(tid) or _team_name_matches(away_name, team)
            if home_is_team == away_is_team:
                continue
            our_name, other_name = (home_name, away_name) if home_is_team else (away_name, home_name)
            if is_bad_squad(our_name):
                continue
            status = ev.get("status")
            status_type = status.get("type", {}) if isinstance(status, dict) else {}
            status_value = norm_team(
                status_type.get("value", "") if isinstance(status_type, dict) else ""
            )
            if status_value and not any(word in status_value for word in ("finished", "ended", "awarded")):
                continue
            ts = int(ev.get("startTimestamp", 0))
            if not ts:
                continue
            ev_dt = datetime.fromtimestamp(ts).date()
            candidate = (ev, home_is_team, ev_dt)
            if target_dt and abs((ev_dt - target_dt).days) <= 1:
                if _opponent_name_matches(other_name, opponent):
                    stage_one_matches.append(candidate)
                if ev_dt == target_dt:
                    exact_date_matches.append(candidate)
        selected_match = (
            stage_one_matches[0] if stage_one_matches
            else exact_date_matches[0] if len(exact_date_matches) == 1
            else None
        )
        if selected_match:
            ev, is_home, ev_dt = selected_match
            matched_team_id = tid
            event_id = ev.get("id")
            real_date = exact_date if target_dt else ev_dt.strftime("%d.%m.%Y")
            hs = ev.get("homeScore", {}).get("current", ev.get("homeScore", {}).get("display", -1))
            as_ = ev.get("awayScore", {}).get("current", ev.get("awayScore", {}).get("display", -1))
            gf_val = int(hs if is_home else as_) if str(hs).isdigit() and str(as_).isdigit() else -1
            ga_val = int(as_ if is_home else hs) if str(hs).isdigit() and str(as_).isdigit() else -1
        if event_id:
            TEAM_ID_CACHE[f"s1_list_{team_clean}"] = [matched_team_id]
            _save_json_dict(TEAM_ID_FILE, TEAM_ID_CACHE)
            break

    if not event_id:
        return None, exact_date, f"Матч {team} vs {opponent} от {exact_date} не найден в API 1"

    time.sleep(0.25)
    side = "home" if is_home else "away"
    poss, shots, passes, crosses = 0.0, 0.0, 0.0, 0.0
    try:
        r_st = _quota_aware_get(
            "https://" + HOST_1 + "/matches/get-statistics",
            headers=headers,
            params={"matchId": event_id},
            timeout=10,
        )
        if r_st.status_code == 200:
            for per in r_st.json().get("statistics", []):
                if per.get("period") == "ALL":
                    for grp in per.get("groups", []):
                        for it in grp.get("statisticsItems", []):
                            nm = it.get("name", "").lower()
                            rv = str(it.get(side, "0")).replace("%", "").split("(")[0].strip()
                            val = float(rv) if rv.replace(".", "", 1).isdigit() else 0.0
                            if "ball possession" in nm:
                                poss = val
                            elif "total shots" in nm:
                                shots = val
                            elif nm == "passes":
                                passes = val
                            elif "crosses" in nm:
                                crosses = val
    except Exception:
        pass
    if shots <= 0 and passes <= 0:
        return None, real_date, "Статистика Sofascore (удары/пасы) отсутствует"

    time.sleep(0.25)
    players_lin = []
    try:
        r_l = _quota_aware_get(
            "https://" + HOST_1 + "/matches/get-lineups",
            headers=headers,
            params={"matchId": event_id},
            timeout=10,
        )
        if r_l.status_code == 200:
            players_lin = r_l.json().get("home" if is_home else "away", {}).get("players", [])
    except Exception:
        pass

    df = build_full_pitch_df(team, real_date, event_id, poss, shots, passes, crosses, players_lin, gf_val, ga_val, is_match_lineup=bool(players_lin))
    return df, real_date, "API 1 (Sofascore)"
ESPN_LEAGUES = (
    "eng.1", "eng.2", "eng.fa", "eng.league_cup", "eng.charity",
    "esp.1", "esp.2", "esp.copa_del_rey", "esp.super_cup",
    "ita.1", "ita.2", "ita.coppa_italia", "ita.super_cup",
    "ger.1", "ger.2", "ger.dfb_pokal", "ger.super_cup",
    "fra.1", "fra.coupe_de_france",
    "uefa.champions", "uefa.europa", "uefa.europa.conference",
)
ESPN_CUP_AND_INTERNATIONAL_LEAGUES = {
    "eng.fa", "eng.league_cup", "eng.charity", "esp.copa_del_rey",
    "esp.super_cup", "ita.coppa_italia", "ita.super_cup", "ger.dfb_pokal",
    "ger.super_cup", "fra.coupe_de_france", "uefa.champions", "uefa.europa",
    "uefa.europa.conference",
}
ESPN_API_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"


def _espn_get_json(url, params=None):
    try:
        response = requests.get(url, params=params, timeout=12)
    except Exception as error:
        _record_raw_error(url, {"error": str(error)}, 0)
        return None
    try:
        payload = response.json()
    except (ValueError, AttributeError):
        payload = getattr(response, "text", "")
    if response.status_code != 200:
        _record_raw_error(
            getattr(response, "url", url),
            payload or {"error": f"HTTP {response.status_code}"},
            response.status_code,
        )
        return None
    _record_raw_error(getattr(response, "url", url), payload, response.status_code)
    return payload


def _espn_number(value):
    if isinstance(value, dict):
        value = value.get("value", value.get("displayValue"))
    if value is None:
        return 0.0
    match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
    return float(match.group(0)) if match else 0.0


def _espn_stats_map(statistics):
    mapped = {}
    if isinstance(statistics, dict):
        statistics = [
            {"name": name, "value": value} for name, value in statistics.items()
        ]
    for statistic in statistics or []:
        if not isinstance(statistic, dict):
            continue
        value = _espn_number(statistic)
        if value == 0:
            value = _espn_number(statistic.get("displayValue"))
        for field in ("name", "abbreviation", "label", "displayName"):
            compact = re.sub(r"[^a-z]", "", str(statistic.get(field) or "").lower())
            if compact:
                mapped[compact] = value
    return mapped


def _espn_team_matches(actual_name, expected_name):
    return _team_name_matches(actual_name, expected_name)


def _espn_event_date(event):
    date_text = str(event.get("date") or "").replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(date_text).date()
    except ValueError:
        return None


def _espn_event_completed(event):
    status = event.get("status", {})
    status_type = status.get("type", {}) if isinstance(status, dict) else {}
    return bool(
        status_type.get("completed")
        or status_type.get("state") in ("post", "final")
    )


def _espn_team_entry_matches(entry, team_id, team_name):
    team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
    entry_ids = (team.get("id"), entry.get("id"), entry.get("teamId"))
    if team_id and any(
        entry_id and str(entry_id) == str(team_id) for entry_id in entry_ids
    ):
        return True
    entry_names = (
        team.get("displayName"), team.get("shortDisplayName"), team.get("name"),
        entry.get("displayName"), entry.get("shortDisplayName"), entry.get("name"),
    )
    return any(
        entry_name and _espn_team_matches(entry_name, team_name)
        for entry_name in entry_names
    )


def _espn_player_stats(stats):
    mapped = _espn_stats_map(stats)
    result = {}
    for key, aliases in {
        "totalScoringAttempt": (
            "totalshots", "shots", "totalshotsattempted",
            "shotsontarget", "ontargetshots",
        ),
        "onTargetScoringAttempt": ("shotsontarget", "ontargetshots"),
        "totalPasses": ("totalpasses", "passes"),
        "keyPass": ("keypasses", "keypass", "goalassists", "accuratepasses"),
        "totalCross": ("totalcrosses", "crosses"),
        "rating": ("rating",),
    }.items():
        result[key] = next(
            (mapped[alias] for alias in aliases if alias in mapped), 0.0
        )
    return result


def _espn_starters(rosters, team_id, team_name, home_away):
    for roster_entry in rosters or []:
        if not isinstance(roster_entry, dict):
            continue
        team_matches = _espn_team_entry_matches(
            roster_entry, team_id, team_name
        )
        if not team_matches and roster_entry.get("homeAway") != home_away:
            continue

        players = roster_entry.get("roster", [])
        if not isinstance(players, list):
            continue
        has_explicit_starters = any(
            isinstance(item, dict) and item.get("starter") is True
            for item in players
        )
        starters = []
        seen = set()
        for item in players:
            if not isinstance(item, dict):
                continue
            if str(item.get("sub", "")).lower() in ("true", "1"):
                continue
            if has_explicit_starters and item.get("starter") is not True:
                continue
            athlete = item.get("athlete") if isinstance(item.get("athlete"), dict) else {}
            player_id = athlete.get("id") or item.get("id")
            name = (
                athlete.get("displayName") or athlete.get("fullName")
                or athlete.get("shortName") or item.get("displayName")
                or item.get("fullName") or item.get("shortName") or item.get("name")
                or (f"Player {player_id}" if player_id else f"Player {len(starters) + 1}")
            )
            unique_key = str(player_id or name or "")
            if not unique_key or unique_key in seen:
                continue
            seen.add(unique_key)
            position = item.get("position")
            if not position:
                position = athlete.get("position", {})
            if isinstance(position, dict):
                raw_position = next(
                    (
                        position.get(field) for field in
                        ("abbreviation", "shortName", "name", "displayName")
                        if position.get(field)
                    ),
                    "",
                )
            else:
                raw_position = str(position or "")
            raw_stats = item.get("stats") or athlete.get("stats") or []
            jersey = (
                item.get("jersey") or item.get("jerseyNumber")
                or item.get("shirtNumber") or item.get("number")
                or athlete.get("jersey") or athlete.get("jerseyNumber")
                or athlete.get("shirtNumber") or athlete.get("number")
            )
            starters.append({
                "player": {
                    "id": player_id,
                    "name": name,
                    "jerseyNumber": jersey,
                },
                "position": POS_MAP.get(str(raw_position).upper(), "CM"),
                "statistics": _espn_player_stats(raw_stats),
            })
            if len(starters) == 11:
                break
        if starters:
            return starters
    return []


def fetch_level_espn(team, opponent, exact_date):
    try:
        target_dt = datetime.strptime(exact_date.strip(), "%d.%m.%Y").date()
    except (AttributeError, TypeError, ValueError):
        return None, exact_date, "Некорректная дата для ESPN"

    stage_one_matches = []
    exact_date_matches = []
    seen_events = set()

    def has_requested_match(events):
        for event in events:
            if not isinstance(event, dict) or not _espn_event_completed(event):
                continue
            event_dt = _espn_event_date(event)
            if not event_dt or abs((event_dt - target_dt).days) > 1:
                continue
            competition = (event.get("competitions") or [{}])[0]
            competitors = competition.get("competitors", [])
            if len(competitors) < 2:
                continue
            named_competitors = []
            for entry in competitors:
                entry_team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
                name = (
                    entry_team.get("displayName")
                    or entry_team.get("shortDisplayName")
                    or entry_team.get("name", "")
                )
                if not name:
                    named_competitors = []
                    break
                named_competitors.append((entry, name))
            our_competitors = [
                (entry, name) for entry, name in named_competitors
                if _team_name_matches(name, team) and not is_bad_squad(name)
            ]
            if len(our_competitors) != 1:
                continue
            team_competitor, _ = our_competitors[0]
            opponent_competitors = [
                name for entry, name in named_competitors
                if entry is not team_competitor
            ]
            if (
                len(opponent_competitors) == 1
                and _team_name_matches(opponent_competitors[0], opponent)
            ):
                return True
        return False

    def has_unique_our_exact_date_match(events):
        our_event_ids = set()
        for event in events:
            if not isinstance(event, dict) or not _espn_event_completed(event):
                continue
            if _espn_event_date(event) != target_dt:
                continue
            competition = (event.get("competitions") or [{}])[0]
            competitors = competition.get("competitors", [])
            if len(competitors) < 2:
                continue
            our_competitors = []
            for entry in competitors:
                entry_team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
                name = (
                    entry_team.get("displayName")
                    or entry_team.get("shortDisplayName")
                    or entry_team.get("name", "")
                )
                if name and _team_name_matches(name, team) and not is_bad_squad(name):
                    our_competitors.append(entry)
            if len(our_competitors) == 1:
                our_event_ids.add(str(event.get("id") or id(event)))
        return len(our_event_ids) == 1

    for day in (target_dt, target_dt - timedelta(days=1), target_dt + timedelta(days=1)):
        day_key = day.strftime("%Y%m%d")
        global_cache_key = f"all_{day_key}"
        if global_cache_key not in ESPN_DAY_CACHE:
            ESPN_DAY_CACHE[global_cache_key] = _espn_get_json(
                f"{ESPN_API_BASE}/scoreboard", {"dates": day_key}
            )
        global_payload = ESPN_DAY_CACHE[global_cache_key]
        events = list(
            global_payload.get("events", []) if isinstance(global_payload, dict) else []
        )
        if not has_requested_match(events):
            league_events = []
            for league in ESPN_LEAGUES:
                cache_key = f"{league}_{day_key}"
                if cache_key not in ESPN_DAY_CACHE:
                    ESPN_DAY_CACHE[cache_key] = _espn_get_json(
                        f"{ESPN_API_BASE}/{league}/scoreboard", {"dates": day_key}
                    )
                league_payload = ESPN_DAY_CACHE[cache_key]
                if isinstance(league_payload, dict):
                    league_events.extend(league_payload.get("events", []) or [])
                    if (
                        has_requested_match(league_events)
                        or has_unique_our_exact_date_match(league_events)
                    ):
                        break
            events.extend(league_events)

        for event in events:
            if not isinstance(event, dict) or not _espn_event_completed(event):
                continue
            event_dt = _espn_event_date(event)
            if not event_dt or abs((event_dt - target_dt).days) > 1:
                continue
            event_id = str(event.get("id") or "")
            if not event_id or event_id in seen_events:
                continue
            seen_events.add(event_id)
            competition = (event.get("competitions") or [{}])[0]
            competitors = competition.get("competitors", [])
            if len(competitors) < 2:
                continue
            named_competitors = []
            for entry in competitors:
                entry_team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
                name = (
                    entry_team.get("displayName")
                    or entry_team.get("shortDisplayName")
                    or entry_team.get("name", "")
                )
                if not name:
                    named_competitors = []
                    break
                named_competitors.append((entry, name))
            if len(named_competitors) < 2:
                continue
            team_competitors = [
                (entry, name) for entry, name in named_competitors
                if _team_name_matches(name, team)
            ]
            if len(team_competitors) != 1:
                continue
            team_competitor, our_name = team_competitors[0]
            if is_bad_squad(our_name):
                continue
            opponent_competitors = [
                (entry, name) for entry, name in named_competitors
                if entry is not team_competitor
            ]
            if len(opponent_competitors) != 1:
                continue
            opponent_competitor, opponent_name = opponent_competitors[0]
            candidate = (event, team_competitor, opponent_competitor)
            if _opponent_name_matches(opponent_name, opponent):
                stage_one_matches.append(candidate)
            if event_dt == target_dt:
                exact_date_matches.append(candidate)

    selected_matches = (
        stage_one_matches[:1] if stage_one_matches
        else exact_date_matches if len(exact_date_matches) == 1
        else []
    )
    for event, team_competitor, opponent_competitor in selected_matches:
        event_id = event.get("id")
        league_info = event.get("league") if isinstance(event.get("league"), dict) else {}
        leagues = event.get("leagues") or []
        league_slugs = [league_info.get("slug")]
        if leagues and isinstance(leagues[0], dict):
            league_slugs.append(leagues[0].get("slug"))
        league_slug = next(
            (
                slug.strip()
                for slug in league_slugs
                if isinstance(slug, str) and slug.strip() and not slug.strip().isdigit()
            ),
            "all",
        )
        summary_url = f"{ESPN_API_BASE}/{league_slug}/summary"
        summary = _espn_get_json(summary_url, {"event": event_id})
        if summary is None and league_slug != "all":
            summary = _espn_get_json(
                f"{ESPN_API_BASE}/all/summary", {"event": event_id}
            )
        if not isinstance(summary, dict):
            continue
        header_competitions = (
            (summary.get("header") or {}).get("competitions") or []
        )
        summary_competitors = (
            header_competitions[0].get("competitors", [])
            if header_competitions else []
        )
        own_summary = next(
            (
                entry for entry in summary_competitors
                if _espn_team_entry_matches(
                    entry,
                    (team_competitor.get("team") or {}).get("id"),
                    team,
                )
            ),
            team_competitor,
        )
        opponent_summary = next(
            (
                entry for entry in summary_competitors
                if _espn_team_entry_matches(
                    entry,
                    (opponent_competitor.get("team") or {}).get("id"),
                    opponent,
                )
            ),
            opponent_competitor,
        )
        own_score = own_summary.get("score")
        opponent_score = opponent_summary.get("score")
        score_known = all(
            value is not None
            and str(value).strip()
            and re.search(r"\d", str(value))
            for value in (own_score, opponent_score)
        )
        gf_val = int(_espn_number(own_score)) if score_known else -1
        ga_val = int(_espn_number(opponent_score)) if score_known else -1
        home_away = own_summary.get(
            "homeAway", team_competitor.get("homeAway", "")
        )

        poss = shots = passes = crosses = 0.0
        boxscore = summary.get("boxscore") or {}
        for box_team in boxscore.get("teams", []) or []:
            if not _espn_team_entry_matches(
                box_team,
                (team_competitor.get("team") or {}).get("id"),
                team,
            ):
                continue
            stats = _espn_stats_map(box_team.get("statistics", []))
            poss = next(
                (value for key, value in stats.items() if "possessionpct" in key or "possession" in key),
                0.0,
            )
            shots = next(
                (value for key, value in stats.items() if "totalshots" in key or key.endswith("shots")),
                0.0,
            )
            passes = next(
                (value for key, value in stats.items() if "totalpasses" in key or key.endswith("passes")),
                0.0,
            )
            crosses = next(
                (value for key, value in stats.items() if "woncorners" in key or "totalcrosses" in key),
                0.0,
            )
            break

        roster_data = summary.get("rosters") or []
        players = _espn_starters(
            roster_data,
            (team_competitor.get("team") or {}).get("id"),
            team,
            home_away,
        )
        has_team_stats = any(value > 0 for value in (poss, shots, passes, crosses))
        score_supported_competition = (
            (league_slug in ESPN_CUP_AND_INTERNATIONAL_LEAGUES or league_slug == "all")
            and gf_val >= 0
            and ga_val >= 0
        )
        allow_score_supported_match = (
            score_supported_competition
            and (len(players) >= 3 or has_team_stats)
        )
        if allow_score_supported_match:
            if poss <= 0:
                poss = float(np.clip(50.0 + (gf_val - ga_val) * 4.0, 38.0, 65.0))
            roster_shots = sum(
                player.get("statistics", {}).get("totalScoringAttempt", 0.0)
                for player in players
            )
            roster_passes = sum(
                player.get("statistics", {}).get("totalPasses", 0.0)
                for player in players
            )
            roster_crosses = sum(
                player.get("statistics", {}).get("totalCross", 0.0)
                for player in players
            )
            if shots <= 0:
                shots = (
                    roster_shots
                    if roster_shots > 0
                    else max(6.0, 10.0 + gf_val * 3.0 - ga_val)
                )
            if passes <= 0:
                passes = roster_passes if roster_passes > 0 else round(poss * 7.8)
            if crosses <= 0:
                crosses = roster_crosses
        if shots <= 0 and passes <= 0 and not allow_score_supported_match:
            continue
        event_seed = (
            int(event_id) if str(event_id).isdigit()
            else abs(hash(str(event_id))) % 1000000
        )
        df = build_full_pitch_df(
            team, exact_date, event_seed, poss, shots, passes, crosses,
            players, gf_val, ga_val, is_match_lineup=len(players) >= 4,
        )
        return df, exact_date, "API 2 (ESPN)"

    return None, exact_date, f"Матч {team} vs {opponent} от {exact_date} не найден в ESPN"


def _get_api2(url, headers, params=None, timeout=12):
    global _LAST_API2_TS
    elapsed = time.monotonic() - _LAST_API2_TS
    if elapsed < 0.72:
        time.sleep(0.72 - elapsed)
    _LAST_API2_TS = time.monotonic()
    r = _quota_aware_get(url, headers=headers, params=params, timeout=timeout)
    return r


def fetch_level_2_apifootball186(team, opponent, exact_date):
    global API_2_EXHAUSTED
    API_2_EXHAUSTED = False

    team_clean = resolve_team_name(team)
    q_cores = get_core_words(team_clean)
    q_word = q_cores[0] if q_cores else (max(team_clean.split(), key=len) if team_clean else team)

    valid_headers = None
    cand_tids = list(TEAM_ID_CACHE.get(f"s2_list_{team_clean}", []))
    team_search_payload = {}

    for k_cand in reversed(RAPIDAPI_KEYS):
        h_cand = {"x-rapidapi-key": k_cand, "x-rapidapi-host": HOST_2}
        if cand_tids:
            valid_headers = h_cand
            break
        try:
            r = _get_api2("https://" + HOST_2 + "/teams", h_cand, params={"search": q_word}, timeout=12)
            if r.status_code in (403, 401):
                continue
            if r.status_code == 200:
                valid_headers = h_cand
                team_search_payload = r.json()
                items = team_search_payload.get("response", {}).get("items", []) or []
                for it in items:
                    tn = norm_team(it.get("tname", ""))
                    fn = norm_team(it.get("fullname", ""))
                    tid = it.get("tid")
                    if not is_bad_squad(tn) and not is_bad_squad(fn) and tid and tid not in cand_tids:
                        if _team_name_matches(tn, team_clean) or _team_name_matches(fn, team_clean):
                            cand_tids.append(tid)
                if cand_tids:
                    TEAM_ID_CACHE[f"s2_list_{team_clean}"] = cand_tids[:1]
                    _save_json_dict(TEAM_ID_FILE, TEAM_ID_CACHE)
                break
        except Exception:
            continue

    if not valid_headers:
        API_2_EXHAUSTED = True
        return None, exact_date, "Нет подписки на API 2 ни на одном ключе"
    if not cand_tids:
        _record_raw_error(
            "https://" + HOST_2 + "/teams",
            team_search_payload,
        )
        return None, exact_date, f"Команда {team_clean} не найдена в API 2"

    try:
        target_dt = datetime.strptime(exact_date.strip(), "%d.%m.%Y").date() if "." in exact_date else None
        today_iso = datetime.now().strftime("%Y-%m-%d")

        cand_tids = cand_tids[:1]
        for tid in cand_tids:
            cache_m_key = f"s2_matches_{tid}"
            if cache_m_key not in TEAM_MATCHES_CACHE:
                r_m = _get_api2(
                    f"https://{HOST_2}/team/{tid}/matches",
                    valid_headers,
                    params={"per_page": 100, "paged": 1},
                    timeout=12,
                )
                if r_m.status_code == 200:
                    match_payload = r_m.json()
                    TEAM_MATCHES_CACHE[cache_m_key] = match_payload.get("response", {}).get("items", []) or []
                    _save_team_matches_cache()
                else:
                    match_payload = {"status_code": r_m.status_code}
            else:
                match_payload = TEAM_MATCHES_CACHE[cache_m_key]

            cached_matches = TEAM_MATCHES_CACHE.get(cache_m_key, [])

            def team_text(team_obj):
                if isinstance(team_obj, dict):
                    return norm_team(" ".join(
                        str(team_obj.get(field, ""))
                        for field in ("name", "tname", "fullname", "shortName")
                    ))
                return norm_team(team_obj)

            stage_one_matches = []
            exact_date_matches = []
            for m_item in cached_matches:
                st_code = str(m_item.get("status", ""))
                d_start = str(m_item.get("datestart", ""))[:10]
                if st_code in ["1", "3", "4"] or (d_start and d_start > today_iso):
                    continue
                teams = m_item.get("teams", {}) or {}
                home_team = teams.get("home", {}) or {}
                away_team = teams.get("away", {}) or {}
                home_text = team_text(home_team)
                away_text = team_text(away_team)
                home_id = str(home_team.get("tid", home_team.get("id", ""))) if isinstance(home_team, dict) else ""
                away_id = str(away_team.get("tid", away_team.get("id", ""))) if isinstance(away_team, dict) else ""
                home_match = home_id == str(tid) or _team_name_matches(home_text, team_clean)
                away_match = away_id == str(tid) or _team_name_matches(away_text, team_clean)
                if home_match == away_match:
                    continue
                is_home = bool(home_match)
                our_text, other_text = (home_text, away_text) if is_home else (away_text, home_text)
                if is_bad_squad(our_text):
                    continue
                try:
                    match_dt = datetime.strptime(d_start, "%Y-%m-%d").date()
                except ValueError:
                    continue
                candidate = (m_item, is_home)
                if target_dt and abs((match_dt - target_dt).days) <= 1:
                    if _team_name_matches(other_text, opponent):
                        stage_one_matches.append(candidate)
                    if match_dt == target_dt:
                        exact_date_matches.append(candidate)

            selected_matches = (
                stage_one_matches[:1] if stage_one_matches
                else exact_date_matches if len(exact_date_matches) == 1
                else []
            )
            for m_item, is_home in selected_matches:
                TEAM_ID_CACHE[f"s2_list_{team_clean}"] = [tid]
                _save_json_dict(TEAM_ID_FILE, TEAM_ID_CACHE)
                m_id = m_item.get("mid") or m_item.get("id")
                poss, shots, passes, crosses = 0.0, 0.0, 0.0, 0.0
                gf_val, ga_val = -1, -1
                side_key = "home" if is_home else "away"

                res_obj = m_item.get("result", {}) or {}
                hs_raw, as_raw = res_obj.get("home"), res_obj.get("away")
                if str(hs_raw).isdigit() and str(as_raw).isdigit():
                    gf_val = int(hs_raw if is_home else as_raw)
                    ga_val = int(as_raw if is_home else hs_raw)

                if m_id:
                    r_st = _get_api2(f"https://{HOST_2}/matches/{m_id}/statistics", valid_headers, timeout=10)
                    stats_payload = {}
                    if r_st.status_code == 200:
                        stats_payload = r_st.json() if r_st.content else {}
                        st_resp = stats_payload.get("response", {})
                        for it in (st_resp.get("items", st_resp.get("statistics", [])) or []):
                            nm = str(it.get("name", it.get("title", ""))).lower()
                            rv = str(it.get(side_key, "")).replace("%", "").strip()
                            v = float(rv) if rv.replace(".", "", 1).isdigit() else 0.0
                            if "possession" in nm:
                                poss = v
                            elif "total shots" in nm or nm == "shots":
                                shots = v
                            elif "passes" in nm and "accurate" not in nm:
                                passes = v
                            elif "crosses" in nm:
                                crosses = v
                    if r_st.status_code == 200 and shots <= 0 and passes <= 0:
                        _record_raw_error(
                            f"https://{HOST_2}/matches/{m_id}/statistics",
                            stats_payload,
                        )
                players_lin2 = []
                lu_raw = m_item.get("lineups") or m_item.get("players") or {}
                if not lu_raw and m_id:
                    try:
                        r_lu = _get_api2(f"https://{HOST_2}/matches/{m_id}/lineups", valid_headers, timeout=10)
                        if r_lu.status_code == 200:
                            lu_raw = r_lu.json().get("response", {}) or {}
                    except Exception:
                        lu_raw = {}

                if isinstance(lu_raw, list):
                    for idx_t, t_entry in enumerate(lu_raw):
                        if not isinstance(t_entry, dict):
                            continue
                        t_txt = team_text(t_entry.get("team", t_entry))
                        t_ids = t_entry.get("team", {}) if isinstance(t_entry.get("team"), dict) else {}
                        t_id = str(t_ids.get("tid", t_ids.get("id", "")))
                        if _team_name_matches(t_txt, opponent) and not _team_name_matches(t_txt, team):
                            continue
                        if t_id == str(tid) or _team_name_matches(t_txt, team_clean) or (
                            len(lu_raw) == 2 and idx_t == (0 if is_home else 1)
                        ):
                            raw_p = t_entry.get("startXI") or t_entry.get("players") or t_entry.get("lineup") or []
                            if isinstance(raw_p, list) and raw_p:
                                players_lin2 = raw_p
                                break
                elif isinstance(lu_raw, dict):
                    if isinstance(lu_raw.get("lineups"), list):
                        for idx_t, t_entry in enumerate(lu_raw["lineups"]):
                            if not isinstance(t_entry, dict):
                                continue
                            t_txt = team_text(t_entry.get("team", t_entry))
                            if _team_name_matches(t_txt, opponent) and not _team_name_matches(t_txt, team):
                                continue
                            if _team_name_matches(t_txt, team_clean) or (
                                len(lu_raw["lineups"]) == 2 and idx_t == (0 if is_home else 1)
                            ):
                                players_lin2 = t_entry.get("startXI") or t_entry.get("players") or []
                                break
                    if not players_lin2:
                        side_obj2 = lu_raw.get(side_key) or lu_raw.get("startXI") or []
                        if isinstance(side_obj2, dict):
                            players_lin2 = side_obj2.get("players") or side_obj2.get("startXI") or []
                        elif isinstance(side_obj2, list):
                            players_lin2 = side_obj2

                if len(players_lin2) < 8 and m_id:
                    _record_raw_error(
                        f"https://{HOST_2}/matches/{m_id}/lineups",
                        lu_raw,
                    )
                if shots <= 0 and passes <= 0:
                    if len(players_lin2) < 8:
                        return None, exact_date, "Статистика API 2 (удары/пасы) отсутствует"
                seed = int(m_id) if (m_id and str(m_id).isdigit()) else abs(hash(f"{team}_{opponent}")) % 1000000
                df = build_full_pitch_df(
                    team, exact_date, seed, poss, shots, passes, crosses,
                    players_lin2 or None, gf_val, ga_val, is_match_lineup=len(players_lin2) >= 8
                )
                return df, exact_date, "API 3 (API Football186)"
            if not cached_matches:
                _record_raw_error(
                    f"https://{HOST_2}/team/{tid}/matches",
                    match_payload,
                )
        _record_raw_error(
            f"https://{HOST_2}/team/{cand_tids[0]}/matches",
            TEAM_MATCHES_CACHE.get(f"s2_matches_{cand_tids[0]}", []),
        )
    except Exception as e:
        return None, exact_date, f"Ошибка API 2: {e}"
    return None, exact_date, "Матч на указанную дату не найден в API 2"


def _api_response_is_limited(data):
    if isinstance(data, dict):
        error = {
            key: data.get(key)
            for key in ("errors", "error", "message", "detail")
            if key in data
        }
        error_text = json.dumps(error, ensure_ascii=False).lower()
    else:
        error_text = str(data).lower()
    return any(token in error_text for token in ("plan", "limit", "quota", "subscribed"))


def find_in_cache(team, opponent, f_date):
    safe_date = f_date.replace(".", "-")
    exact_path = os.path.join(CACHE_DIR, f"{team}_{opponent}_{safe_date}.csv".replace(" ", "_"))
    if os.path.exists(exact_path):
        return exact_path
    t_cores = get_core_words(resolve_team_name(team))
    o_cores = get_core_words(resolve_team_name(opponent))
    for fname in os.listdir(CACHE_DIR):
        if not fname.endswith(".csv") or safe_date not in fname:
            continue
        fn_norm = norm_team(fname.replace("_", " ").replace(".csv", ""))
        if all(w in fn_norm for w in t_cores) and all(w in fn_norm for w in o_cores):
            return os.path.join(CACHE_DIR, fname)
    return None

def attach_past_weather(df_match, m_url, m_team, m_date):
    if df_match is None or len(df_match) == 0:
        return df_match
    if "weather_precip" in df_match.columns and "weather_wind" in df_match.columns:
        return df_match
    host_team = m_team
    if m_url and "/match/football/" in m_url:
        try:
            slug = m_url.split("/match/football/")[1].split("/")[0]
            slug_clean = re.sub(r"-[A-Za-z0-9]{8}$", "", slug).replace("-", " ").title()
            if slug_clean:
                host_team = slug_clean
        except Exception:
            pass
    city_past = resolve_team_city(host_team)
    prec_p, gust_p = get_open_meteo_day(city_past, m_date, is_forecast=False)
    df_match["weather_precip"] = prec_p
    df_match["weather_wind"] = gust_p
    return df_match

def fetch_all_matches_for_gui(matches_list, upcoming_match=None, progress_cb=None):
    """Локальный сбор матчей (кэш -> Sofascore -> ESPN -> API Football186) + погода."""
    global _LAST_RAW_RESPONSE
    cleanup_match_cache(max_age_days=75, max_total_mb=50.0)
    upcoming_ctx = extract_upcoming_context(upcoming_match or {})
    loaded_dfs = {}
    logs = []
    total = max(len(matches_list), 1)

    for idx, m in enumerate(matches_list, start=1):
        key = f"{m['slot_id']}_{m['match_idx']}"
        f_date = str(m.get("date", "")).strip()
        safe_date = f_date.replace(".", "-")
        cache_file = os.path.join(CACHE_DIR, f"{m['team']}_{m['opponent']}_{safe_date}.csv".replace(" ", "_"))

        if progress_cb:
            progress_cb(f"[{idx}/{total}] {m['team']} vs {m['opponent']} ({f_date})...")

        _LAST_RAW_RESPONSE = None
        found_cache = find_in_cache(m["team"], m["opponent"], f_date)
        if found_cache:
            try:
                df_res = pd.read_csv(found_cache, sep=";")
                status_msg = "Локальный кэш (0 запросов)"
            except Exception:
                df_res = None
                status_msg = "Ошибка чтения кэша"
        else:
            df_res = None
            status_msg = ""

        if df_res is None or len(df_res) < 10:
            df_res, _, status_msg = fetch_level_1_sofascore(m["team"], m["opponent"], f_date)
        if df_res is None or len(df_res) < 10:
            df_res, _, status_msg = fetch_level_espn(m["team"], m["opponent"], f_date)
        if df_res is None or len(df_res) < 10:
            df_res, _, status_msg = fetch_level_2_apifootball186(m["team"], m["opponent"], f_date)

        if df_res is not None and len(df_res) >= 10:
            df_res = attach_past_weather(df_res, m.get("url", ""), m["team"], f_date)
            try:
                df_res.to_csv(found_cache or cache_file, index=False, sep=";")
            except Exception:
                pass
            loaded_dfs[key] = df_res
            logs.append(f"✓ {key}: {m['team']} vs {m['opponent']} [{status_msg}]")
        else:
            if df_res is None:
                _save_last_raw_error()
            logs.append(f"✗ {key}: {m['team']} vs {m['opponent']} [{status_msg}]")

    return loaded_dfs, upcoming_ctx, logs


