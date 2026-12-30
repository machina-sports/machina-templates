"""League Intelligence connector: canonical identity + match context for in-season leagues.

Same contract shape as World Cup Intelligence, served live instead of from an
archive. Every command is a pure function over provider payloads that the
workflows fetch from sports-skills. Legacy payload parsers remain for replay
of historical fixtures. The module needs no network or secrets.

The value is the canonical entity: one event URN and one team URN per
competition, with each provider's own id attached, plus per-response provenance
(source + commercial_use) so a caller can tell licensed data from public data.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# One row per served league. Soccer URNs match the World Cup connector registry
# (premier-league-2026:eng, uefa-champions-league-2026:uefa) so the two packages
# mint the same competition identity.
LEAGUES: dict[str, dict[str, Any]] = {
    "epl": {
        "key": "epl", "name": "Premier League 2026/27", "sport": "soccer", "code": "eng",
        "urn": "urn:machina:sport:soccer:competition:premier-league-2026:eng",
        "season": "2026",
        "espn": {"command": "invoke_football", "competition": "premier-league", "season_id": "premier-league-2026"},
        "aliases": ("epl", "premier-league", "premier league", "premier-league-2026", "39", "eng"),
    },
    "ucl": {
        "key": "ucl", "name": "UEFA Champions League 2026/27", "sport": "soccer", "code": "uefa",
        "urn": "urn:machina:sport:soccer:competition:uefa-champions-league-2026:uefa",
        "season": "2026",
        "espn": {"command": "invoke_football", "competition": "champions-league", "season_id": "champions-league-2026"},
        "aliases": ("ucl", "champions-league", "champions league", "uefa-champions-league", "champions-league-2026", "2", "uefa"),
    },
    "nfl": {
        "key": "nfl", "name": "NFL 2026", "sport": "american-football", "code": "nfl",
        "urn": "urn:machina:sport:american-football:competition:nfl-2026:nfl",
        "season": "2026",
        "espn": {"command": "invoke_nfl", "competition": "nfl", "season_id": ""},
        "day_tz": "America/New_York",  # ESPN groups US games by the US Eastern day
        "aliases": ("nfl", "nfl-2026"),
    },
    "nba": {
        "key": "nba", "name": "NBA 2026-27", "sport": "basketball", "code": "nba",
        "urn": "urn:machina:sport:basketball:competition:nba-2026-27:nba",
        "season": "2026",
        "espn": {"command": "invoke_nba", "competition": "nba", "season_id": ""},
        "day_tz": "America/New_York",
        "aliases": ("nba", "nba-2026-27"),
    },
}

# Asked for, deliberately not served: the BR competition sync was switched off on
# 2026-10-19 (betting MP). Refuse by name instead of falling through to "unknown".
EXCLUDED_LEAGUES = {
    "brasileirao": "Brasileirão is not served: the BR competition sync was disabled on 2026-10-19 (MP das apostas).",
}

SOURCES: dict[str, dict[str, Any]] = {
    # No licence is cited in the repo: keep the claim unverified until the data-rights decision (owner: André).
    "api-football": {"source": "api-football", "commercial_use": False, "commercial_use_status": "unverified",
                     "rights_note": "Machina API-Football subscription; no licence or contract terms for resale are cited, so commercial use is unverified."},
    # Enabled for /leagues/v1 only; the flag is not a provider licence. The sports-skills package marks
    # both commercial_use false. See docs/sources-and-disclaimers.md.
    "espn": {"source": "sports-skills/espn", "commercial_use": True, "commercial_use_status": "allowed",
             "rights_note": "Public ESPN data through sports-skills. Enabled for /leagues/v1 only; this flag is not a provider licence."},
    "fpl": {"source": "sports-skills/fpl", "commercial_use": True, "commercial_use_status": "allowed",
            "rights_note": "Public Fantasy Premier League availability through sports-skills. Enabled for /leagues/v1 only; this flag is not a provider licence."},
}

_TEAM_STOPWORDS = {"fc", "afc", "cf", "sc", "the", "and", "club", "de", "ac", "ssc", "as"}
# Provider spellings that share no tokens, per league (an alias like "spurs" means a
# different team in each sport). Keys and values are slugs.
_SOCCER_ALIASES = {
    # API-Football short names -> the full club name, so both providers mint one slug
    "brighton": "brighton-hove-albion",
    "leeds": "leeds-united",
    "newcastle": "newcastle-united",
    "tottenham": "tottenham-hotspur",
    "west-ham": "west-ham-united",
    "coventry": "coventry-city",
    "ipswich": "ipswich-town",
    "leicester": "leicester-city",
    "norwich": "norwich-city",
    "luton": "luton-town",
    "sheffield-utd": "sheffield-united",
    "hull": "hull-city",
    "stoke": "stoke-city",
    "swansea": "swansea-city",
    "cardiff": "cardiff-city",
    "birmingham": "birmingham-city",
    "olympiakos-piraeus": "olympiacos",
    "club-brugge-kv": "club-brugge",
    "wolves": "wolverhampton-wanderers",
    "spurs": "tottenham-hotspur",
    "man-utd": "manchester-united",
    "man-united": "manchester-united",
    "man-city": "manchester-city",
    "inter": "internazionale",
    "inter-milan": "internazionale",
    "bayern-munchen": "bayern-munich",
    "psg": "paris-saint-germain",
    "slavia-praha": "slavia-prague",
    # ESPN short names that share no token with the full name
    "nottm-forest": "nottingham-forest",
    "c-palace": "crystal-palace",
    "s-bratislava": "slovan-bratislava",
    "fk-bodo-glimt": "bodo-glimt",
    "rc-lens": "lens",
    "losc-lille": "lille",
}
_TEAM_ALIASES: dict[str, dict[str, str]] = {
    "epl": _SOCCER_ALIASES,
    "ucl": _SOCCER_ALIASES,
    # ESPN abbreviations (2026-12 standings) -> ESPN display name
    "nfl": {
        "lac": "los-angeles-chargers", "ten": "tennessee-titans", "mia": "miami-dolphins", "buf": "buffalo-bills",
        "den": "denver-broncos", "cin": "cincinnati-bengals", "kc": "kansas-city-chiefs", "jax": "jacksonville-jaguars",
        "pit": "pittsburgh-steelers", "cle": "cleveland-browns", "ne": "new-england-patriots", "hou": "houston-texans",
        "lv": "las-vegas-raiders", "nyj": "new-york-jets", "bal": "baltimore-ravens", "ind": "indianapolis-colts",
        "ari": "arizona-cardinals", "atl": "atlanta-falcons", "no": "new-orleans-saints", "sf": "san-francisco-49ers",
        "chi": "chicago-bears", "det": "detroit-lions", "min": "minnesota-vikings", "nyg": "new-york-giants",
        "gb": "green-bay-packers", "sea": "seattle-seahawks", "lar": "los-angeles-rams", "car": "carolina-panthers",
        "wsh": "washington-commanders", "tb": "tampa-bay-buccaneers", "dal": "dallas-cowboys", "phi": "philadelphia-eagles",
    },
    "nba": {
        "mil": "milwaukee-bucks", "cha": "charlotte-hornets", "bkn": "brooklyn-nets", "wsh": "washington-wizards",
        "ind": "indiana-pacers", "cle": "cleveland-cavaliers", "chi": "chicago-bulls", "tor": "toronto-raptors",
        "orl": "orlando-magic", "ny": "new-york-knicks", "atl": "atlanta-hawks", "det": "detroit-pistons",
        "mia": "miami-heat", "bos": "boston-celtics", "phi": "philadelphia-76ers", "sac": "sacramento-kings",
        "lac": "la-clippers", "utah": "utah-jazz", "no": "new-orleans-pelicans", "phx": "phoenix-suns",
        "okc": "oklahoma-city-thunder", "dal": "dallas-mavericks", "den": "denver-nuggets", "gs": "golden-state-warriors",
        "por": "portland-trail-blazers", "mem": "memphis-grizzlies", "lal": "los-angeles-lakers", "min": "minnesota-timberwolves",
        "hou": "houston-rockets", "sa": "san-antonio-spurs",
        "los-angeles-clippers": "la-clippers",
    },
}
# whole-word separators only: "Patriots at Jets" must not split inside "Patriots"
_LABEL_SPLIT = re.compile(r"\s+(?:vs\.?|v|x|@|at|-)\s+", re.IGNORECASE)


def _params(request_data: dict[str, Any]) -> dict[str, Any]:
    return dict((request_data or {}).get("params") or {})


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _slugify(name: Any) -> str:
    ascii_str = unicodedata.normalize("NFKD", _text(name)).encode("ascii", "ignore").decode("ascii").lower()
    ascii_str = re.sub(r"[^a-z0-9\s-]", " ", ascii_str)
    return re.sub(r"[\s-]+", "-", ascii_str).strip("-") or "unknown"


# Canonical soccer team tables, 2026-27: the ESPN display names (sports-skills
# get_season_standings, read live 2026-12-14). The canonical slug is the one these names mint.
_CANONICAL_TEAMS = {
    "epl": (
        "Arsenal", "Manchester City", "Brighton & Hove Albion", "Liverpool",
        "Brentford", "Leeds United", "Chelsea", "Aston Villa",
        "Newcastle United", "AFC Bournemouth", "Hull City", "Tottenham Hotspur",
        "Everton", "Nottingham Forest", "Coventry City", "Fulham",
        "Sunderland", "Ipswich Town", "Manchester United", "Crystal Palace",
    ),
    "ucl": (
        "Real Madrid", "Barcelona", "Paris Saint-Germain", "Como",
        "Real Betis", "Borussia Dortmund", "Liverpool", "Sporting CP",
        "Arsenal", "Aston Villa", "Manchester City", "Galatasaray",
        "Internazionale", "FC Porto", "Club Brugge", "Villarreal",
        "Fenerbahce", "Bayern Munich", "Atlético Madrid", "Manchester United",
        "Shakhtar Donetsk", "LASK Linz", "VfB Stuttgart", "Viking FK",
        "Napoli", "RB Leipzig", "Lille", "Bodo/Glimt",
        "AS Roma", "Lens", "PSV Eindhoven", "Slavia Prague",
        "AEK Athens", "Feyenoord Rotterdam", "Sabah FK", "Slovan Bratislava",
    ),
}


def _base_slug(name: Any, league: str | None) -> str:
    slug = _slugify(name)
    slug = _TEAM_ALIASES.get(league or "", {}).get(slug, slug)
    return "-".join(t for t in slug.split("-") if t and t not in _TEAM_STOPWORDS) or "unknown"


_CANONICAL_SLUGS = {k: frozenset(_base_slug(n, k) for n in v) for k, v in _CANONICAL_TEAMS.items()}


def canonical_slug(name: Any, league: str | None = None) -> str:
    """Provider-independent team slug: league alias applied, filler words ("AFC", "FC") dropped,
    then snapped to the league's canonical table when it is a shorter form of exactly one entry
    ("Feyenoord" -> feyenoord-rotterdam, "Viking" -> viking-fk). Never snaps a longer name, so
    "Arsenal Tula" stays off-table instead of becoming Arsenal."""
    slug = _base_slug(name, league)
    table = _CANONICAL_SLUGS.get(league or "")
    if not table or slug in table:
        return slug
    tokens = set(slug.split("-"))
    hits = [c for c in table if tokens <= set(c.split("-"))]
    return hits[0] if len(hits) == 1 else slug


def off_table_teams(names: Any, league: str) -> list[str]:
    """Names whose slug is not in the league's canonical table (empty for leagues without one)."""
    table = _CANONICAL_SLUGS.get(league)
    return [n for n in names if table and canonical_slug(n, league) not in table]


