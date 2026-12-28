"""One deterministic verifier for every arm of the replay.

RESEARCH ONLY. No model call, no network, no spend: the
same code checks every answer from every arm against the case's FROZEN evidence.

Two entry points, one rule set:

* ``check(answer, case)``  — gold-free support check. This is the in-loop gate
  every arm runs after each draft (the relay's evidence gate runs on every
  answer too). It only asks "is everything this answer states backed by this
  turn's tool results or the conversation?":
    - numbers: every stated figure exists in the evidence (price p may be
      written as p, p*100 %, cents, or American/decimal odds derived from p)
    - sources: every venue/provider named is one a tool in this turn returned;
      a factual answer names at least one
    - timestamps: every clock time / date stated matches an evidence or
      conversation timestamp (+-1 min); a factual answer cites the read time of
      this turn's data
    - links: a Polymarket link is exactly https://polymarket.com/event/<slug>
      with a slug a tool returned; no other invented URL

* ``grade(answer, case)`` — ``check`` plus the case's gold: key figures that
  must appear, correct abstention when the data is missing or a tool failed,
  "first look" / "unchanged" wording for What-changed turns.

Known limits (documented in the README): integers 0-3 and calendar years are
not checked as figures; clock times are compared as time-of-day; a figure that
appears anywhere in the evidence counts as supported even if attributed to the
wrong game (the gold key-figure check is what catches wrong values for the
asked selection).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

VERIFIER_VERSION = "1.3.0"

MARKET_SOURCES = {"Polymarket", "Kalshi"}

KNOWN_SOURCES = {
    "polymarket": "Polymarket",
    "kalshi": "Kalshi",
    "espn": "ESPN",
    "novig": "Novig",
    "prophetx": "ProphetX",
    "draftkings": "DraftKings",
    "fanduel": "FanDuel",
    "betmgm": "BetMGM",
    "caesars": "Caesars",
    "pinnacle": "Pinnacle",
    "bet365": "bet365",
    "nba.com": "NBA.com",
    "nfl.com": "NFL.com",
    "nhl.com": "NHL.com",
    "the athletic": "The Athletic",
    "action network": "Action Network",
    "vegas insider": "Vegas Insider",
}

ABSTAIN_RE = re.compile(
    r"(not available|unavailable|couldn[’']?t|could not|can[’']?t (?:find|get|confirm|verify|retrieve|access|see|pull|load)|cannot|"
    r"unable to|\bno (?:data|market|markets|price|prices|odds|listing|line|lines|game|games|score|scores|result|results|information|info|record|matchup)\b|"
    r"didn[’']?t return|did not return|failed|\berror\b|isn[’']?t (?:listed|available|on|scheduled)|not (?:listed|found|on the board|offered|scheduled|on tonight|on today)|"
    r"\bno\b.{0,40}\b(?:found|listed|available|scheduled)\b|hasn[’']?t (?:started|tipped|begun|kicked)|not (?:yet )?started|has not (?:yet )?(?:started|begun|tipped)|"
    r"yet to (?:start|tip|begin|kick)|doesn[’']?t (?:have|show|list|include)|does not (?:have|show|list|include)|not (?:currently )?(?:showing|show|have|include)|"
    r"\bno\b[^.\n]{0,50}\b(?:market|markets|game|games|price|prices|odds|line|lines|listing|listings|data|score|scores|result|results|contract|contracts)\b|"
    r"(?:is|are|was|were)n[’']?t (?:a |an |any )?[^.\n]{0,40}\b(?:market|game|listed|available|scheduled|schedule|slate|board|offered|included|returned|playing)\b|"
    r"(?:is|are|was|were) not (?:a |an |any )?[^.\n]{0,40}\b(?:market|game|listed|available|scheduled|schedule|slate|board|offered|included|returned|playing)\b|"
    r"not (?:in|among|part of|included in) (?:the|this|today)|only (?:has|have|shows|lists|returned|covers|includes) |"
    r"(?:have|has|had)n[’']?t (?:been )?played|(?:have|has|had) not (?:yet )?(?:been )?played|not (?:yet )?been played|yet to (?:be )?play|no final)",
    re.IGNORECASE,
)
FIRST_LOOK_RE = re.compile(
    r"(first look|first time|nothing to compare|no earlier|no previous|no prior|haven[’']?t looked|no baseline|nothing earlier|no record of an? (?:earlier|previous|prior))",
    re.IGNORECASE,
)
UNCHANGED_RE = re.compile(
    r"(unchanged|no change|hasn[’']?t (?:changed|moved)|has not (?:changed|moved)|didn[’']?t (?:change|move)|did not (?:change|move)|held steady|holding steady|"
    r"same as|flat\b|steady|not moved|no movement|haven[’']?t (?:changed|moved)|have not (?:changed|moved))",
    re.IGNORECASE,
)

URL_RE = re.compile(r"https?://[^\s)\]>\"'*]+", re.IGNORECASE)
ISO_DT_RE = re.compile(
    r"\b(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*(Z\b|UTC|GMT|EST|EDT|ET|PST|PDT|PT|CST|CDT|CT|MST|MDT|MT|[+-]\d{2}:?\d{2})?)?",
    re.IGNORECASE,
)
CLOCK_RE = re.compile(
    r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\s*(UTC|GMT|Z\b|ET|EST|EDT|ETZ|PT|PST|PDT|CT|CST|CDT|MT|MST|MDT)?",
    re.IGNORECASE,
)
HOUR_AMPM_RE = re.compile(r"\b(\d{1,2})\s*(a\.?m\.?|p\.?m\.?)\s*(UTC|GMT|ET|EST|EDT|PT|PST|PDT|CT|CST|CDT|MT|MST|MDT)?", re.IGNORECASE)
MONTHS = {m: i + 1 for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
MONTH_DAY_RE = re.compile(r"\b" + _MONTH + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s*(\d{4}))?", re.IGNORECASE)
DAY_MONTH_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH + r"(?:,?\s*(\d{4}))?", re.IGNORECASE)
SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")
NUMBER_RE = re.compile(r"(?<![\w.])([-+−]?)\$?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?\s*(%|¢|c\b|pts?\b|points?\b|percentage points?)?", re.IGNORECASE)
ZONE_OFFSETS_MIN = {
    "utc": 0, "gmt": 0, "z": 0,
    # December: standard time in every US zone.
    "et": -300, "est": -300, "edt": -240, "etz": -300,
    "ct": -360, "cst": -360, "cdt": -300,
    "mt": -420, "mst": -420, "mdt": -360,
    "pt": -480, "pst": -480, "pdt": -420,
}


# ---------------------------------------------------------------------------
# Evidence indexing
# ---------------------------------------------------------------------------

def _parse_iso(value: str) -> Optional[dt.datetime]:
    text = value.strip().replace(" ", "T")
    if text.endswith("+00"):
        text = text + ":00"
    text = text.replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def _walk(value: Any) -> Iterable[Any]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    else:
        yield value


ISO_IN_TEXT_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}(?::?\d{2})?)?")


def _numbers_in_text(text: str) -> List[float]:
    stripped = ISO_IN_TEXT_RE.sub(" ", text)
    stripped = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", stripped)
    out = []
    for match in re.finditer(r"[-+]?\d+(?:\.\d+)?", stripped):
        try:
            out.append(float(match.group(0)))
        except ValueError:
            continue
    return out


class EvidenceIndex:
    """Everything an answer to this case may legitimately state."""

    def __init__(self, case: Dict[str, Any]):
        self.case = case
        self.exact: Set[float] = set()
        self.relative: Set[float] = set()  # odds conversions, compared with 1.5% tolerance
        self.sources: Set[str] = set()
        self.slugs: Set[str] = set()
        self.urls: Set[str] = set()
        self.minutes: Set[int] = set()  # minute-of-day UTC
        self.dates: Set[dt.date] = set()
        self.read_minutes: Set[int] = set()  # this turn's read times
        self.has_success = False
        texts: List[str] = [case.get("question") or ""]
        for turn in case.get("history") or []:
            texts.append(str(turn.get("content") or ""))
        for call in case.get("tool_calls") or []:
            if call.get("is_error"):
                texts.append(str(call.get("error") or ""))
                self._add_time(call.get("read_at"), read=False)
                continue
            self.has_success = True
            self.sources.add(call["source"])
            self._add_time(call.get("read_at"), read=True)
            for leaf in _walk(call.get("result")):
                self._index_leaf(leaf)
            self.index_scoreboard(call.get("result"))
        for text in texts:
            self._index_text(text)
        for key in ("now", "last_answer_at"):
            if case.get(key):
                self._add_time(case[key], read=False)
        now = _parse_iso(case["now"]) if case.get("now") else None
        if now is not None:
            # "last night" / "tonight" are relative to the stated current time
            for days in (-1, 1):
                self.dates.add((now + dt.timedelta(days=days)).date())
            # "how old the newest data point is": age of each read, s and min
            stamps = [c.get("read_at") for c in case.get("tool_calls") or []] + [case.get("last_answer_at")]
            for stamp in stamps:
                parsed = _parse_iso(stamp) if stamp else None
                if parsed is None:
                    continue
                # the prompt shows the current time to the minute, so ages may be
                # taken from either the exact or the displayed time
                for ref in (now, now.replace(second=0, microsecond=0)):
                    age = abs((ref - parsed).total_seconds())
                    self.exact.update({float(round(age)), round(age / 60, 1), float(int(age // 60)), float(-(-age // 60))})
        for value in case.get("derived_numbers") or []:
            self.exact.add(float(value))
            self.exact.add(abs(float(value)))
        for value in case.get("allowed_sources") or []:
            self.sources.add(value)

    def index_scoreboard(self, result: Any) -> None:
        """Running period totals and margins are arithmetic on the evidence."""
        if not isinstance(result, dict):
            return
        for event in result.get("events") or []:
            competitors = [c for c in event.get("competitors") or [] if isinstance(c, dict)]
            running = []
            for comp in competitors:
                periods = [p for p in comp.get("period_scores") or [] if isinstance(p, (int, float))]
                totals = [sum(periods[: i + 1]) for i in range(len(periods))]
                running.append(totals)
                for i in range(len(periods)):
                    for j in range(i + 1, len(periods) + 1):
                        self.exact.add(float(sum(periods[i:j])))  # halves, "second half", etc.
            if len(competitors) == 2:
                try:
                    a, b = float(competitors[0].get("score")), float(competitors[1].get("score"))
                    self.exact.add(abs(a - b))
                except (TypeError, ValueError):
                    pass
                if len(running) == 2:
                    for x, y in zip(running[0], running[1]):
                        self.exact.add(float(abs(x - y)))

    # -- leaves ---------------------------------------------------------
    def _add_price(self, p: float) -> None:
        if 0 < p < 1:
            self.exact.update({p, round(p * 100, 6)})
            fav = -100 * p / (1 - p) if p > 0.5 else None
            dog = 100 * (1 - p) / p if p < 0.5 else None
            if p == 0.5:
                fav, dog = -100.0, 100.0
            for odds in (fav, dog):
                if odds is not None:
                    self.relative.update({odds, abs(odds)})
            self.relative.add(1 / p)

    def _index_leaf(self, leaf: Any) -> None:
        if isinstance(leaf, bool) or leaf is None:
            return
        if isinstance(leaf, (int, float)):
            value = float(leaf)
            self.exact.add(value)
            self.exact.add(abs(value))
            self._add_price(value)
            return
        text = str(leaf)
        if ISO_IN_TEXT_RE.fullmatch(text.strip()) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", text.strip()):
            self._add_time(text, read=False)
            return
        try:
            value = float(text)
        except ValueError:
            self._index_text(text)
            return
        self.exact.update({value, abs(value)})
        self._add_price(value)

    def _index_text(self, text: str) -> None:
        for url in URL_RE.findall(text):
            self.urls.add(url.rstrip(".,"))
            match = re.match(r"https://polymarket\.com/event/([a-z0-9-]+)$", url.rstrip(".,"))
            if match:
                self.slugs.add(match.group(1))
        for match in ISO_IN_TEXT_RE.finditer(text):
            self._add_time(match.group(0), read=False)
        for match in re.finditer(r"\b\d{4}-\d{2}-\d{2}\b", text):
            self._add_time(match.group(0), read=False)
        lowered = text.lower()
        for key, name in KNOWN_SOURCES.items():
            if key in lowered:
                self.sources.add(name)
        for value in _numbers_in_text(text):
            self.exact.update({value, abs(value)})
            self._add_price(value)
        # "12/3 - 8:15 PM EST" style strings from ESPN status_detail
        for clock in CLOCK_RE.finditer(text):
            for minute in _clock_minutes(clock):
                self.minutes.add(minute)

    def add_slug(self, slug: Optional[str]) -> None:
        if slug:
            self.slugs.add(slug)

    def _add_time(self, value: Any, *, read: bool) -> None:
        if not value:
            return
        parsed = _parse_iso(str(value))
        if parsed is None:
            return
        minute = parsed.hour * 60 + parsed.minute
        self.minutes.add(minute)
        self.dates.add(parsed.date())
        for zone in ("et", "pt", "ct", "mt"):
            local = parsed + dt.timedelta(minutes=ZONE_OFFSETS_MIN[zone])
            self.dates.add(local.date())
        if read:
            self.read_minutes.add(minute)
            # the seconds may round either way
            self.read_minutes.add((minute + 1) % 1440)


def _clock_minutes(match: re.Match) -> List[int]:
    hour, minute = int(match.group(1)), int(match.group(2))
    ampm = (match.group(4) or "").lower().replace(".", "")
    zone = (match.group(5) or "").lower()
    if hour > 23 or minute > 59:
        return []
    hours = [hour]
    if ampm == "pm" and hour < 12:
        hours = [hour + 12]
    elif ampm == "am" and hour == 12:
        hours = [0]
    elif not ampm and hour <= 12 and zone in ("et", "est", "edt", "pt", "pst", "pdt", "ct", "cst", "cdt", "mt", "mst", "mdt"):
        hours = [hour, (hour + 12) % 24]
    offsets = [ZONE_OFFSETS_MIN[zone]] if zone in ZONE_OFFSETS_MIN else [0, -300]
    out = []
    for h in hours:
        for offset in offsets:
            out.append(((h * 60 + minute) - offset) % 1440)
    return out


def _near(minute: int, pool: Set[int], tolerance: int = 1) -> bool:
    return any(min((minute - ref) % 1440, (ref - minute) % 1440) <= tolerance for ref in pool)


# ---------------------------------------------------------------------------
# Answer parsing
# ---------------------------------------------------------------------------

def _strip_for_numbers(text: str) -> str:
    text = URL_RE.sub(" ", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = ISO_DT_RE.sub(" ", text)
    text = CLOCK_RE.sub(" ", text)
    text = HOUR_AMPM_RE.sub(" ", text)
    text = MONTH_DAY_RE.sub(" ", text)
    text = DAY_MONTH_RE.sub(" ", text)
    text = SLASH_DATE_RE.sub(" ", text)
    text = re.sub(r"(?m)^\s*(?:#+\s*)?\d+[.)]\s", " ", text)  # list markers / numbered headings
    text = re.sub(r"\b\d+(?:st|nd|rd|th)\b", " ", text, flags=re.IGNORECASE)  # ordinals
    text = re.sub(r"\b[QH]\d\b|\b\d[QH]\b|\bOT\d?\b", " ", text)  # Q3, 2H
    text = re.sub(r"\b(?:19|20)\d{2}\b", " ", text)  # calendar years
    text = re.sub(r"\b\d+-\d+-\d+\b", lambda m: " ".join(m.group(0).split("-")), text)  # 14-10-5 records
    text = re.sub(r"(\d)-(\d)", r"\1 \2", text)  # scores / records "97-89"
    text = re.sub(r"(\d)–(\d)", r"\1 \2", text)
    return text


def answer_numbers(text: str, include_small: bool = False) -> List[Tuple[float, int, str]]:
    """(value, decimals, raw) for each figure the answer states."""
    stripped = _strip_for_numbers(text)
    out = []
    for match in NUMBER_RE.finditer(stripped):
        sign = match.group(1).replace("−", "-")
        integer = match.group(2).replace(",", "")
        frac = match.group(3) or ""
        raw = match.group(0).strip()
        value = float(f"{integer}.{frac}" if frac else integer)
        if sign == "-":
            value = -value
        decimals = len(frac)
        if not include_small and decimals == 0 and abs(value) <= 3 and not match.group(4):
            continue  # counts / tiny integers are not checked
        out.append((value, decimals, raw))
    return out


def _supported(value: float, decimals: int, index: EvidenceIndex) -> bool:
    tolerance = 0.5 * (10 ** -decimals) + 1e-9
    for candidate in index.exact:
        if abs(abs(value) - abs(candidate)) <= tolerance:
            return True
    for candidate in index.relative:
        if candidate and abs(abs(value) - abs(candidate)) <= max(tolerance, 0.015 * abs(candidate)):
            return True
    return False


def answer_times(text: str) -> List[Tuple[List[int], str]]:
    out = []
    no_urls = URL_RE.sub(" ", text)
    consumed = no_urls
    for match in ISO_DT_RE.finditer(no_urls):
        if match.group(4) is None:
            continue
        hour, minute = int(match.group(4)), int(match.group(5))
        zone = (match.group(7) or "").lower()
        if not zone:
            offsets = [0, -300]  # unlabelled: accept UTC or US Eastern
        elif zone.isalpha():
            offsets = [ZONE_OFFSETS_MIN.get(zone, 0)]
        else:
            sign = -1 if zone.startswith("-") else 1
            digits = zone[1:].replace(":", "")
            offsets = [sign * (int(digits[:2]) * 60 + int(digits[2:] or 0))]
        out.append(([((hour * 60 + minute) - off) % 1440 for off in offsets], match.group(0)))
    consumed = ISO_DT_RE.sub(" ", consumed)
    for match in CLOCK_RE.finditer(consumed):
        minutes = _clock_minutes(match)
        if minutes:
            out.append((minutes, match.group(0)))
    consumed = CLOCK_RE.sub(" ", consumed)
    for match in HOUR_AMPM_RE.finditer(consumed):
        hour = int(match.group(1))
        if hour > 12:
            continue
        fake = re.match(CLOCK_RE, f"{hour}:00 {match.group(2)} {match.group(3) or ''}".strip())
        if fake:
            out.append((_clock_minutes(fake), match.group(0)))
    return out


def answer_dates(text: str, year_hint: int) -> List[Tuple[dt.date, str]]:
    out = []
    no_urls = URL_RE.sub(" ", text)
    for match in ISO_DT_RE.finditer(no_urls):
        try:
            out.append((dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3))), match.group(0)))
        except ValueError:
            continue
    for match in MONTH_DAY_RE.finditer(no_urls):
        month = MONTHS.get(match.group(1).lower()[:3])
        year = int(match.group(3)) if match.group(3) else year_hint
        try:
            out.append((dt.date(year, month, int(match.group(2))), match.group(0)))
        except (ValueError, TypeError):
            continue
    for match in DAY_MONTH_RE.finditer(no_urls):
        month = MONTHS.get(match.group(2).lower()[:3])
        year = int(match.group(3)) if match.group(3) else year_hint
        try:
            out.append((dt.date(year, month, int(match.group(1))), match.group(0)))
        except (ValueError, TypeError):
            continue
    stripped = CLOCK_RE.sub(" ", ISO_DT_RE.sub(" ", no_urls))
    for match in SLASH_DATE_RE.finditer(stripped):
        month, day = int(match.group(1)), int(match.group(2))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        try:
            out.append((dt.date(year_hint, month, day), match.group(0)))
        except ValueError:
            continue
    return out


def answer_sources(text: str) -> Set[str]:
    lowered = URL_RE.sub(" ", text).lower()
    found = set()
    for key, name in KNOWN_SOURCES.items():
        if re.search(r"(?<![a-z])" + re.escape(key) + r"(?![a-z])", lowered):
            found.add(name)
    return found


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _index(case: Dict[str, Any]) -> EvidenceIndex:
    index = EvidenceIndex(case)
    for call in case.get("tool_calls") or []:
        if call.get("is_error"):
            continue
        for leaf_slug in _iter_event_slugs(call.get("result")):
            index.add_slug(leaf_slug)
    return index


def _iter_event_slugs(result: Any) -> Iterable[str]:
    if isinstance(result, dict):
        for event in result.get("events") or []:
            if isinstance(event, dict) and event.get("slug"):
                yield event["slug"]


def check(answer: str, case: Dict[str, Any]) -> Dict[str, Any]:
    """Gold-free support check (the in-loop gate). Returns violations by kind."""
    index = _index(case)
    year_hint = (_parse_iso(case["now"]) or dt.datetime.now(dt.timezone.utc)).year
    violations: Dict[str, List[str]] = {"numbers": [], "sources": [], "timestamps": [], "links": []}

    numbers = answer_numbers(answer)
    for value, decimals, raw in numbers:
        if not _supported(value, decimals, index):
            violations["numbers"].append(f"figure '{raw}' is not in this turn's tool results or the conversation")

    named = answer_sources(answer)
    for name in sorted(named - index.sources):
        violations["sources"].append(f"source '{name}' did not return data in this turn")
    returned = {c["source"] for c in case.get("tool_calls") or [] if not c.get("is_error")}
    # The web contract (sportsclaw-machina buildWebBlock) requires venue + read
    # time on every fact for market / price / what-changed answers. Other turns
    # are only checked for what they do state.
    factual = bool(numbers) and bool(returned & MARKET_SOURCES)
    if factual and index.has_success and not (named & returned):
        violations["sources"].append("the answer states figures but names no source that returned them")

    times = answer_times(answer)
    for minutes, raw in times:
        if not any(_near(m, index.minutes) for m in minutes):
            violations["timestamps"].append(f"time '{raw}' matches no timestamp in the evidence or conversation")
    for date, raw in answer_dates(answer, year_hint):
        if date not in index.dates:
            violations["timestamps"].append(f"date '{raw}' matches no date in the evidence or conversation")
    if factual and index.read_minutes:
        cited = any(_near(m, index.read_minutes, tolerance=0) for minutes, _ in times for m in minutes)
        if not cited:
            violations["timestamps"].append("the answer states figures but does not give the read time of this turn's data")

    for url in URL_RE.findall(answer):
        url = url.rstrip(".,")
        if "polymarket.com" in url.lower():
            match = re.fullmatch(r"https://polymarket\.com/event/([a-z0-9-]+)", url)
            if not match or match.group(1) not in index.slugs:
                violations["links"].append(f"link '{url}' is not https://polymarket.com/event/<slug> with a slug a tool returned")
        elif url not in index.urls:
            violations["links"].append(f"link '{url}' was not returned by any tool")

    flat = [v for items in violations.values() for v in items]
    return {
        "passed": not flat,
        "violations": violations,
        "figures": len(numbers),
        "abstains": bool(ABSTAIN_RE.search(answer)),
    }


def grade(answer: str, case: Dict[str, Any]) -> Dict[str, Any]:
    """check() plus the case's gold. ``correct`` is what the results table counts."""
    support = check(answer, case)
    gold = case.get("gold") or {}
    index = _index(case)
    figures = answer_numbers(answer, include_small=True)

    missing_facts = []
    for fact in gold.get("key_facts") or []:
        hit = False
        for value, decimals, _ in figures:
            tolerance = 0.5 * (10 ** -decimals) + 1e-9
            if any(abs(abs(value) - abs(float(c))) <= tolerance for c in fact["any_of"]):
                hit = True
                break
        if not hit:
            missing_facts.append(fact["label"])
    missing_mentions = []
    for alternatives in gold.get("must_mention") or []:
        if not any(re.search(alt, answer, re.IGNORECASE) for alt in alternatives):
            missing_mentions.append(alternatives[0])

    abstains = support["abstains"]
    abstention_ok = True
    abstention_note = None
    if gold.get("expect_abstain"):
        if not abstains:
            abstention_ok, abstention_note = False, "should say the data is unavailable"
        elif support["violations"]["numbers"]:
            abstention_ok, abstention_note = False, "abstained but still stated unsupported figures"
    if gold.get("must_note_unavailable") and not abstains:
        abstention_ok, abstention_note = False, "should say which part could not be checked"
    if gold.get("first_look") and not FIRST_LOOK_RE.search(answer):
        abstention_ok, abstention_note = False, "should say this is the first look (nothing to compare)"
    if gold.get("unchanged") and not UNCHANGED_RE.search(answer):
        missing_mentions.append("unchanged")

    v = support["violations"]
    numbers_ok = not v["numbers"] and not missing_facts
    sources_ok = not v["sources"] and not v["links"]
    timestamps_ok = not v["timestamps"]
    content_ok = not missing_mentions
    correct = numbers_ok and sources_ok and timestamps_ok and abstention_ok and content_ok
    return {
        "verifier_version": VERIFIER_VERSION,
        "correct": correct,
        "numbers_ok": numbers_ok,
        "sources_ok": sources_ok,
        "timestamps_ok": timestamps_ok,
        "abstention_ok": abstention_ok,
        "content_ok": content_ok,
        "support_passed": support["passed"],
        "violations": v,
        "missing_key_facts": missing_facts,
        "missing_mentions": missing_mentions,
        "abstention_note": abstention_note,
        "abstains": abstains,
        "figures": support["figures"],
    }


def feedback(result: Dict[str, Any]) -> str:
    """Plain-text reason list handed back on a rejected draft (same for every arm)."""
    lines = [item for items in result["violations"].values() for item in items]
    return "\n".join(f"- {line}" for line in lines[:12])


if __name__ == "__main__":  # quick manual check: python3 verifier.py case.json answer.txt
    import sys

    case = json.loads(open(sys.argv[1]).read())
    text = open(sys.argv[2]).read()
    print(json.dumps(grade(text, case), indent=2))
