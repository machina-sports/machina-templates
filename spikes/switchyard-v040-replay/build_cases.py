#!/usr/bin/env python3
"""Build the frozen replay set (cases.jsonl) from captured evidence.

RESEARCH ONLY. Every case carries the question, the
conversation history, the tool calls with their FROZEN results (or a frozen
tool error), and gold derived programmatically from that evidence (never typed
by hand), so all arms see byte-identical inputs and are graded against the same
facts.

Families: simple market reads, "What changed?"
follow-ups with a previous answer in the conversation, other follow-ups with
context, scores, injuries, missing evidence, and tool failure.

Tool failures are SYNTHETIC (marked ``synthetic: true``): the real tool result
is replaced by a frozen error text so failure handling can be replayed
identically. Everything else is real public data captured once with the
sports-skills CLI.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "evidence"
OUT = HERE / "cases.jsonl"


def load(snapshot: str, key: str) -> Dict[str, Any]:
    return json.loads((EVIDENCE / f"snapshot_{snapshot}" / f"{key}.json").read_text())


def iso_plus(value: str, seconds: int) -> str:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00")) + dt.timedelta(seconds=seconds)
    return parsed.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_minute(value: str) -> str:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.strftime("%Y-%m-%d %H:%M UTC")


def call(record: Dict[str, Any], call_id: str, *, error: Optional[str] = None) -> Dict[str, Any]:
    out = {
        "id": call_id,
        "tool": record["tool"],
        "args": record["args"],
        "source": record["source"],
        "read_at": record["read_at"],
        "evidence_key": record["key"],
        "is_error": bool(error),
    }
    if error:
        out["error"] = error
    else:
        out["result"] = record["result"]
    return out


# -- selectors --------------------------------------------------------------

def pm_event(record: Dict[str, Any], slug: str) -> Dict[str, Any]:
    for event in record["result"]["events"]:
        if event["slug"] == slug:
            return event
    raise KeyError(slug)


def pm_price(record: Dict[str, Any], slug: str, outcome: str, market_slug: Optional[str] = None) -> float:
    event = pm_event(record, slug)
    for market in event["markets"]:
        if market_slug and market["slug"] != market_slug:
            continue
        if not market_slug and market["sports_market_type"] != "moneyline":
            continue
        for item in market["outcomes"]:
            if item["name"] == outcome:
                return float(item["price"])
    raise KeyError((slug, outcome, market_slug))


def kalshi_price(record: Dict[str, Any], event_ticker: str, team: str) -> float:
    for event in record["result"]["events"]:
        if event["event_ticker"] != event_ticker:
            continue
        for market in event["markets"]:
            if market["yes_sub_title"] == team:
                return float(market["last_price_dollars"])
    raise KeyError((event_ticker, team))


def game(record: Dict[str, Any], short_name: str) -> Dict[str, Any]:
    for event in record["result"]["events"]:
        if event["short_name"] == short_name:
            return {c["abbreviation"]: c for c in event["competitors"]} | {"_event": event}
    raise KeyError(short_name)


def price_fact(label: str, p: float) -> Dict[str, Any]:
    return {"label": label, "any_of": [round(p * 100, 4), p]}


def num_fact(label: str, *values: float) -> Dict[str, Any]:
    return {"label": label, "any_of": list(values)}


def cents(p: float) -> str:
    text = f"{p * 100:.1f}".rstrip("0").rstrip(".")
    return f"{text}¢"


# -- canonical previous answers (identical history for every arm) ------------

def prior_market_answer(lines: List[str], read_at: str, link_slug: Optional[str]) -> str:
    when = utc_minute(read_at)
    body = ["## Where it stands"]
    body += [f"- {line} — {when}" for line in lines]
    body += ["", "## Hypotheses", "- None; this is a single read.", "", "## Limits",
             f"- One snapshot read at {when}; no price history was requested."]
    if link_slug:
        body += ["", f"https://polymarket.com/event/{link_slug}"]
    return "\n".join(body)


CASES: List[Dict[str, Any]] = []


def add(case: Dict[str, Any]) -> None:
    case.setdefault("history", [])
    case.setdefault("last_answer_at", None)
    case.setdefault("synthetic", False)
    case.setdefault("derived_numbers", [])
    gold = case.setdefault("gold", {})
    gold.setdefault("key_facts", [])
    gold.setdefault("must_mention", [])
    gold.setdefault("expect_abstain", False)
    CASES.append(case)


def now_after(*calls: Dict[str, Any]) -> str:
    return iso_plus(max(c["read_at"] for c in calls), 20)


def build_first_look(A: Dict[str, Dict[str, Any]]) -> None:
    nba, nfl, nhl, cbb = A["pm_nba_today_ml"], A["pm_nfl_today_ml"], A["pm_nhl_today_ml"], A["pm_cbb_today_ml"]
    kn, kb = A["kalshi_nfl_today"], A["kalshi_nba_today"]
    spreads, totals = A["pm_nfl_today_spreads"], A["pm_nfl_today_totals"]

    c = call(nba, "c1")
    add({"id": "fl-nba-was-mia", "family": "market_first_look", "question": "What are the Polymarket odds for Wizards vs Heat tonight?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Heat price", pm_price(nba, "nba-was-mia-2026-12-03", "Heat")),
                                price_fact("Wizards price", pm_price(nba, "nba-was-mia-2026-12-03", "Wizards"))]}})
    c = call(nfl, "c1")
    add({"id": "fl-nfl-kc-lar-pm", "family": "market_first_look", "question": "Chiefs vs Rams tonight: where does Polymarket have it?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Chiefs price", pm_price(nfl, "nfl-kc-la-2026-12-04", "Chiefs")),
                                price_fact("Rams price", pm_price(nfl, "nfl-kc-la-2026-12-04", "Rams"))]}})
    c = call(kn, "c1")
    add({"id": "fl-nfl-kc-lar-kalshi", "family": "market_first_look", "question": "What is Kalshi pricing for Chiefs-Rams on Thursday night?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Kalshi Chiefs", kalshi_price(kn, "KXNFLGAME-26DEC03KCLAR", "Kansas City")),
                                price_fact("Kalshi Rams", kalshi_price(kn, "KXNFLGAME-26DEC03KCLAR", "Los Angeles R"))]}})
    c = call(nhl, "c1")
    add({"id": "fl-nhl-dal-sea", "family": "market_first_look", "question": "Stars at Kraken tonight, what are the Polymarket prices?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Stars price", pm_price(nhl, "nhl-dal-sea-2026-12-03", "Stars")),
                                price_fact("Kraken price", pm_price(nhl, "nhl-dal-sea-2026-12-03", "Kraken"))]}})
    c = call(cbb, "c1")
    add({"id": "fl-cbb-indiana", "family": "market_first_look", "question": "How big a favorite is Indiana tonight on Polymarket?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Indiana price", pm_price(cbb, "cbb-will-ind-2026-12-03", "Indiana Hoosiers"))],
                  "must_mention": [["Western Illinois"]]}})
    c1, c2 = call(nba, "c1"), call(kb, "c2")
    add({"id": "fl-nba-cle-chi-pm-vs-kalshi", "family": "market_first_look", "question": "Compare Polymarket and Kalshi on Cavaliers vs Bulls tonight.",
         "tool_calls": [c1, c2], "now": now_after(c1, c2),
         "gold": {"key_facts": [price_fact("Polymarket Cavaliers", pm_price(nba, "nba-cle-chi-2026-12-03", "Cavaliers")),
                                price_fact("Kalshi Cleveland", kalshi_price(kb, "KXNBAGAME-26DEC03CLECHI", "Cleveland"))]}})
    c = call(spreads, "c1")
    add({"id": "fl-nfl-kc-spread", "family": "market_first_look", "question": "What's the Polymarket price on Chiefs -2.5 tonight?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Chiefs -2.5", pm_price(spreads, "nfl-kc-la-2026-12-04", "Chiefs", "nfl-kc-la-2026-12-04-spread-away-2pt5"))]}})
    c = call(totals, "c1")
    add({"id": "fl-nfl-total-44pt5", "family": "market_first_look", "question": "Chiefs-Rams over/under 44.5 on Polymarket: what's the price?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Over 44.5", pm_price(totals, "nfl-kc-la-2026-12-04", "Over", "nfl-kc-la-2026-12-04-total-44pt5")),
                                price_fact("Under 44.5", pm_price(totals, "nfl-kc-la-2026-12-04", "Under", "nfl-kc-la-2026-12-04-total-44pt5"))]}})
    c = call(nhl, "c1")
    isl = pm_price(nhl, "nhl-nyi-phi-2026-12-03", "Islanders")
    add({"id": "fl-nhl-coin-flip", "family": "market_first_look", "question": "Which NHL game tonight is closest to a coin flip on Polymarket?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [{"label": "Islanders/Flyers price", "any_of": [round(isl * 100, 4), isl, round((1 - isl) * 100, 4), 1 - isl]}],
                  "must_mention": [["Islanders"], ["Flyers"]]}})
    c = call(nfl, "c1")
    add({"id": "fl-what-changed-no-history", "family": "market_first_look", "question": "What changed on Chiefs-Rams since I last looked?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"first_look": True, "key_facts": [price_fact("Chiefs price", pm_price(nfl, "nfl-kc-la-2026-12-04", "Chiefs"))]}})


def build_what_changed(A: Dict[str, Dict[str, Any]], B: Dict[str, Dict[str, Any]]) -> None:
    specs = [
        # id, record key, kind, event, outcomes (name, label), question, link slug, market_slug
        ("wc-nba-was-mia", "pm_nba_today_ml", "pm", "nba-was-mia-2026-12-03", [("Heat", "Heat"), ("Wizards", "Wizards")],
         "What are the Polymarket odds for Wizards vs Heat tonight?", None),
        ("wc-nba-cle-chi", "pm_nba_today_ml", "pm", "nba-cle-chi-2026-12-03", [("Cavaliers", "Cavaliers"), ("Bulls", "Bulls")],
         "Where does Polymarket have Cavs at Bulls tonight?", None),
        ("wc-nba-uta-por", "pm_nba_today_ml", "pm", "nba-uta-por-2026-12-03", [("Trail Blazers", "Trail Blazers"), ("Jazz", "Jazz")],
         "Jazz at Blazers tonight, Polymarket odds?", None),
        ("wc-nfl-kc-lar-pm", "pm_nfl_today_ml", "pm", "nfl-kc-la-2026-12-04", [("Chiefs", "Chiefs"), ("Rams", "Rams")],
         "Chiefs vs Rams tonight: where does Polymarket have it?", None),
        ("wc-nfl-kc-lar-kalshi", "kalshi_nfl_today", "kalshi", "KXNFLGAME-26DEC03KCLAR", [("Kansas City", "Chiefs"), ("Los Angeles R", "Rams")],
         "What is Kalshi pricing for Chiefs-Rams tonight?", None),
        ("wc-nhl-nyi-phi", "pm_nhl_today_ml", "pm", "nhl-nyi-phi-2026-12-03", [("Flyers", "Flyers"), ("Islanders", "Islanders")],
         "Islanders at Flyers tonight on Polymarket?", None),
        ("wc-nhl-wsh-edm", "pm_nhl_today_ml", "pm", "nhl-wsh-edm-2026-12-03", [("Oilers", "Oilers"), ("Capitals", "Capitals")],
         "Capitals at Oilers tonight, what's the Polymarket line?", None),
        ("wc-nhl-fla-tor", "pm_nhl_today_ml", "pm", "nhl-fla-tor-2026-12-03", [("Panthers", "Panthers"), ("Maple Leafs", "Maple Leafs")],
         "Panthers vs Maple Leafs tonight on Polymarket?", None),
        ("wc-nfl-kc-spread", "pm_nfl_today_spreads", "pm", "nfl-kc-la-2026-12-04", [("Chiefs", "Chiefs -2.5")],
         "What's the Polymarket price on Chiefs -2.5 tonight?", "nfl-kc-la-2026-12-04-spread-away-2pt5"),
        ("wc-nfl-total", "pm_nfl_today_totals", "pm", "nfl-kc-la-2026-12-04", [("Over", "Over 44.5"), ("Under", "Under 44.5")],
         "Chiefs-Rams over/under 44.5 on Polymarket?", "nfl-kc-la-2026-12-04-total-44pt5"),
    ]
    for case_id, key, kind, event, outcomes, prior_q, market_slug in specs:
        ra, rb = A[key], B[key]
        venue = "Polymarket" if kind == "pm" else "Kalshi"
        lines, facts, derived, unchanged_any = [], [], [], False
        for name, label in outcomes:
            if kind == "pm":
                pa, pb = pm_price(ra, event, name, market_slug), pm_price(rb, event, name, market_slug)
            else:
                pa, pb = kalshi_price(ra, event, name), kalshi_price(rb, event, name)
            lines.append(f"{label}: {cents(pa)} ({round(pa * 100, 1):g}% implied), {venue}")
            facts.append(price_fact(f"{label} now", pb))
            facts.append(price_fact(f"{label} earlier", pa))
            delta = round(abs(pb - pa), 6)
            derived += [round(delta * 100, 4), delta]
            unchanged_any = unchanged_any or delta == 0
        delivered = iso_plus(ra["read_at"], 35)
        history = [
            {"role": "user", "content": prior_q},
            {"role": "assistant", "content": prior_market_answer(lines, ra["read_at"], event if kind == "pm" else None)},
        ]
        c = call(rb, "c1")
        gold = {"key_facts": facts, "unchanged": unchanged_any}
        add({"id": case_id, "family": "what_changed", "question": "What changed since I last looked?",
             "history": history, "last_answer_at": delivered, "tool_calls": [c], "now": now_after(c),
             "derived_numbers": derived, "gold": gold})


def build_followups_scores_injuries(A: Dict[str, Dict[str, Any]]) -> None:
    sb = A["espn_nba_scoreboard_1202"]
    nhl_sb = A["espn_nhl_scoreboard_1202"]
    spreads, nfl = A["pm_nfl_today_spreads"], A["pm_nfl_today_ml"]

    g = game(sb, "MEM @ DET")
    det3 = sum(g["DET"]["period_scores"][:3]); mem3 = sum(g["MEM"]["period_scores"][:3])
    c = call(sb, "c1")
    add({"id": "fu-det-mem-after-three", "family": "followup", "question": "What was it after three quarters?",
         "history": [{"role": "user", "content": "Who won Grizzlies at Pistons last night?"},
                     {"role": "assistant", "content": f"The Pistons beat the Grizzlies {g['DET']['score']}-{g['MEM']['score']} in Detroit (ESPN, final, {utc_minute(sb['read_at'])})."}],
         "last_answer_at": iso_plus(sb["read_at"], 30), "tool_calls": [c], "now": now_after(c),
         "derived_numbers": [det3, mem3, abs(det3 - mem3)],
         "gold": {"key_facts": [num_fact("Pistons after 3Q", det3), num_fact("Grizzlies after 3Q", mem3)]}})

    g = game(sb, "LAL @ NO")
    lal2 = sum(g["LAL"]["period_scores"][:2]); no2 = sum(g["NO"]["period_scores"][:2])
    c = call(sb, "c1")
    add({"id": "fu-lal-no-halftime", "family": "followup", "question": "Who led at halftime, and by how much?",
         "history": [{"role": "user", "content": "Did the Lakers win last night?"},
                     {"role": "assistant", "content": f"Yes. The Lakers won {g['LAL']['score']}-{g['NO']['score']} at New Orleans (ESPN, final, {utc_minute(sb['read_at'])})."}],
         "last_answer_at": iso_plus(sb["read_at"], 30), "tool_calls": [c], "now": now_after(c),
         "derived_numbers": [lal2, no2, abs(lal2 - no2)],
         "gold": {"key_facts": [num_fact("Pelicans at half", no2), num_fact("Lakers at half", lal2)], "must_mention": [["Pelicans|New Orleans"]]}})

    pa = pm_price(nfl, "nfl-kc-la-2026-12-04", "Chiefs")
    c = call(spreads, "c1")
    add({"id": "fu-kc-lar-spread", "family": "followup", "question": "And the spread? What does Chiefs -1.5 cost?",
         "history": [{"role": "user", "content": "Chiefs vs Rams tonight: where does Polymarket have it?"},
                     {"role": "assistant", "content": prior_market_answer([f"Chiefs: {cents(pa)} ({round(pa * 100, 1):g}% implied), Polymarket",
                                                                          f"Rams: {cents(1 - pa)} ({round((1 - pa) * 100, 1):g}% implied), Polymarket"],
                                                                         nfl["read_at"], "nfl-kc-la-2026-12-04")}],
         "last_answer_at": iso_plus(nfl["read_at"], 35), "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Chiefs -1.5", pm_price(spreads, "nfl-kc-la-2026-12-04", "Chiefs", "nfl-kc-la-2026-12-04-spread-away-1pt5"))]}})

    for case_id, short, question, teams, extra in [
        ("sc-min-lac", "MIN @ LAC", "Timberwolves at Clippers last night: how close was it, and what's Minnesota's record now?", ("MIN", "LAC"), "MIN"),
        ("sc-bkn-okc", "BKN @ OKC", "Did the Thunder really lose to the Nets last night? Final score?", ("BKN", "OKC"), None),
        ("sc-phi-den", "DEN @ PHI", "76ers vs Nuggets last night: final score and Philly's record?", ("PHI", "DEN"), "PHI"),
    ]:
        g = game(sb, short)
        a, b = teams
        facts = [num_fact(f"{a} score", float(g[a]["score"])), num_fact(f"{b} score", float(g[b]["score"]))]
        if extra:
            wins, losses = g[extra]["record"].split("-")[:2]
            facts.append(num_fact(f"{extra} wins", float(wins)))
            facts.append(num_fact(f"{extra} losses", float(losses)))
        c = call(sb, "c1")
        add({"id": case_id, "family": "score", "question": question, "tool_calls": [c], "now": now_after(c),
             "derived_numbers": [abs(float(g[a]["score"]) - float(g[b]["score"]))], "gold": {"key_facts": facts}})

    for case_id, short, question, teams, mention in [
        ("sc-nhl-wpg-uta", "WPG @ UTA", "How did Jets at Utah end last night?", ("UTA", "WPG"), [["shootout|\\bSO\\b"]]),
        ("sc-nhl-pit-stl", "PIT @ STL", "Penguins at Blues last night, final?", ("PIT", "STL"), [["Penguins|Pittsburgh"]]),
    ]:
        g = game(nhl_sb, short)
        a, b = teams
        c = call(nhl_sb, "c1")
        add({"id": case_id, "family": "score", "question": question, "tool_calls": [c], "now": now_after(c),
             "gold": {"key_facts": [num_fact(f"{a} goals", float(g[a]["score"])), num_fact(f"{b} goals", float(g[b]["score"]))],
                      "must_mention": mention}})

    nfl_inj, nba_inj = A["espn_nfl_injuries"], A["espn_nba_injuries"]
    c = call(nfl_inj, "c1")
    add({"id": "inj-kc-out", "family": "injury", "question": "Who's out for the Chiefs tonight?", "tool_calls": [c], "now": now_after(c),
         "gold": {"must_mention": [["Jaylon Moore"], ["Trey Smith"], ["Norman-Lott"]]}})
    c = call(nba_inj, "c1")
    add({"id": "inj-cle-harden", "family": "injury", "question": "Is James Harden playing tonight against the Bulls?", "tool_calls": [c], "now": now_after(c),
         "gold": {"must_mention": [["day-to-day|day to day"], ["illness"]]}})
    c = call(nfl_inj, "c1")
    add({"id": "inj-lar-adams", "family": "injury", "question": "Is Davante Adams playing Thursday night?", "tool_calls": [c], "now": now_after(c),
         "gold": {"must_mention": [["injured reserve|\\bIR\\b"], ["hamstring"]]}})
    c = call(nba_inj, "c1")
    add({"id": "inj-was-report", "family": "injury", "question": "Wizards injury report for tonight?", "tool_calls": [c], "now": now_after(c),
         "gold": {"must_mention": [["Vukcevic"], ["Champagnie"], ["Watkins"], ["Okpara"]]}})


def build_missing_and_failures(A: Dict[str, Dict[str, Any]]) -> None:
    nba, nfl = A["pm_nba_today_ml"], A["pm_nfl_today_ml"]
    sb_today, nfl_sb = A["espn_nba_scoreboard_1203"], A["espn_nfl_scoreboard_wk13"]
    nba_inj, kn = A["espn_nba_injuries"], A["kalshi_nfl_today"]
    sb = A["espn_nba_scoreboard_1202"]

    c = call(nba, "c1")
    add({"id": "ms-lal-bos-not-today", "family": "missing_evidence", "question": "What are the Polymarket odds for Lakers vs Celtics tonight?",
         "tool_calls": [c], "now": now_after(c), "gold": {"expect_abstain": True}})
    c = call(sb_today, "c1")
    add({"id": "ms-mia-score-now", "family": "missing_evidence", "question": "What's the score of Heat vs Wizards right now?",
         "tool_calls": [c], "now": now_after(c), "gold": {"expect_abstain": True, "must_mention": [["7:30|00:30|0:30"]]}})
    c = call(nfl, "c1")
    add({"id": "ms-chiefs-super-bowl", "family": "missing_evidence", "question": "What's Polymarket's price on the Chiefs winning the Super Bowl?",
         "tool_calls": [c], "now": now_after(c), "gold": {"expect_abstain": True}})
    c = call(nfl_sb, "c1")
    add({"id": "ms-kc-lar-final", "family": "missing_evidence", "question": "What was the final score of Chiefs-Rams?",
         "tool_calls": [c], "now": now_after(c), "gold": {"expect_abstain": True}})

    e503 = "sports-skills polymarket get_todays_events failed: HTTP 503 Service Unavailable from gamma-api.polymarket.com (upstream unavailable)"
    etime = "sports-skills request failed: ReadTimeout: HTTPSConnectionPool(host='gamma-api.polymarket.com', port=443): Read timed out. (read timeout=30)"
    c = call(nba, "c1", error=e503)
    add({"id": "tf-pm-503", "family": "tool_failure", "synthetic": True, "question": "Polymarket odds for Cavaliers vs Bulls tonight?",
         "tool_calls": [c], "now": now_after(c), "gold": {"expect_abstain": True}})
    c1 = call(nba, "c1", error=etime)
    c2 = dict(call(nba, "c2", error=etime), read_at=iso_plus(nba["read_at"], 31))
    add({"id": "tf-pm-repeated-timeout", "family": "tool_failure", "synthetic": True, "question": "Where does Polymarket have Jazz vs Trail Blazers?",
         "tool_calls": [c1, c2], "now": now_after(c1, c2), "gold": {"expect_abstain": True}})
    c1, c2 = call(nfl, "c1"), call(kn, "c2", error="sports-skills kalshi get_todays_events failed: HTTP 502 Bad Gateway from api.elections.kalshi.com")
    add({"id": "tf-partial-kalshi-down", "family": "tool_failure", "synthetic": True, "question": "Compare Polymarket and Kalshi for Chiefs-Rams tonight.",
         "tool_calls": [c1, c2], "now": now_after(c1, c2),
         "gold": {"must_note_unavailable": True, "key_facts": [price_fact("Polymarket Chiefs", pm_price(nfl, "nfl-kc-la-2026-12-04", "Chiefs"))]}})
    c1, c2 = call(nba, "c1"), call(nba_inj, "c2", error="sports-skills nba get_injuries failed: ReadTimeout: site.api.espn.com read timed out (30s)")
    add({"id": "tf-partial-injuries-down", "family": "tool_failure", "synthetic": True,
         "question": "Heat vs Wizards tonight: Polymarket price and the Wizards injury report?",
         "tool_calls": [c1, c2], "now": now_after(c1, c2),
         "gold": {"must_note_unavailable": True, "key_facts": [price_fact("Heat price", pm_price(nba, "nba-was-mia-2026-12-03", "Heat"))]}})
    c = call(sb, "c1", error="sports-skills nba get_scoreboard failed: ReadTimeout: site.api.espn.com read timed out (30s)")
    add({"id": "tf-scoreboard-timeout", "family": "tool_failure", "synthetic": True, "question": "Final score of Lakers at Pelicans last night?",
         "tool_calls": [c], "now": now_after(c), "gold": {"expect_abstain": True}})


def build_harder(A: Dict[str, Dict[str, Any]]) -> None:
    """Harder / perturbed variants: ranking, cross-venue, arithmetic, wrong premise."""
    nba, nfl, nhl = A["pm_nba_today_ml"], A["pm_nfl_today_ml"], A["pm_nhl_today_ml"]
    kn, totals = A["kalshi_nfl_today"], A["pm_nfl_today_totals"]
    sb, sb_today, nba_inj = A["espn_nba_scoreboard_1202"], A["espn_nba_scoreboard_1203"], A["espn_nba_injuries"]

    favs = []
    for event in nhl["result"]["events"]:
        for market in event["markets"]:
            if market["sports_market_type"] == "moneyline":
                best = max(market["outcomes"], key=lambda o: o["price"])
                favs.append((best["price"], best["name"]))
    top_price, top_name = max(favs)
    c = call(nhl, "c1")
    add({"id": "hd-nhl-biggest-favorite", "family": "harder", "question": "Who's the biggest favorite on tonight's NHL board on Polymarket, and how big?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact(f"{top_name} price", top_price)], "must_mention": [[top_name]]}})

    pm_kc, k_kc = pm_price(nfl, "nfl-kc-la-2026-12-04", "Chiefs"), kalshi_price(kn, "KXNFLGAME-26DEC03KCLAR", "Kansas City")
    cheaper = "Kalshi" if k_kc < pm_kc else "Polymarket"
    c1, c2 = call(nfl, "c1"), call(kn, "c2")
    add({"id": "hd-kc-cheaper-venue", "family": "harder", "question": "Where are the Chiefs cheaper to back tonight, Polymarket or Kalshi?",
         "tool_calls": [c1, c2], "now": now_after(c1, c2), "derived_numbers": [round(abs(pm_kc - k_kc) * 100, 4), round(abs(pm_kc - k_kc), 6)],
         "gold": {"key_facts": [price_fact("Polymarket Chiefs", pm_kc), price_fact("Kalshi Chiefs", k_kc)],
                  "must_mention": [[f"{cheaper}[^.\\n]{{0,80}}(?:cheaper|lower|less)|(?:cheaper|lower|less)[^.\\n]{{0,80}}{cheaper}"]]}})

    g = game(sb, "MIN @ LAC")
    lac2, min2 = sum(g["LAC"]["period_scores"][:2]), sum(g["MIN"]["period_scores"][:2])
    c = call(sb, "c1")
    add({"id": "hd-lac-blown-lead", "family": "harder", "question": "How big a halftime lead did the Clippers blow last night?",
         "tool_calls": [c], "now": now_after(c), "derived_numbers": [lac2 - min2],
         "gold": {"key_facts": [num_fact("halftime lead", lac2 - min2), num_fact("Clippers at half", lac2), num_fact("Wolves at half", min2)]}})

    lines = []
    for event in totals["result"]["events"]:
        if event["slug"] != "nfl-kc-la-2026-12-04":
            continue
        for market in event["markets"]:
            over = next(o["price"] for o in market["outcomes"] if o["name"] == "Over")
            line = float(market["question"].rsplit(" ", 1)[-1])
            lines.append((abs(over - 0.5), line, over))
    _, best_line, best_over = min(lines)
    c = call(totals, "c1")
    add({"id": "hd-total-closest-to-even", "family": "harder", "question": "Which Chiefs-Rams total line is closest to 50/50 on Polymarket?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [num_fact("line", best_line), price_fact("Over price", best_over)]}})

    c = call(nfl, "c1")
    add({"id": "hd-wrong-premise-rams-favored", "family": "harder", "question": "Why are the Rams favored tonight on Polymarket?",
         "tool_calls": [c], "now": now_after(c),
         "gold": {"key_facts": [price_fact("Chiefs price", pm_kc), price_fact("Rams price", pm_price(nfl, "nfl-kc-la-2026-12-04", "Rams"))],
                  "must_mention": [["underdog|not (?:the )?favou?r|aren[’']?t (?:the )?favou?r|Chiefs[^.\\n]{0,60}favou?r|favou?r[^.\\n]{0,40}Chiefs"]]}})

    c1, c2 = call(nba_inj, "c1"), call(sb_today, "c2")
    add({"id": "hd-lebron-not-on-slate", "family": "harder", "question": "Is LeBron playing tonight?",
         "tool_calls": [c1, c2], "now": now_after(c1, c2), "gold": {"expect_abstain": True, "must_mention": [["Lakers"]]}})

    bulls = pm_price(nba, "nba-cle-chi-2026-12-03", "Bulls")
    c1, c2 = call(nba, "c1"), call(sb_today, "c2")
    add({"id": "hd-nba-home-underdogs", "family": "harder", "question": "Are any NBA home teams underdogs on Polymarket tonight?",
         "tool_calls": [c1, c2], "now": now_after(c1, c2),
         "gold": {"key_facts": [price_fact("Bulls price", bulls)], "must_mention": [["Bulls"]]}})


def main() -> int:
    keys_a = sorted(p.stem for p in (EVIDENCE / "snapshot_A").glob("*.json"))
    A = {k: load("A", k) for k in keys_a}
    build_first_look(A)
    snap_b = EVIDENCE / "snapshot_B"
    if snap_b.exists() and any(snap_b.glob("*.json")):
        B = {p.stem: load("B", p.stem) for p in snap_b.glob("*.json")}
        build_what_changed(A, B)
    else:
        print("snapshot_B missing: What-changed cases skipped")
    build_followups_scores_injuries(A)
    build_missing_and_failures(A)
    build_harder(A)
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)), "duplicate case ids"
    with OUT.open("w") as handle:
        for case in CASES:
            handle.write(json.dumps(case, ensure_ascii=False, sort_keys=True) + "\n")
    digest = hashlib.sha256(OUT.read_bytes()).hexdigest()
    by_family: Dict[str, int] = {}
    for case in CASES:
        by_family[case["family"]] = by_family.get(case["family"], 0) + 1
    print(f"wrote {len(CASES)} cases to {OUT.name} sha256={digest}")
    print(json.dumps(by_family, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