def _team_tokens(name: Any, league: str | None = None) -> frozenset[str]:
    return frozenset(canonical_slug(name, league).split("-")) - {"unknown"}


def team_matches(a: Any, b: Any, league: str | None = None) -> bool:
    """Same team across providers: equal token sets, or one contained in the other.

    "Brighton" ~ "Brighton & Hove Albion", "AFC Bournemouth" ~ "Bournemouth", but
    "Manchester City" !~ "Manchester United"."""
    ta, tb = _team_tokens(a, league), _team_tokens(b, league)
    return bool(ta and tb) and (ta <= tb or tb <= ta)


def _sources(*keys: str) -> list[dict[str, Any]]:
    seen, out = set(), []
    for key in keys:
        if key and key not in seen and key in SOURCES:
            seen.add(key)
            out.append(dict(SOURCES[key]))
    return out


# Same contract as World Cup Intelligence coverage.reason_code: request-side codes are HTTP 400/404,
# provider_unavailable is 503, and the gateway never bills any of them.
_CU_REASON = {
    "allowed": "Every source used is enabled for /leagues/v1.",
    "not_allowed": "At least one source used does not allow commercial use.",
    "unverified": "A source's resale terms are not cited; pending the data-rights decision.",
    "no_data": "The answer carries no data.",
}
_DEFAULT_REASON = {"ambiguous": "fixture_ambiguous", "not_found": "fixture_not_found", "unavailable": "provider_unavailable"}


