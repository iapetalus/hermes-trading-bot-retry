#!/usr/bin/env python3
"""Daily ClinicalTrials.gov change collector.

Pulls every study whose "last update posted" falls in a window, stores a
snapshot, and diffs it against the previous snapshot to emit change events.

No API key. Stdlib only.

Usage:
  python3 collect.py --days 7            # backfill the last 7 days
  python3 collect.py --today             # today's delta only
  python3 collect.py --report            # change events across stored days
  python3 collect.py --events out.json   # bad-news event feed, ticker-matched
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta

API = "https://clinicaltrials.gov/api/v2/studies"
FIELDS = ",".join(
    [
        "NCTId",
        "BriefTitle",
        "OverallStatus",
        "LeadSponsorName",
        "LeadSponsorClass",
        "EnrollmentCount",
        "PrimaryCompletionDate",
        "LastUpdatePostDate",
        "Phase",
        "StudyType",
        "Condition",
        "InterventionName",
    ]
)
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
UA = "clinicaltrials-delta/0.1 (personal research)"


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as exc:  # noqa: BLE001
            if attempt == 3:
                raise
            print(f"  retry {attempt + 1} after {exc}", file=sys.stderr)
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("unreachable")


def flatten(study: dict) -> dict:
    p = study.get("protocolSection", {})
    ident = p.get("identificationModule", {})
    status = p.get("statusModule", {})
    sponsor = p.get("sponsorCollaboratorsModule", {}).get("leadSponsor", {})
    design = p.get("designModule", {})
    conditions = p.get("conditionsModule", {})
    arms = p.get("armsInterventionsModule", {})
    return {
        "nct": ident.get("nctId"),
        "title": ident.get("briefTitle"),
        "status": status.get("overallStatus"),
        "why_stopped": status.get("whyStopped"),
        "sponsor": sponsor.get("name"),
        "sponsor_class": sponsor.get("class"),
        "phases": design.get("phases", []),
        "study_type": design.get("studyType"),
        "enrollment": (design.get("enrollmentInfo") or {}).get("count"),
        "enrollment_type": (design.get("enrollmentInfo") or {}).get("type"),
        "primary_completion": (status.get("primaryCompletionDateStruct") or {}).get("date"),
        "primary_completion_type": (status.get("primaryCompletionDateStruct") or {}).get("type"),
        "start": (status.get("startDateStruct") or {}).get("date"),
        "last_update": (status.get("lastUpdatePostDateStruct") or {}).get("date"),
        "conditions": conditions.get("condition", []),
        "interventions": [
            i.get("name") for i in arms.get("interventions", []) if i.get("name")
        ],
    }


def fetch_day(day: str) -> list[dict]:
    """Every study whose last update posted is exactly `day`."""
    out: list[dict] = []
    token = None
    while True:
        params = {
            "filter.advanced": f"AREA[LastUpdatePostDate]RANGE[{day},{day}]",
            "pageSize": "1000",
            "fields": FIELDS,
        }
        if token:
            params["pageToken"] = token
        data = _get(API + "?" + urllib.parse.urlencode(params))
        out.extend(flatten(s) for s in data.get("studies", []))
        token = data.get("nextPageToken")
        if not token:
            break
    return out


def snapshot_path(day: str) -> str:
    return os.path.join(DATA, f"snapshot-{day}.jsonl")


def save(day: str, rows: list[dict]) -> None:
    os.makedirs(DATA, exist_ok=True)
    with open(snapshot_path(day), "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def load(day: str) -> dict[str, dict] | None:
    path = snapshot_path(day)
    if not os.path.exists(path):
        return None
    rows = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            rows[r["nct"]] = r
    return rows


BAD_STATUS = {"TERMINATED", "SUSPENDED", "WITHDRAWN"}


def diff(prev: dict[str, dict], cur: dict[str, dict]) -> list[dict]:
    events = []
    for nct, now in cur.items():
        before = prev.get(nct)
        if not before:
            continue
        ev = {"nct": nct, "sponsor": now["sponsor"], "title": now["title"],
              "updated": now["last_update"], "kinds": []}
        if before["status"] != now["status"]:
            ev["kinds"].append("status")
            ev["from_status"] = before["status"]
            ev["to_status"] = now["status"]
            ev["why_stopped"] = now.get("why_stopped")
        if before["primary_completion"] and now["primary_completion"] \
                and before["primary_completion"] != now["primary_completion"]:
            ev["kinds"].append("pcd")
            ev["from_pcd"] = before["primary_completion"]
            ev["to_pcd"] = now["primary_completion"]
        if before["enrollment"] and now["enrollment"] \
                and before["enrollment"] != now["enrollment"]:
            ev["kinds"].append("enrollment")
            ev["from_n"] = before["enrollment"]
            ev["to_n"] = now["enrollment"]
        if ev["kinds"]:
            events.append(ev)
    return events


def sec_tickers() -> dict[str, str]:
    """SEC's free company name to ticker map (no key)."""
    req = urllib.request.Request(
        "https://www.sec.gov/files/company_tickers.json",
        headers={"User-Agent": UA},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        raw = json.load(r)
    return {v["title"].upper(): v["ticker"] for v in raw.values()}


NOISE = re.compile(
    r"\b(inc|incorporated|co|corp|corporation|ltd|limited|llc|plc|pharmaceuticals?|"
    r"pharma|biosciences?|biopharma|therapeutics?|research|development|company|"
    r"group|holdings?|ag|nv|sa|gmbh|kgaa|s\.a\.)\b"
)


def norm(name: str) -> str:
    s = NOISE.sub("", (name or "").upper())
    return re.sub(r"[^A-Z0-9 ]", " ", s).strip()


def match_ticker(sponsor: str, tickers: dict[str, str]) -> tuple[str, str] | None:
    n = norm(sponsor)
    if len(n) < 5:
        return None
    for name, tic in tickers.items():
        if name.startswith(n[:14]) or n[:14] in name:
            return name, tic
    return None


def build_events(path: str) -> int:
    tickers = sec_tickers()
    files = sorted(f for f in os.listdir(DATA) if f.startswith("snapshot-"))
    seen = set()
    events = []
    for f in files:
        day = f[len("snapshot-"):-len(".jsonl")]
        with open(os.path.join(DATA, f), encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                if r["sponsor_class"] != "INDUSTRY":
                    continue
                if r["study_type"] != "INTERVENTIONAL":
                    continue
                if r["status"] not in BAD_STATUS:
                    continue
                if r["nct"] in seen:
                    continue
                seen.add(r["nct"])
                hit = match_ticker(r["sponsor"], tickers)
                events.append({
                    "event": "trial_status_bad",
                    "nct": r["nct"],
                    "posted": r["last_update"],
                    "collected": day,
                    "status": r["status"],
                    "why_stopped": r["why_stopped"],
                    "sponsor": r["sponsor"],
                    "ticker": hit[1] if hit else None,
                    "filer": hit[0] if hit else None,
                    "phases": r["phases"],
                    "conditions": r["conditions"],
                    "enrollment": r["enrollment"],
                    "title": r["title"],
                })
    events.sort(key=lambda e: (e["posted"] or "", e["nct"]), reverse=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"generated": date.today().isoformat(),
                   "count": len(events),
                   "matched_to_listed": sum(1 for e in events if e["ticker"]),
                   "events": events}, fh, indent=2)
    print(f"{len(events)} events, {sum(1 for e in events if e['ticker'])} ticker-matched -> {path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--today", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--events", metavar="OUT")
    args = ap.parse_args()

    if args.events:
        return build_events(args.events)

    if args.report:
        days = sorted(f[len("snapshot-"):-len(".jsonl")] for f in os.listdir(DATA)
                      if f.startswith("snapshot-"))
        allday = []
        for a, b in zip(days, days[1:]):
            pa, pb = load(a), load(b)
            if pa and pb:
                allday.extend(diff(pa, pb))
        bad = [e for e in allday if "status" in e["kinds"]
               and e.get("to_status") in BAD_STATUS]
        print(f"days stored: {len(days)} ({days[0]} to {days[-1]})")
        print(f"change events: {len(allday)} · status→bad: {len(bad)}")
        for e in bad[:25]:
            print(f"- {e['updated']} {e['nct']} {e['from_status']}→{e['to_status']}"
                  f" · {e['sponsor']} · {(e['title'] or '')[:70]}")
        return 0

    today = date.today()
    days = [today.isoformat()] if args.today else [
        (today - timedelta(days=i)).isoformat() for i in range(args.days - 1, -1, -1)
    ]
    for day in days:
        rows = fetch_day(day)
        save(day, rows)
        print(f"{day}: {len(rows)} studies updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
