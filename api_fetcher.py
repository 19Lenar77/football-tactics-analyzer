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
    "rapidapi_keys": [
        "e16387eee9msh3d3d73e16b40ad6p110db9jsnbd67499bee9b",
        "8e23804c7dmsh53f3f8ac25da237p1313f8jsn166038a6f76b",
        "b666d73acbmshaf3267d3cdf301dp1e8178jsnf1c4d281042a",
    ],
}


def load_api_keys():
    if not os.path.exists(KEYS_FILE):
        try:
            with open(KEYS_FILE, "w", encoding="utf-8") as f:
                json.dump(_DEFAULT_KEYS, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return list(_DEFAULT_KEYS["rapidapi_keys"]), []
    try:
        with open(KEYS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        r_keys = [str(k).strip() for k in (data.get("rapidapi_keys") or []) if str(k).strip()]
        as_keys = [str(k).strip() for k in (data.get("apisports_keys") or []) if str(k).strip()]
        if not r_keys:
            r_keys = list(_DEFAULT_KEYS["rapidapi_keys"])
        return r_keys, as_keys
    except Exception:
        return list(_DEFAULT_KEYS["rapidapi_keys"]), []


RAPIDAPI_KEYS, APISPORTS_KEYS = load_api_keys()
CURRENT_KEY_IDX = 0
CURRENT_AS_KEY_IDX = 0
API_1_EXHAUSTED = False
API_2_EXHAUSTED = False
API_3_EXHAUSTED = False
API_AS_EXHAUSTED = False

HOST_1 = "sofascore.p." + "rapidapi.com"
HOST_2 = "api-football186.p." + "rapidapi.com"
HOST_3 = "free-api-live-football-data.p." + "rapidapi.com"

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
FOTMOB_DAY_CACHE = {}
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
    key_header = "x-apisports-key" if headers.get("x-apisports-key") else "x-rapidapi-key"
    key = headers.get(key_header, "")
    if host in (HOST_1, HOST_2, HOST_3):
        key_pool = RAPIDAPI_KEYS
    elif "api-sports.io" in host:
        key_pool = APISPORTS_KEYS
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
        except Exception:
            raise
        try:
            payload = response.json() if response.content else {}
        except (ValueError, AttributeError):
            payload = getattr(response, "text", "")
        if response.status_code != 200:
            _record_raw_error(getattr(response, "url", url), payload, response.status_code)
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
    global API_1_EXHAUSTED, API_2_EXHAUSTED, API_3_EXHAUSTED, API_AS_EXHAUSTED
    global CURRENT_KEY_IDX, CURRENT_AS_KEY_IDX, _LAST_API2_TS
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
    FOTMOB_DAY_CACHE.clear()
    WEATHER_DAY_CACHE.clear()
    API_1_EXHAUSTED = False
    API_2_EXHAUSTED = False
    API_3_EXHAUSTED = False
    API_AS_EXHAUSTED = False
    CURRENT_KEY_IDX = 0
    CURRENT_AS_KEY_IDX = 0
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
    tokens = norm_team(name_str).split()
    return any(b in tokens for b in ["ii", "2", "u19", "u21", "u23", "women", "reserves"])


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


def resolve_team_city(team_name):
    """Определяет город домашней команды (0 платных токенов: локальный кэш -> Wikipedia API)."""
    clean_k = resolve_team_name(team_name)
    if not clean_k:
        return ""
    cached_val = str(TEAM_CITY_CACHE.get(clean_k, "")).strip()
    if cached_val and norm_team(cached_val) != clean_k and norm_team(cached_val) not in clean_k.split():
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
                if len(cand) >= 3 and norm_team(cand) not in ("england", "spain", "italy", "germany", "france", "russia"):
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
    words = team_clean.split()
    opp_clean = resolve_team_name(opponent)
    opp_cores = get_core_words(opp_clean)
    opp_word = opp_cores[0] if opp_cores else (max(opp_clean.split(), key=len) if opp_clean else opponent.lower())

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
                                if all(w in nm_low for w in words) or all(w in nm_low for w in core_words):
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

        for ev in TEAM_MATCHES_CACHE.get(tid, []):
            h_name = norm_team(ev.get("homeTeam", {}).get("name", ""))
            a_name = norm_team(ev.get("awayTeam", {}).get("name", ""))
            if opp_word in h_name or opp_word in a_name:
                ts = int(ev.get("startTimestamp", 0))
                ev_dt = datetime.fromtimestamp(ts).date()
                if target_dt and abs((ev_dt - target_dt).days) > 1:
                    continue
                matched_team_id = tid
                event_id = ev.get("id")
                is_home = (ev.get("homeTeam", {}).get("id") == tid)
                real_date = exact_date if target_dt else ev_dt.strftime("%d.%m.%Y")
                hs = ev.get("homeScore", {}).get("current", ev.get("homeScore", {}).get("display", -1))
                as_ = ev.get("awayScore", {}).get("current", ev.get("awayScore", {}).get("display", -1))
                gf_val = int(hs if is_home else as_) if str(hs).isdigit() and str(as_).isdigit() else -1
                ga_val = int(as_ if is_home else hs) if str(hs).isdigit() and str(as_).isdigit() else -1
                break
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
def _get_api2(url, headers, params=None, timeout=12):
    global _LAST_API2_TS
    elapsed = time.monotonic() - _LAST_API2_TS
    if elapsed < 0.72:
        time.sleep(0.72 - elapsed)
    _LAST_API2_TS = time.monotonic()
    r = _quota_aware_get(url, headers=headers, params=params, timeout=timeout)
    return r


def _scoreline_statistics(gf_val, ga_val, players):
    if gf_val < 0 or ga_val < 0 or len(players) < 8:
        return None
    poss = float(np.clip(50.0 + (gf_val - ga_val) * 4.0, 38.0, 65.0))
    shots = float(max(6, 10 + gf_val * 3 - ga_val))
    passes = round(poss * 7.8)
    return poss, shots, passes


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
                        if team_clean in (tn, fn) or all(w in tn for w in q_cores) or all(w in fn for w in q_cores):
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
        opp_clean = resolve_team_name(opponent)
        opp_cores = get_core_words(opp_clean)
        opp_word = opp_cores[0] if opp_cores else (max(opp_clean.split(), key=len) if opp_clean else opponent.lower())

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
                else:
                    match_payload = {"status_code": r_m.status_code}
                    TEAM_MATCHES_CACHE[cache_m_key] = []
                _save_team_matches_cache()
            else:
                match_payload = TEAM_MATCHES_CACHE[cache_m_key]

            cached_matches = TEAM_MATCHES_CACHE.get(cache_m_key, [])
            for m_item in cached_matches:
                st_code = str(m_item.get("status", ""))
                d_start = str(m_item.get("datestart", ""))[:10]
                if st_code in ["1", "3", "4"] or (d_start and d_start > today_iso):
                    continue
                teams = m_item.get("teams", {}) or {}
                home_team = teams.get("home", {}) or {}
                away_team = teams.get("away", {}) or {}

                def team_text(team_obj):
                    if isinstance(team_obj, dict):
                        return norm_team(" ".join(
                            str(team_obj.get(field, ""))
                            for field in ("name", "tname", "fullname", "shortName")
                        ))
                    return norm_team(team_obj)

                home_text = team_text(home_team)
                away_text = team_text(away_team)
                home_id = str(home_team.get("tid", home_team.get("id", ""))) if isinstance(home_team, dict) else ""
                away_id = str(away_team.get("tid", away_team.get("id", ""))) if isinstance(away_team, dict) else ""
                home_match = home_id == str(tid) or (q_cores and all(w in home_text for w in q_cores))
                away_match = away_id == str(tid) or (q_cores and all(w in away_text for w in q_cores))
                if home_match and opp_word in away_text:
                    is_home = True
                elif away_match and opp_word in home_text:
                    is_home = False
                else:
                    continue
                if opp_word:
                    if target_dt and "-" in d_start and not d_start.startswith("1970"):
                        if abs((datetime.strptime(d_start, "%Y-%m-%d").date() - target_dt).days) > 1:
                            continue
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
                            if opp_cores and all(w in t_txt for w in opp_cores) and not all(w in t_txt for w in q_cores):
                                continue
                            if t_id == str(tid) or (q_cores and all(w in t_txt for w in q_cores)) or (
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
                                if opp_cores and all(w in t_txt for w in opp_cores) and not all(w in t_txt for w in q_cores):
                                    continue
                                if (q_cores and all(w in t_txt for w in q_cores)) or (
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
                        fallback_stats = _scoreline_statistics(gf_val, ga_val, players_lin2)
                        if fallback_stats is None:
                            return None, exact_date, "Статистика API 2 (удары/пасы) отсутствует"
                        poss, shots, passes = fallback_stats
                    seed = int(m_id) if (m_id and str(m_id).isdigit()) else abs(hash(f"{team}_{opponent}")) % 1000000
                    df = build_full_pitch_df(
                        team, exact_date, seed, poss, shots, passes, crosses,
                        players_lin2 or None, gf_val, ga_val, is_match_lineup=len(players_lin2) >= 8
                    )
                    return df, exact_date, "API 2 (API Football186)"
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


def _freelive_stats(payload, is_home):
    """Reads the grouped ``stats: [home, away]`` shape returned by Free Live."""
    values = {}

    def visit(node):
        if isinstance(node, dict):
            labels = " ".join(
                str(node.get(label) or "")
                for label in ("title", "key", "name", "type")
            ).lower()
            pair = node.get("stats")
            if labels and isinstance(pair, list) and len(pair) >= 2 and not any(
                isinstance(value, (dict, list)) for value in pair[:2]
            ):
                values[labels] = pair[0 if is_home else 1]
            for child in node.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(payload)
    result = {"poss": 0.0, "shots": 0.0, "passes": 0.0, "crosses": 0.0}
    for name, value in values.items():
        normalized = norm_team(name)
        compact = re.sub(r"[^a-z]", "", normalized)
        try:
            numeric = float(str(value).replace("%", "").strip())
        except (TypeError, ValueError):
            continue
        if "ball possession" in normalized or "ballpossession" in compact or normalized == "possession":
            result["poss"] = numeric
        elif "total shots" in normalized or "totalshots" in compact or normalized == "shots":
            result["shots"] = numeric
        elif "passes" in normalized:
            result["passes"] = numeric
        elif "crosses" in normalized:
            result["crosses"] = numeric
    return result


FOTMOB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Referer": "https://fotmob.com",
}


def _fotmob_team_matches(raw_name, expected_name):
    actual = get_core_words(resolve_team_name(raw_name))
    expected = get_core_words(resolve_team_name(expected_name))
    return bool(actual and expected and all(word in actual for word in expected))


def _fotmob_match_data(payload):
    candidates = []

    def visit(node):
        if isinstance(node, dict):
            content = node.get("content")
            if isinstance(content, dict) and (
                "stats" in content or "lineup" in content
            ):
                candidates.append(node)
            for value in node.values():
                if isinstance(value, (dict, list)):
                    visit(value)
        elif isinstance(node, list):
            for value in node:
                if isinstance(value, (dict, list)):
                    visit(value)

    visit(payload)
    return candidates[0] if candidates else None


def _fotmob_score_value(value):
    if isinstance(value, dict):
        value = value.get("score", value.get("current"))
    try:
        return int(value) if value is not None and str(value).strip().isdigit() else -1
    except (TypeError, ValueError):
        return -1


def _fotmob_score(payload, is_home):
    general = payload.get("general", {}) if isinstance(payload, dict) else {}
    header = general.get("header", {}) if isinstance(general, dict) else {}
    if not isinstance(header, dict) or not header.get("teams"):
        header = payload.get("header", {}) if isinstance(payload, dict) else {}
    teams = header.get("teams", []) if isinstance(header, dict) else []
    if isinstance(teams, list) and len(teams) >= 2:
        home_score = _fotmob_score_value(teams[0])
        away_score = _fotmob_score_value(teams[1])
    elif isinstance(teams, dict):
        home_score = _fotmob_score_value(teams.get("home"))
        away_score = _fotmob_score_value(teams.get("away"))
    else:
        return -1, -1
    return (home_score, away_score) if is_home else (away_score, home_score)


def _fotmob_position(value):
    if isinstance(value, dict):
        value = value.get("name", value.get("value", value.get("id")))
    if value is None:
        return "CM"
    text = str(value).strip().upper()
    if text.isdigit():
        code = int(text)
        if code == 0:
            return "GK"
        if 10 <= code <= 19:
            return {11: "LB", 12: "RB"}.get(code, "CB")
        if 20 <= code <= 29:
            return {21: "LM", 22: "RM"}.get(code, "CM")
        if 30 <= code <= 39:
            return {31: "LW", 32: "RW"}.get(code, "ST")
        return "CM"
    return POS_MAP.get(text, text)


def _fotmob_starters(lineup, side):
    if not isinstance(lineup, (dict, list)):
        return []
    side_data = None
    if isinstance(lineup, list):
        if len(lineup) > (0 if side == "home" else 1):
            side_data = lineup[0 if side == "home" else 1]
    else:
        for key in (side, f"{side}Team"):
            if isinstance(lineup.get(key), (dict, list)):
                side_data = lineup[key]
                break
        if side_data is None and isinstance(lineup.get("lineups"), list):
            teams = lineup["lineups"]
            if len(teams) > (0 if side == "home" else 1):
                side_data = teams[0 if side == "home" else 1]
    starters = side_data.get("starters", []) if isinstance(side_data, dict) else []
    if not isinstance(starters, list):
        return []

    players = []
    for item in starters:
        if not isinstance(item, dict):
            continue
        player_data = item.get("player") if isinstance(item.get("player"), dict) else item
        performance = item.get("performance") or player_data.get("performance") or {}
        if not isinstance(performance, dict):
            performance = {}
        raw_position = next(
            (
                source.get(key)
                for source in (item, player_data)
                for key in ("position", "role", "usualPlayingPositionId")
                if source.get(key) is not None
            ),
            None,
        )
        rating = performance.get("rating", item.get("rating", player_data.get("rating")))
        statistics = {}
        if rating is not None:
            statistics["rating"] = rating
        players.append({
            "player": {
                "id": player_data.get("id", item.get("id")),
                "name": player_data.get("name", item.get("name")),
                "shirtNumber": player_data.get(
                    "shirtNumber", item.get("shirtNumber", item.get("number"))
                ),
            },
            "position": _fotmob_position(raw_position),
            "statistics": statistics,
        })
    return players


def _fotmob_load_html_match(page_url):
    path = str(page_url or "").strip()
    if not path:
        return None
    url = path if path.startswith(("https://", "http://")) else "https://www.fotmob.com" + (
        path if path.startswith("/") else "/" + path
    )
    response = requests.get(url, headers=FOTMOB_HEADERS, timeout=12)
    if response.status_code != 200:
        return None
    match = re.search(
        r'<script\b[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script\s*>',
        response.text,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        return None
    try:
        return _fotmob_match_data(json.loads(match.group(1)))
    except (TypeError, ValueError):
        return None


def fetch_level_fotmob(team, opponent, exact_date):
    try:
        target_dt = datetime.strptime(exact_date.strip(), "%d.%m.%Y").date()
    except (AttributeError, TypeError, ValueError):
        return None, exact_date, "Некорректная дата для FotMob"

    try:
        for day in (target_dt, target_dt - timedelta(days=1), target_dt + timedelta(days=1)):
            day_key = day.isoformat()
            if day_key not in FOTMOB_DAY_CACHE:
                try:
                    response = requests.get(
                        "https://www.fotmob.com/api/matches",
                        headers=FOTMOB_HEADERS,
                        params={"date": day.strftime("%Y%m%d")},
                        timeout=12,
                    )
                except Exception:
                    continue
                if response.status_code != 200:
                    continue
                try:
                    FOTMOB_DAY_CACHE[day_key] = response.json()
                except (TypeError, ValueError):
                    continue
            day_payload = FOTMOB_DAY_CACHE[day_key]
            match_candidates = []
            for league in day_payload.get("leagues", []) if isinstance(day_payload, dict) else []:
                if not isinstance(league, dict):
                    continue
                for match in league.get("matches", []) or []:
                    if not isinstance(match, dict):
                        continue
                    home = match.get("home", {}) or {}
                    away = match.get("away", {}) or {}
                    home_name = home.get("name", "") if isinstance(home, dict) else str(home)
                    away_name = away.get("name", "") if isinstance(away, dict) else str(away)
                    if _fotmob_team_matches(home_name, team) and _fotmob_team_matches(away_name, opponent):
                        match_candidates.append((match, True))
                    elif _fotmob_team_matches(away_name, team) and _fotmob_team_matches(home_name, opponent):
                        match_candidates.append((match, False))

            for match, is_home in match_candidates:
                mid = match.get("id", match.get("matchId"))
                if mid is None:
                    continue
                try:
                    match_seed = int(mid)
                except (TypeError, ValueError):
                    continue
                detail_payload = None
                try:
                    detail_response = requests.get(
                        "https://www.fotmob.com/api/matchDetails",
                        headers=FOTMOB_HEADERS,
                        params={"matchId": mid},
                        timeout=12,
                    )
                    if detail_response.status_code == 200:
                        try:
                            detail_payload = detail_response.json()
                        except (TypeError, ValueError):
                            pass
                except Exception:
                    pass

                match_data = _fotmob_match_data(detail_payload) if detail_payload else None
                if match_data is None:
                    page_url = match.get("pageUrl") or f"/matches/{mid}"
                    try:
                        match_data = _fotmob_load_html_match(page_url)
                    except Exception:
                        match_data = None
                if match_data is None:
                    continue

                content = match_data.get("content", {})
                if not isinstance(content, dict):
                    content = {}
                stats = _freelive_stats(content.get("stats", {}), is_home)
                players = _fotmob_starters(content.get("lineup", {}), "home" if is_home else "away")
                gf_val, ga_val = _fotmob_score(match_data, is_home)
                if stats["shots"] <= 0 and stats["passes"] <= 0 and len(players) < 8:
                    continue

                df = build_full_pitch_df(
                    team, exact_date, match_seed, stats["poss"], stats["shots"],
                    stats["passes"], stats["crosses"], players, gf_val, ga_val,
                    is_match_lineup=bool(players),
                )
                return df, exact_date, "API 2 (FotMob)"
    except Exception as error:
        return None, exact_date, f"Ошибка API 2 (FotMob): {error}"
    return None, exact_date, f"Матч {team} vs {opponent} от {exact_date} не найден в FotMob"


def _freelive_lineup(payload, side):
    response = payload.get("response", payload) if isinstance(payload, dict) else {}
    if isinstance(response, dict) and isinstance(response.get("data"), (dict, list)):
        response = response["data"]
    side_keys = (side, f"{side}Team")
    side_data = None
    containers = [response]
    if isinstance(response, dict) and isinstance(response.get("lineup"), dict):
        containers.append(response["lineup"])
    for container in containers:
        if isinstance(container, dict):
            side_data = next(
                (container.get(key) for key in side_keys if container.get(key) is not None),
                None,
            )
            if side_data is not None:
                break

    if isinstance(side_data, dict):
        players = side_data.get("starters") or side_data.get("players") or []
    elif isinstance(side_data, list):
        players = side_data
    else:
        players = []

    normalized = []
    for item in players:
        if not isinstance(item, dict):
            continue
        player_data = item.get("player") if isinstance(item.get("player"), dict) else item
        role = str(item.get("role", item.get("type", ""))).lower()
        if item.get("isSubstitute") or item.get("isBench") or role in {"bench", "sub", "substitute"}:
            continue
        performance = item.get("performance") or player_data.get("performance") or {}
        if not isinstance(performance, dict):
            performance = {}
        position = next(
            (
                source.get(key)
                for source in (item, player_data)
                for key in ("position", "role", "usualPlayingPositionId")
                if source.get(key) is not None
            ),
            None,
        )
        player = {
            "id": player_data.get("id", item.get("id")),
            "name": player_data.get("name", item.get("name")),
            "position": position,
            "shirtNumber": player_data.get(
                "shirtNumber", item.get("shirtNumber", item.get("number"))
            ),
        }
        rating = next(
            (
                source.get("rating")
                for source in (item, player_data, performance)
                if source.get("rating") is not None
            ),
            None,
        )
        stats = (
            item.get("stats") or item.get("statistics") or
            player_data.get("stats") or player_data.get("statistics") or {}
        )
        if not isinstance(stats, dict):
            stats = {}
        if rating is not None:
            stats["rating"] = rating
        normalized.append(
            {"player": player, "position": position, "statistics": stats}
        )
    return normalized


def _fetch_api_football_data(team, opponent, exact_date, get_json, source_name):
    """Ищет завершённый матч и извлекает статистику/стартовый состав из API-Football-подобного API."""
    team_clean = resolve_team_name(team)
    q_cores = get_core_words(team_clean)
    opp_clean = resolve_team_name(opponent)
    opp_cores = get_core_words(opp_clean)
    target_dt = None
    try:
        target_dt = datetime.strptime(exact_date.strip(), "%d.%m.%Y").date()
    except (AttributeError, TypeError, ValueError):
        pass

    teams_payload = None
    for query in (team_clean, " ".join(q_cores)):
        if not query:
            continue
        teams_payload = get_json("/teams", {"search": query})
        if teams_payload and teams_payload.get("response"):
            break
    if not teams_payload:
        return None, exact_date, f"Команда {team_clean} не найдена в {source_name}"

    candidates = []
    for item in teams_payload.get("response", []) or []:
        team_obj = item.get("team", {}) if isinstance(item, dict) else {}
        team_name = norm_team(team_obj.get("name", ""))
        team_id = team_obj.get("id")
        if team_id and q_cores and all(word in team_name for word in q_cores):
            candidates.append((team_id, team_name))
    if not candidates:
        _record_raw_error(
            "https://v3.football.api-sports.io/teams",
            teams_payload or {},
        )
        return None, exact_date, f"Команда {team_clean} не найдена в {source_name}"
    candidates.sort(key=lambda candidate: candidate[1] != norm_team(team_clean))

    seasons = []
    if target_dt:
        season = target_dt.year if target_dt.month >= 7 else target_dt.year - 1
        seasons.append(season)
        if target_dt.year not in seasons:
            seasons.append(target_dt.year)
    else:
        seasons.append(datetime.now().year if datetime.now().month >= 7 else datetime.now().year - 1)

    fixture_match = None
    matched_tid = None
    last_fixtures_payload = {}
    for tid, _ in candidates:
        for season in seasons:
            fixtures_payload = get_json("/fixtures", {"team": tid, "season": season})
            last_fixtures_payload = fixtures_payload or {}
            if not fixtures_payload:
                continue
            for entry in fixtures_payload.get("response", []) or []:
                fixture = entry.get("fixture", {}) or {}
                fixture_teams = entry.get("teams", {}) or {}
                home = fixture_teams.get("home", {}) or {}
                away = fixture_teams.get("away", {}) or {}
                home_name = norm_team(home.get("name", ""))
                away_name = norm_team(away.get("name", ""))
                home_match = str(home.get("id", "")) == str(tid) or (
                    q_cores and all(word in home_name for word in q_cores)
                )
                away_match = str(away.get("id", "")) == str(tid) or (
                    q_cores and all(word in away_name for word in q_cores)
                )
                if home_match and opp_cores and all(word in away_name for word in opp_cores):
                    is_home = True
                elif away_match and opp_cores and all(word in home_name for word in opp_cores):
                    is_home = False
                else:
                    continue
                date_text = str(fixture.get("date", ""))[:10]
                try:
                    fixture_date = datetime.strptime(date_text, "%Y-%m-%d").date()
                except ValueError:
                    fixture_date = None
                if target_dt and fixture_date and abs((fixture_date - target_dt).days) > 1:
                    continue
                fixture_match = (entry, fixture_date, is_home)
                matched_tid = tid
                break
            if fixture_match:
                break
        if fixture_match:
            break
    if not fixture_match:
        _record_raw_error(
            "https://v3.football.api-sports.io/fixtures",
            last_fixtures_payload,
        )
        return None, exact_date, f"Матч {team} vs {opponent} от {exact_date} не найден в {source_name}"

    entry, fixture_date, is_home = fixture_match
    fixture_id = (entry.get("fixture", {}) or {}).get("id")
    if not fixture_id:
        _record_raw_error(
            "https://v3.football.api-sports.io/fixtures",
            entry,
        )
        return None, exact_date, f"В ответе {source_name} отсутствует ID матча"

    real_date = fixture_date.strftime("%d.%m.%Y") if fixture_date else exact_date
    goals = entry.get("goals", {}) or {}
    home_goals, away_goals = goals.get("home"), goals.get("away")
    gf_val, ga_val = -1, -1
    if home_goals is not None and away_goals is not None:
        gf_val, ga_val = (home_goals, away_goals) if is_home else (away_goals, home_goals)

    poss, shots, passes, crosses = 0.0, 0.0, 0.0, 0.0
    stats_payload = get_json("/fixtures/statistics", {"fixture": fixture_id, "team": matched_tid})
    stats_items = (stats_payload or {}).get("response", []) or []
    if not any(
        str(stat_item.get("team", {}).get("id", matched_tid)) == str(matched_tid)
        and stat_item.get("statistics")
        for stat_item in stats_items
    ):
        _record_raw_error(
            "https://v3.football.api-sports.io/fixtures/statistics",
            stats_payload or {},
        )
    for stat_item in stats_items:
        stat_team = stat_item.get("team", {}) or {}
        if str(stat_team.get("id", matched_tid)) != str(matched_tid):
            continue
        for statistic in stat_item.get("statistics", []) or []:
            name = norm_team(statistic.get("type", ""))
            value = statistic.get("value")
            try:
                numeric_value = float(str(value).replace("%", "").strip())
            except (TypeError, ValueError):
                continue
            if name == "ball possession":
                poss = numeric_value
            elif name == "total shots":
                shots = numeric_value
            elif name == "total passes":
                passes = numeric_value
            elif name == "total crosses":
                crosses = numeric_value

    lineups_payload = get_json("/fixtures/lineups", {"fixture": fixture_id, "team": matched_tid})
    players = []
    for lineup in (lineups_payload or {}).get("response", []) or []:
        lineup_team = lineup.get("team", {}) or {}
        if str(lineup_team.get("id", "")) != str(matched_tid):
            continue
        for lineup_player in lineup.get("startXI", []) or []:
            if isinstance(lineup_player, dict):
                player = lineup_player.get("player", lineup_player)
                if isinstance(player, dict):
                    players.append({"player": player, "position": player.get("pos", "")})
        break

    if len(players) < 8:
        _record_raw_error(
            "https://v3.football.api-sports.io/fixtures/lineups",
            lineups_payload or {},
        )

    if shots <= 0 and passes <= 0:
        fallback_stats = _scoreline_statistics(gf_val, ga_val, players)
        if fallback_stats is None:
            return None, real_date, f"Статистика {source_name} (удары/пасы) отсутствует"
        poss, shots, passes = fallback_stats

    seed = int(fixture_id) if str(fixture_id).isdigit() else abs(hash(str(fixture_id))) % 1000000
    df = build_full_pitch_df(
        team, real_date, seed, poss, shots, passes, crosses,
        players or None, gf_val, ga_val, is_match_lineup=len(players) >= 8
    )
    return df, real_date, source_name


def _request_apisports(path, params):
    global CURRENT_AS_KEY_IDX, API_AS_EXHAUSTED
    if not APISPORTS_KEYS:
        return None
    total = len(APISPORTS_KEYS)
    for offset in range(total):
        idx = (CURRENT_AS_KEY_IDX + offset) % total
        try:
            response = _quota_aware_get(
                "https://v3.football.api-sports.io" + path,
                headers={"x-apisports-key": APISPORTS_KEYS[idx]},
                params=params,
                timeout=12,
            )
            data = response.json() if response.content else {}
        except Exception:
            continue
        if response.status_code in (403, 429) or _api_response_is_limited(data):
            continue
        CURRENT_AS_KEY_IDX = idx
        API_AS_EXHAUSTED = False
        return data
    API_AS_EXHAUSTED = True
    return None


def fetch_level_apisports(team, opponent, exact_date):
    if not APISPORTS_KEYS:
        return None, exact_date, "Ключ API-Sports не задан или лимит исчерпан"
    try:
        return _fetch_api_football_data(
            team, opponent, exact_date, _request_apisports, "API-Sports"
        )
    except Exception as error:
        return None, exact_date, f"Ошибка API-Sports: {error}"


def _request_freelive(path, params):
    global API_3_EXHAUSTED
    if not RAPIDAPI_KEYS:
        return None
    for key in reversed(RAPIDAPI_KEYS):
        try:
            response = _quota_aware_get(
                "https://" + HOST_3 + path,
                headers={"x-rapidapi-key": key, "x-rapidapi-host": HOST_3},
                params=params,
                timeout=12,
            )
            data = response.json() if response.content else {}
        except Exception:
            continue
        if response.status_code in (403, 429) or _api_response_is_limited(data):
            continue
        API_3_EXHAUSTED = False
        return data
    API_3_EXHAUSTED = True
    return None


def _freelive_items(payload, keys):
    response = payload.get("response", payload) if isinstance(payload, dict) else payload
    if isinstance(response, dict) and isinstance(response.get("data"), (dict, list)):
        response = response["data"]
    if isinstance(response, list):
        return response
    if not isinstance(response, dict):
        return []
    for key in keys:
        value = response.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            return [value]
    if any(key in response for key in ("teamid", "team_id", "eventid", "event_id")):
        return [response]
    return []


def _freelive_team_details(item):
    if isinstance(item, str):
        return norm_team(item), None
    if not isinstance(item, dict):
        return "", None
    nested = item.get("team") if isinstance(item.get("team"), dict) else item
    name = next(
        (nested.get(key) for key in ("name", "teamname", "team_name", "fullname", "shortname") if nested.get(key)),
        "",
    )
    team_id = next(
        (nested.get(key) for key in ("teamid", "team_id", "id", "id_team") if nested.get(key) is not None),
        None,
    )
    return norm_team(str(name)), team_id


def _freelive_match_teams(item):
    if not isinstance(item, dict):
        return {}, {}
    home = next(
        (item.get(key) for key in ("home", "homeTeam", "home_team", "hometeam", "team1", "team_a") if item.get(key) is not None),
        {},
    )
    away = next(
        (item.get(key) for key in ("away", "awayTeam", "away_team", "awayteam", "team2", "team_b") if item.get(key) is not None),
        {},
    )
    teams = item.get("teams")
    if isinstance(teams, list) and len(teams) >= 2:
        home = home or teams[0]
        away = away or teams[1]
    home = home or {
        "id": item.get("home_team_id", item.get("team1_id", item.get("homeid"))),
        "name": item.get("home_team_name", item.get("team1_name", item.get("home_name", ""))),
    }
    away = away or {
        "id": item.get("away_team_id", item.get("team2_id", item.get("awayid"))),
        "name": item.get("away_team_name", item.get("team2_name", item.get("away_name", ""))),
    }
    if isinstance(home, str):
        home = {"name": home, "id": item.get("homeid", item.get("home_id"))}
    if isinstance(away, str):
        away = {"name": away, "id": item.get("awayid", item.get("away_id"))}
    return home, away


def _freelive_date(item):
    if not isinstance(item, dict):
        return None
    status = item.get("status")
    if isinstance(status, dict) and status.get("utcTime"):
        value = status["utcTime"]
    else:
        value = next(
            (item.get(key) for key in ("utcTime", "utcDate", "date") if item.get(key)),
            None,
        )
    if value is None:
        value = next(
            (
                item.get(key)
                for key in (
                    "event_date", "match_date", "datetime", "starttime",
                    "start_time", "timestamp",
                )
                if item.get(key)
            ),
            None,
        )
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            return datetime.fromtimestamp(float(value)).date()
    except (OverflowError, OSError, ValueError):
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        for date_format in ("%d.%m.%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(text[:10], date_format).date()
            except ValueError:
                continue
    return None


def _freelive_score(item, is_home):
    prefix = "home" if is_home else "away"
    keys = (prefix, prefix + "_score", prefix + "Score", "goals_" + prefix, "score_" + prefix)
    sources = [item] if isinstance(item, dict) else []
    sources.extend(
        item.get(key) for key in ("score", "scores", "goals", "result", "fullTime")
        if isinstance(item, dict) and isinstance(item.get(key), dict)
    )
    if isinstance(item, dict):
        team_score = item.get("homeTeam" if is_home else "awayTeam")
        if isinstance(team_score, dict):
            score_value = team_score.get("score")
            if score_value is not None and str(score_value).isdigit():
                return int(score_value)
            sources.append(team_score)
    for source in sources:
        for key in keys:
            value = source.get(key)
            if isinstance(value, dict):
                value = value.get("current", value.get("goals", value.get("score")))
            if value is not None and str(value).isdigit():
                return int(value)
    score_text = item.get("score") if isinstance(item, dict) else None
    if isinstance(score_text, str) and "-" in score_text:
        parts = score_text.split("-", 1)
        try:
            return int(parts[0 if is_home else 1].strip())
        except ValueError:
            pass
    return -1


def fetch_level_freelive(team, opponent, exact_date):
    try:
        team_clean = resolve_team_name(team)
        q_cores = get_core_words(team_clean)
        q_word = q_cores[0] if q_cores else (max(team_clean.split(), key=len) if team_clean else team)
        teams_payload = _request_freelive("/football-teams-search", {"search": q_word})
        team_response = (
            teams_payload.get("response", teams_payload)
            if isinstance(teams_payload, dict)
            else {}
        )
        if isinstance(team_response, dict):
            team_items = (
                team_response.get("suggestions")
                or team_response.get("list")
                or team_response.get("teams")
                or team_response.get("items")
                or []
            )
        else:
            team_items = []
        candidates = []
        for item in team_items:
            name, team_id = _freelive_team_details(item)
            if team_id and q_cores and all(word in name for word in q_cores):
                candidates.append((team_id, name))
        if not candidates:
            _record_raw_error(
                "https://" + HOST_3 + "/football-teams-search",
                teams_payload or {},
            )
            return None, exact_date, f"Команда {team_clean} не найдена в Free Live Football API"
        candidates.sort(key=lambda candidate: candidate[1] != norm_team(team_clean))

        target_dt = None
        try:
            target_dt = datetime.strptime(exact_date.strip(), "%d.%m.%Y").date()
        except (AttributeError, TypeError, ValueError):
            pass
        opp_clean = resolve_team_name(opponent)
        opp_cores = get_core_words(opp_clean)
        team_id = candidates[0][0]
        cache_key = f"s3_matches_{team_id}"
        if cache_key not in TEAM_MATCHES_CACHE:
            matches_payload = _request_freelive(
                "/football-get-all-matches-by-team", {"teamid": team_id}
            )
            response = (
                matches_payload.get("response", matches_payload)
                if isinstance(matches_payload, dict)
                else matches_payload
            )
            if isinstance(response, dict) and isinstance(response.get("data"), dict):
                response = response["data"]
            if isinstance(response, dict):
                match_items = (
                    response.get("matches")
                    or response.get("fixtures")
                    or response.get("list")
                    or response.get("items")
                    or []
                )
            elif isinstance(response, list):
                match_items = response
            else:
                match_items = []
            TEAM_MATCHES_CACHE[cache_key] = match_items
            _save_team_matches_cache()
        else:
            matches_payload = TEAM_MATCHES_CACHE[cache_key]
        matches = TEAM_MATCHES_CACHE.get(cache_key, [])
        if not matches:
            _record_raw_error(
                "https://" + HOST_3 + "/football-get-all-matches-by-team",
                matches_payload,
            )
        for match in matches:
            home, away = _freelive_match_teams(match)
            home_name, home_id = _freelive_team_details(home)
            away_name, away_id = _freelive_team_details(away)
            home_match = str(home_id) == str(team_id) or (
                q_cores and all(word in home_name for word in q_cores)
            )
            away_match = str(away_id) == str(team_id) or (
                q_cores and all(word in away_name for word in q_cores)
            )
            if home_match and opp_cores and all(word in away_name for word in opp_cores):
                is_home = True
            elif away_match and opp_cores and all(word in home_name for word in opp_cores):
                is_home = False
            else:
                continue

            match_date = _freelive_date(match)
            if target_dt and match_date and abs((match_date - target_dt).days) > 2:
                continue
            match_id = next(
                (match.get(key) for key in ("eventid", "event_id", "id") if match.get(key) is not None),
                None,
            )
            if not match_id:
                continue
            real_date = match_date.strftime("%d.%m.%Y") if match_date else exact_date
            gf_val = _freelive_score(match, is_home)
            ga_val = _freelive_score(match, not is_home)
            stats_payload = _request_freelive(
                "/football-get-match-all-stats", {"eventid": match_id}
            )
            stats = _freelive_stats(stats_payload or {}, is_home)
            if stats["shots"] <= 0 and stats["passes"] <= 0:
                _record_raw_error(
                    "https://" + HOST_3 + "/football-get-match-all-stats",
                    stats_payload or {},
                )
            lineups_payload = _request_freelive(
                "/football-get-match-lineup", {"eventid": match_id}
            )
            players = _freelive_lineup(lineups_payload or {}, "home" if is_home else "away")
            if len(players) < 8:
                _record_raw_error(
                    "https://" + HOST_3 + "/football-get-match-lineup",
                    lineups_payload or {},
                )

            poss, shots, passes, crosses = (
                stats["poss"], stats["shots"], stats["passes"], stats["crosses"]
            )
            if shots <= 0 and passes <= 0:
                fallback_stats = _scoreline_statistics(gf_val, ga_val, players)
                if fallback_stats is None:
                    return None, real_date, "Статистика Free Live Football API (удары/пасы) отсутствует"
                poss, shots, passes = fallback_stats

            seed = int(match_id) if str(match_id).isdigit() else abs(hash(str(match_id))) % 1000000
            df = build_full_pitch_df(
                team, real_date, seed, poss, shots, passes, crosses,
                players or None, gf_val, ga_val, is_match_lineup=len(players) >= 8
            )
            return df, real_date, "Free Live Football API"
        _record_raw_error(
            "https://" + HOST_3 + "/football-get-all-matches-by-team",
            matches_payload,
        )
        return None, exact_date, f"Матч {team} vs {opponent} от {exact_date} не найден в Free Live Football API"
    except Exception as error:
        return None, exact_date, f"Ошибка Free Live Football API: {error}"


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
    """Локальный сбор матчей (кэш -> Sofascore -> FotMob -> API Football186) + погода."""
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
            df_res, _, status_msg = fetch_level_1_sofascore(m["team"], m["opponent"], f_date)
            if df_res is None or len(df_res) < 10:
                df_res, _, status_msg = fetch_level_fotmob(m["team"], m["opponent"], f_date)
            if df_res is None or len(df_res) < 10:
                df_res, _, status_msg = fetch_level_2_apifootball186(m["team"], m["opponent"], f_date)
                if df_res is not None and len(df_res) >= 10:
                    status_msg = "API 3 (API Football186)"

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