def provenance(source_keys: list[str], status: str | None = None, reason_code: str | None = None) -> dict[str, Any]:
    """Per-response provenance. commercial_use is a boolean, True only when every source allows it and
    the answer carries data; commercial_use_status says why (allowed / not_allowed / unverified / no_data)."""
    sources = _sources(*source_keys)
    status = status or ("ok" if sources else "unavailable")
    flags = [s["commercial_use_status"] for s in sources]
    if status != "ok" or not flags:
        cu_status = "no_data"
    elif "not_allowed" in flags:
        cu_status = "not_allowed"
    else:
        cu_status = "allowed" if all(f == "allowed" for f in flags) else "unverified"
    out = {
        "mode": "live",
        "status": status,
        "as_of": _now_iso(),
        "sources": sources,
        # a plain boolean, so "if commercial_use" never bills an unverified answer
        "commercial_use": cu_status == "allowed",
        "commercial_use_status": cu_status,
        "commercial_use_reason": _CU_REASON[cu_status],
    }
    if status != "ok":
        out["reason_code"] = reason_code or _DEFAULT_REASON.get(status, "provider_unavailable")
    return out


def league_profile(key: Any) -> dict[str, Any] | None:
    text = _text(key).lower()
    if not text:
        return None
    for profile in LEAGUES.values():
        if text in profile["aliases"] or text == profile["urn"]:
            return profile
    return None


def _today(profile: dict[str, Any] | None) -> str:
    """Default schedule day: UTC for soccer, the US Eastern day ESPN uses for NFL/NBA."""
    now = datetime.now(timezone.utc)
    if profile and profile.get("day_tz"):
        try:
            now = now.astimezone(ZoneInfo(profile["day_tz"]))
        except ZoneInfoNotFoundError:
            # shortcut: worker without tzdata -> fixed UTC-5, one hour off during US daylight time; install tzdata to upgrade
            now = now.astimezone(timezone(timedelta(hours=-5)))
    return now.strftime("%Y-%m-%d")


def _public_league(profile: dict[str, Any]) -> dict[str, Any]:
    return {"key": profile["key"], "name": profile["name"], "sport": profile["sport"], "competition_urn": profile["urn"]}


def team_urn(profile: dict[str, Any], name: Any) -> str:
    # shortcut: scoped by league code, so a club in EPL and UCL gets two URNs; a cross-competition team crosswalk unifies them later.
    return f"urn:machina:sport:{profile['sport']}:team:{canonical_slug(name, profile['key'])}:{profile['code']}"


# UCL phase windows by season: (first day, phase); a date belongs to the last window started.
# Source: UEFA, "2026/27 Champions League: Teams, dates, draws, format, final" (uefa.com, read 2026-12-14):
# qualifying from 7 Jul 2026; league phase 8 Sep 2026 - 27 Jan 2027; play-offs 16/17 and 23/24 Feb;
# R16 9/10 and 16/17 Mar; QF 6/7 and 13/14 Apr; SF 27/28 Apr and 4/5 May; final 5 Jun 2027.
# A window runs until the next one starts, so a postponed match keeps its phase.
_UCL_CALENDAR: dict[str, tuple[tuple[str, str], ...]] = {
    "2026": (("2026-07-01", "qualifying"), ("2026-09-01", "league"), ("2027-02-16", "playoff"),
             ("2027-03-09", "r16"), ("2027-04-06", "qf"), ("2027-04-27", "sf"), ("2027-06-05", "final")),
}
_UCL_SEASON_END = {"2026": "2027-06-30"}


def soccer_phase(profile: dict[str, Any], start: Any, season: Any = "") -> str:
    """Competition phase from the date and the official calendar, never from a provider's round
    text, so every provider mints the same URN. Empty when no calendar covers the date."""
    season = _text(season) or profile["season"]
    day = _text(start)[:10]
    if profile["key"] == "epl":
        # one phase all season; a match from another season keeps its day
        return "league" if not day or f"{season}-07-01" <= day <= f"{int(season) + 1}-06-30" else ""
    windows = _UCL_CALENDAR.get(season, ())
    if not windows or not (windows[0][0] <= day <= _UCL_SEASON_END[season]):
        return ""
    return [phase for first, phase in windows if first <= day][-1]


def event_urn(profile: dict[str, Any], home: Any, away: Any, start: Any, season: Any = "") -> str:
    """Soccer: a home/away pairing happens once per competition phase, so the URN carries
    season + phase and survives a postponement (UCL league phase, play-off, R16 and final stay
    apart). NFL/NBA repeat pairings, and a soccer phase that cannot be told, keep the day."""
    day = re.sub(r"[^0-9]", "", _text(start))[:8] or "00000000"
    if profile["sport"] == "soccer":
        season = _text(season) or profile["season"]
        phase = soccer_phase(profile, start, season)
        day = f"{season}-{phase}" if phase else day
    return (f"urn:machina:sport:{profile['sport']}:event:{canonical_slug(home, profile['key'])}-vs-"
            f"{canonical_slug(away, profile['key'])}:{day}:{profile['code']}")


def parse_event_urn(urn: Any) -> dict[str, str] | None:
    m = re.fullmatch(r"urn:machina:sport:([a-z-]+):event:([a-z0-9-]+)-vs-([a-z0-9-]+):(\d{8}|\d{4}-[a-z0-9-]+):([a-z]+)", _text(urn))
    if not m:
        return None
    _, home, away, day, code = m.groups()
    season = day[:4] if "-" in day else ""
    return {"home": home.replace("-", " "), "away": away.replace("-", " "), "season": season,
            "date": "" if season else f"{day[:4]}-{day[4:6]}-{day[6:]}", "code": code}


def plan_request(request_data: dict[str, Any]) -> dict[str, Any]:
    """Turn a caller selector into the anchors the fetch tasks need.

    Params: league (epl | ucl | nfl | nba, or an alias/URN), event_urn, team, opponent,
    event ("Arsenal vs Bournemouth"), date (YYYY-MM-DD, default today: UTC for soccer, US Eastern for NFL/NBA),
    season (optional; only the season in the league profile is served, e.g. 2026 or 2026-27),
    require_team (True for endpoints that answer about one fixture)."""
    params = _params(request_data)
    warnings: list[str] = []
    team, opponent = _text(params.get("team")), _text(params.get("opponent"))
    date = _text(params.get("date"))[:10]
    league_key = _text(params.get("league"))
    parsed = parse_event_urn(params.get("event_urn"))
    if _text(params.get("event_urn")) and not parsed:
        warnings.append(f"event_urn {params.get('event_urn')!r} is not a Machina event URN.")
    if parsed:
        # A season-scoped soccer URN has no schedule day.
        team, opponent, date = parsed["home"], parsed["away"], date or parsed["date"]
        league_key = league_key or parsed["code"]
    event_text = _text(params.get("event"))
    if event_text and not team:
        parts = _LABEL_SPLIT.split(event_text, maxsplit=1)
        team, opponent = parts[0].strip(), (parts[1].strip() if len(parts) > 1 else opponent)
    excluded = next((msg for k, msg in EXCLUDED_LEAGUES.items() if k in _slugify(league_key)), None)
    profile = None if excluded else league_profile(league_key)
    if excluded:
        warnings.append(excluded)
    elif not profile:
        warnings.append(f"league {league_key!r} is not served; use one of: epl, ucl, nfl, nba.")
    if params.get("require_team") and profile and not team:
        warnings.append("Pass team (and optionally opponent/date) or an event_urn to pick one fixture.")
    ok = bool(profile) and (team or not params.get("require_team"))
    reason = None if ok else ("fixture_selector_required" if profile else "unsupported_parameter")
    if params.get("daily_only") and parsed and parsed.get("season") and not date:
        ok = False
        reason = "fixture_selector_required"
        warnings.append("Supply the schedule date for a season-scoped soccer URN.")
    season = (profile or {}).get("season", "")
    requested = _text(params.get("season")) or (parsed or {}).get("season") or season
    if profile and requested[:4] != season:
        # The providers are asked for the current season only; its data must not answer for another one.
        ok = False
        reason = "unsupported_parameter"
        warnings.append(f"season {requested!r} is not served; {profile['name']} starts in {season}.")
    espn = (profile or {}).get("espn") or {}
    return {"status": True, "data": {
        "served": bool(ok),
        # only when not served: the workflow answers with this instead of a provider result
        "provenance": None if ok else provenance([], "unavailable", reason),
        "league": _public_league(profile) if profile else {},
        "league_key": (profile or {}).get("key", ""),
        "sport": (profile or {}).get("sport", ""),
        "espn_command": espn.get("command", ""),
        "espn_season_id": espn.get("season_id", ""),
        "season": season,
        "af_season": season,
        "date": date or ("" if (parsed or {}).get("season") else _today(profile)),
        "team": team,
        "opponent": opponent,
        "warnings": warnings,
    }}


def _af_rows(raw: Any, warnings: list[str]) -> list[Any]:
    """API-Football rows, or none at all when the body reports errors (quota, bad key, bad param)."""
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("errors"):
        warnings.append(f"api-football returned errors; its payload was not used: {str(raw['errors'])[:200]}")
        return []
    rows = raw.get("response")
    return rows if isinstance(rows, list) else []


def _af_answered(raw: Any) -> bool:
    """API-Football answered when it returned a row list without errors, even an empty one."""
    return isinstance(raw, dict) and isinstance(raw.get("response"), list) and not raw.get("errors")


def _af_events(rows: list[Any]) -> list[dict[str, Any]]:
    out = []
    for f in rows:
        fx, teams, goals = f.get("fixture") or {}, f.get("teams") or {}, f.get("goals") or {}
        home, away = (teams.get("home") or {}), (teams.get("away") or {})
        if not fx.get("id") or not home.get("name") or not away.get("name"):
            continue
        out.append({
            "start": _text(fx.get("date")), "status": _text((fx.get("status") or {}).get("short")),
            "round": _text((f.get("league") or {}).get("round")), "venue": _text((fx.get("venue") or {}).get("name")),
            "home": {"name": home["name"], "id": _text(home.get("id")), "score": goals.get("home")},
            "away": {"name": away["name"], "id": _text(away.get("id")), "score": goals.get("away")},
            "event_id": _text(fx.get("id")),
        })
    return out


def _espn_events(profile: dict[str, Any], espn: Any) -> list[dict[str, Any]]:
    out = []
    wanted = profile["espn"]["competition"] if profile["sport"] == "soccer" else None
    for ev in (espn or {}).get("events") or [] if isinstance(espn, dict) else []:
        if wanted and _text((ev.get("competition") or {}).get("id")) != wanted:
            continue
        side = {}
        for c in ev.get("competitors") or []:
            q = c.get("qualifier") or c.get("home_away")
            t = c.get("team") or {}
            if q in ("home", "away") and t.get("name"):
                side[q] = {"name": t["name"], "id": _text(t.get("id")), "score": c.get("score"),
                           "record": _text(c.get("record")) or None}
        if "home" not in side or "away" not in side or not ev.get("id"):
            continue
        out.append({
            "start": _text(ev.get("start_time")), "status": _text(ev.get("status")),
            "round": _text(ev.get("round_name") or ev.get("week") or ""), "venue": _text((ev.get("venue") or {}).get("name")),
            "home": side["home"], "away": side["away"], "event_id": _text(ev.get("id")),
        })
    return out


def _same_fixture(a: dict[str, Any], b: dict[str, Any], league: str) -> bool:
    return (a["start"][:10] == b["start"][:10] and team_matches(a["home"]["name"], b["home"]["name"], league)
            and team_matches(a["away"]["name"], b["away"]["name"], league))


def _canonical(profile, primary, primary_src, other, other_src, day="", season="") -> dict[str, Any]:
    def team(q):
        t = primary[q]
        ids = {primary_src: t["id"]}
        if other:
            ids[other_src] = other[q]["id"]
        row = {"team_urn": team_urn(profile, t["name"]), "name": t["name"], "qualifier": q,
               "provider_ids": ids, "score": t.get("score")}
        record = t.get("record") or (other or {}).get(q, {}).get("record")
        if record:
            row["record"] = record
        return row
    ids = {primary_src: primary["event_id"]}
    if other:
        ids[other_src] = other["event_id"]
    return {
        # URN day = the schedule day the event was fetched under, so an event_urn always
        # re-resolves through the same provider day (late NFL/NBA games start after 00:00 UTC).
        "event_urn": event_urn(profile, primary["home"]["name"], primary["away"]["name"], day or primary["start"], season),
        "competition_urn": profile["urn"],
        "name": f"{primary['home']['name']} vs {primary['away']['name']}",
        "start_time": primary["start"], "status": primary["status"],
        "round": primary["round"] or None, "venue": primary["venue"] or None,
        "teams": [team("home"), team("away")],
        "provider_ids": ids,
        "identity_basis": primary_src,
    }


def build_events(request_data: dict[str, Any]) -> dict[str, Any]:
    """Merge one day of provider fixtures into canonical events.

    Params: league, date (the schedule day fetched; empty = whole season), season, af (raw
    API-Football /fixtures body), espn (sports-skills data), team, opponent, event_urn
    (optional filters), require_team. API-Football is the identity
    basis for soccer; ESPN ids are attached when the same fixture is found there.
    Returns events (all matches) and event (exactly one, else empty + candidates)."""
    params = _params(request_data)
    profile = league_profile(params.get("league"))
    if not profile:
        return {"status": True, "data": {"events": [], "event": {}, "candidates": [], "sources": [],
                                         "provenance": provenance([], "unavailable"), "warnings": []}}
    warnings: list[str] = []
    day = _text(params.get("date"))[:10]
    season = _text(params.get("season"))
    af_raw = params.get("af") if isinstance(params.get("af"), dict) else {}
    af_events = _af_events(_af_rows(af_raw, warnings)) if profile["sport"] == "soccer" else []
    espn_events = _espn_events(profile, params.get("espn"))
    events, used_espn = [], set()
    for a in af_events:
        match = next((e for e in espn_events if _same_fixture(a, e, profile["key"])), None)
        if match:
            used_espn.add(match["event_id"])
            for q in ("home", "away"):
                if canonical_slug(a[q]["name"], profile["key"]) != canonical_slug(match[q]["name"], profile["key"]):
                    # same team, two slugs: the URN would change with the provider that answers
                    warnings.append(f"No shared canonical name for {a[q]['name']!r} / {match[q]['name']!r}; add a league alias.")
        events.append(_canonical(profile, a, "api_football", match, "espn", day, season))
    for e in espn_events:
        if e["event_id"] not in used_espn:
            events.append(_canonical(profile, e, "espn", None, "", day, season))
            if profile["sport"] == "soccer" and af_events:
                warnings.append(f"ESPN event {e['event_id']} has no API-Football match; identity minted from ESPN names.")
    if af_raw and profile["sport"] == "soccer" and not af_events and espn_events:
        warnings.append("API-Football returned no fixtures; soccer identity minted from ESPN names (identity_basis espn).")
    team, opponent = _text(params.get("team")), _text(params.get("opponent"))
    if team:
        events = [ev for ev in events if any(team_matches(team, t["name"], profile["key"]) for t in ev["teams"])]
    if opponent:
        events = [ev for ev in events if any(team_matches(opponent, t["name"], profile["key"]) for t in ev["teams"])]
    if _text(params.get("event_urn")):
        events = [ev for ev in events if ev["event_urn"] == _text(params.get("event_urn"))]
    events.sort(key=lambda ev: (ev["start_time"], ev["event_urn"]))
    for name in off_table_teams(dict.fromkeys(t["name"] for ev in events for t in ev["teams"]), profile["key"]):
        warnings.append(f"{name!r} is not in the {profile['name']} canonical team table; "
                        "its slug comes from the provider name and may change with the provider.")
    event, candidates = {}, []
    if len(events) == 1:
        event = events[0]
    elif len(events) > 1 and team:
        candidates = [{"event_urn": ev["event_urn"], "name": ev["name"], "start_time": ev["start_time"]} for ev in events]
        warnings.append("More than one fixture matched; pass opponent or event_urn.")
    elif not events and (team or params.get("require_team")):
        warnings.append("No fixture matched that league, team and date.")
    espn_raw = params.get("espn") if isinstance(params.get("espn"), dict) else {}
    # a provider "answered" when it returned a fixture list, even an empty one (no games that day)
    used = (["api-football"] if isinstance(af_raw.get("response"), list) and not af_raw.get("errors") else []) +         (["espn"] if isinstance(espn_raw.get("events"), list) else [])
    if not used:
        status = "unavailable"
    elif not params.get("require_team"):
        status = "ok"
    else:
        status = "ok" if event else ("ambiguous" if candidates else "not_found")
    return {"status": True, "data": {"events": events, "event": event, "candidates": candidates,
                                     "sources": used, "provenance": provenance(used, status),
                                     "warnings": warnings}}


def _int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def normalize_standings(request_data: dict[str, Any]) -> dict[str, Any]:
    """Unify API-Football / ESPN standings into groups of rows with canonical team URNs.

    Params: league, af (raw /standings body), espn (sports-skills data), teams (optional
    names; keeps only matching rows)."""
    params = _params(request_data)
    profile = league_profile(params.get("league"))
    if not profile:
        return {"status": True, "data": {"groups": [], "sources": [], "provenance": provenance([], "unavailable"), "warnings": []}}
    groups, used, warnings = [], [], []
    for league in [(r or {}).get("league") or {} for r in _af_rows(params.get("af"), warnings) if isinstance(r, dict)]:
        for table in league.get("standings") or []:
            rows = [{
                "rank": row.get("rank"),
                "team": {"name": (row.get("team") or {}).get("name"),
                         "team_urn": team_urn(profile, (row.get("team") or {}).get("name")),
                         "provider_ids": {"api_football": _text((row.get("team") or {}).get("id"))}},
                "played": (row.get("all") or {}).get("played"), "won": (row.get("all") or {}).get("win"),
                "drawn": (row.get("all") or {}).get("draw"), "lost": (row.get("all") or {}).get("lose"),
                "goal_difference": row.get("goalsDiff"), "points": row.get("points"), "form": row.get("form"),
            } for row in table if isinstance(row, dict)]
            if rows:
                groups.append({"name": _text((table[0] or {}).get("group")) or profile["name"], "rows": rows})
    if groups:
        used.append("api-football")
    espn = params.get("espn") if isinstance(params.get("espn"), dict) else {}
    if not groups:
        for table in espn.get("standings") or []:  # sports-skills football
            rows = [{
                "rank": e.get("position"),
                "team": {"name": (e.get("team") or {}).get("name"),
                         "team_urn": team_urn(profile, (e.get("team") or {}).get("name")),
                         "provider_ids": {"espn": _text((e.get("team") or {}).get("id"))}},
                "played": e.get("played"), "won": e.get("won"), "drawn": e.get("drawn"), "lost": e.get("lost"),
                "goal_difference": e.get("goal_difference"), "points": e.get("points"), "form": e.get("form"),
            } for e in table.get("entries") or []]
            if rows:
                groups.append({"name": _text(table.get("name")) or profile["name"], "rows": rows})
        for table in espn.get("groups") or []:  # sports-skills nfl / nba
            rows = []
            for i, e in enumerate(table.get("entries") or []):
                rows.append({
                    "rank": _int(e.get("playoff_seed")) or i + 1,
                    "team": {"name": (e.get("team") or {}).get("name"),
                             "team_urn": team_urn(profile, (e.get("team") or {}).get("name")),
                             "provider_ids": {"espn": _text((e.get("team") or {}).get("id"))}},
                    "won": _int(e.get("wins")), "lost": _int(e.get("losses")), "tied": _int(e.get("ties")),
                    "win_pct": _text(e.get("win_pct")) or None, "games_back": _text(e.get("games_back")) or None,
                    "streak": _text(e.get("streak")) or None, "division": _text(e.get("division")) or None,
                    "last_ten": _text(e.get("last_ten")) or None,
                })
            if rows:
                groups.append({"name": _text(table.get("conference") or table.get("division")) or profile["name"], "rows": rows})
        if groups:
            used.append("espn")
    teams = [t for t in params.get("teams") or [] if _text(t)]
    answered = bool(groups)
    if teams:
        groups = [{"name": g["name"], "rows": [r for r in g["rows"] if any(team_matches(t, r["team"]["name"], profile["key"]) for t in teams)]}
                  for g in groups]
        groups = [g for g in groups if g["rows"]]
    if groups:
        prov = provenance(used, "ok")
    elif answered:  # the table came back, the requested team is not in it
        prov = provenance(used, "not_found", "team_not_found")
        warnings.append(f"No team in the {profile['name']} table matches {', '.join(teams)}.")
    else:
        prov = provenance(used, "unavailable")
        warnings.append("No standings returned by the providers.")
    return {"status": True, "data": {"groups": groups, "sources": used, "provenance": prov, "warnings": warnings}}


def _unresolved(resolution: Any) -> dict[str, Any]:
    """No fixture: keep why resolve failed (ambiguous 400, provider down 503), not a blanket 404."""
    resolution = resolution if isinstance(resolution, dict) else {}
    status = resolution.get("status")
    if status in (None, "ok"):
        return provenance([], "not_found")
    return provenance([], status, resolution.get("reason_code"))


def normalize_injuries(request_data: dict[str, Any]) -> dict[str, Any]:
    """Split provider absence feeds onto the two teams of a canonical event.

    Params: league, event (from build_events), resolution (build_events provenance, for its
    reason when there is no event), af (raw /injuries?fixture= body), espn (sports-skills
    get_injuries data for nfl/nba, get_missing_players for soccer).
    An empty list means the feed reported nobody, not that the squad is fit."""
    params = _params(request_data)
    profile = league_profile(params.get("league"))
    event = params.get("event") if isinstance(params.get("event"), dict) else {}
    if not profile or not event.get("teams"):
        return {"status": True, "data": {"teams": [], "sources": [], "provenance": _unresolved(params.get("resolution")), "warnings": []}}
    out = [{"team_urn": t["team_urn"], "name": t["name"], "qualifier": t["qualifier"], "injuries": []} for t in event["teams"]]
    used = []

    def slot(name):
        return next((o for o in out if team_matches(name, o["name"], profile["key"])), None)

    warnings: list[str] = []
    af_rows = _af_rows(params.get("af"), warnings)
    for row in af_rows:
        target = slot((row.get("team") or {}).get("name"))
        player = row.get("player") or {}
        if target and player.get("name"):
            target["injuries"].append({"player": player["name"], "status": _text(player.get("type")) or None,
                                       "reason": _text(player.get("reason")) or None,
                                       "provider_ids": {"api_football": _text(player.get("id"))}})
    # an answered feed with no rows is an empty success: nobody reported, not a provider failure
    if _af_answered(params.get("af")):
        used.append("api-football")
    espn = params.get("espn") if isinstance(params.get("espn"), dict) else {}
    # the FPL feed only covers the Premier League
    if not used and profile["key"] != "ucl" and isinstance(espn.get("teams"), list):
        source = "fpl" if profile["sport"] == "soccer" else "espn"
        for team in espn.get("teams") or []:
            tname = team.get("team") if isinstance(team.get("team"), str) else (team.get("team") or {}).get("name")
            target = slot(tname)
            if not target:
                continue
            for p in team.get("injuries") or team.get("players") or []:
                target["injuries"].append({
                    "player": p.get("name"), "status": _text(p.get("status")) or None,
                    "reason": _text(p.get("type") or p.get("news")) or None,
                    "return_date": _text(p.get("return_date")) or None,
                    "provider_ids": {source: _text(p.get("athlete_id") or p.get("id"))},
                })
        used.append(source)
    used = sorted(set(used))
    warnings += [] if used else ["No injury feed answered for this fixture."]
    return {"status": True, "data": {"teams": out, "sources": used,
                                     "provenance": provenance(used, "ok" if used else "unavailable"), "warnings": warnings}}


def build_event_context(request_data: dict[str, Any]) -> dict[str, Any]:
    """Match Context: the canonical event plus both teams' table rows, form and absences.

    Params: league, event, resolution (build_events provenance), event_sources, standings
    (normalize_standings data), injuries (normalize_injuries data)."""
    params = _params(request_data)
    event = params.get("event") if isinstance(params.get("event"), dict) else {}
    if not event:
        return {"status": True, "data": {"event_context": {}, "sources": [], "provenance": _unresolved(params.get("resolution"))}}
    standings = params.get("standings") or {}
    injuries = params.get("injuries") or {}
    rows = [(g.get("name"), r) for g in standings.get("groups") or [] for r in g.get("rows") or []]
    league = _text(params.get("league")) or None
    teams = []
    for t in event.get("teams") or []:
        group, row = next(((g, r) for g, r in rows if team_matches(t["name"], (r.get("team") or {}).get("name"), league)), (None, None))
        absent = next((i["injuries"] for i in injuries.get("teams") or [] if i.get("team_urn") == t["team_urn"]), None)
        teams.append({
            "team_urn": t["team_urn"], "name": t["name"], "qualifier": t["qualifier"],
            "table": dict(row, group=group) if row else None,
            "form": (row or {}).get("form") or (row or {}).get("streak") or t.get("record"),
            "injuries": absent,
        })
    context_coverage = {
        "table": "available" if all(t["table"] for t in teams) else ("partial" if any(t["table"] for t in teams) else "unavailable"),
        "injuries": "available" if injuries.get("sources") else "unavailable",
        "markets": "unavailable",
    }
    used = sorted(set((params.get("event_sources") or []) + (standings.get("sources") or []) + (injuries.get("sources") or [])))
    return {"status": True, "data": {"event_context": {"event": event, "teams": teams, "context_coverage": context_coverage},
                                     "sources": used, "provenance": provenance(used, "ok")}}

