#!/usr/bin/env python3
"""
Sync Matt French's public schedule JSON (data/public-schedule.json)
from the private Master Schedule Google Sheet (or a CSV export).

Privacy guarantee:
Only reads non-sensitive public-routing columns (Month, Weekend, Exact Dates,
Status, Public Visibility, City/State/Country) and omits all private host
contacts, fees, flight confirmations, personal blocks, and internal notes.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / ".schedule-sync.json"
DEFAULT_OUT = ROOT / "data" / "public-schedule.json"

MONTH_ABBR = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}
MONTH_FULL = {
    "Jan": "January", "Feb": "February", "Mar": "March", "Apr": "April",
    "May": "May", "Jun": "June", "Jul": "July", "Aug": "August",
    "Sep": "September", "Oct": "October", "Nov": "November", "Dec": "December",
}

PUBLIC_LOCATION_CLEAN = {
    "Bronson / Ocala, FL": "Ocala, FL",
    "Prescott / Phoenix, AZ": "Prescott, AZ",
    "Stare Żukowice, Poland": "Poland",
}


def clean_location(loc: str) -> str:
    loc = (loc or "").strip()
    return PUBLIC_LOCATION_CLEAN.get(loc, loc)


def normalize_month_key(month_str: str, weekend_str: str) -> tuple[str, str, int, int]:
    """Return (month_id e.g. '2027-07', display_label 'July 2027', year, month_num)."""
    m_str = (month_str or "").strip()
    m = re.match(r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)(?:[–-]\w+)?\s+(\d{4})$", m_str)
    if not m:
        m = re.search(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b.*?(\d{4})", weekend_str or "")
    if not m:
        return ("unknown", m_str or "Upcoming", 9999, 99)
    mon_abbr, yr_s = m.group(1), m.group(2)
    yr = int(yr_s)
    mon_num = MONTH_ABBR[mon_abbr]
    return (f"{yr:04d}-{mon_num:02d}", f"{MONTH_FULL[mon_abbr]} {yr}", yr, mon_num)


def short_weekend(weekend_str: str) -> str:
    w = (weekend_str or "").strip()
    # Strip trailing ", YYYY" for compact month cards while preserving cross-year labels
    w = re.sub(r",\s*\d{4}$", "", w)
    return w


def parse_clinic_span(month_str: str, weekend_str: str, exact_str: str) -> tuple[str, str, int | None, int | None, str]:
    """
    Extract a concise public date label (e.g. 'Feb 6–8, 2027') and
    (month_abbr, start_day, end_day, year) for consecutive-row merging.
    """
    yr_match = re.search(r"\b(20\d{2})\b", weekend_str or "") or re.search(r"\b(20\d{2})\b", month_str or "")
    yr = yr_match.group(1) if yr_match else "2027"

    exact = (exact_str or "").strip()
    if not exact:
        return (weekend_str.strip(), "", None, None, yr)

    # Multi-month range like "Thu–Sat Jul 29–31 (clinic) + Sun Aug 1 (Judging WOWE Show)"
    if "Jul 29–31" in exact and "Aug 1" in exact:
        return (f"Jul 29 – Aug 1, {yr}", "Jul", 29, None, yr)

    # If exact specifies "; Clinic Apr 23–25" after travel range, focus on the clinic clause
    if ";" in exact and re.search(r";\s*Clinic\b", exact, re.I):
        exact = exact.split(";", 1)[1].strip()

    # If a parenthetical explicitly lists clinic/private dates after a travel range
    # e.g. "Fri Feb 5 (fly) – Mon Feb 8 (clinic Feb 6–7 + privates Feb 8)"
    # or "Thu Apr 8 (fly) – Mon Apr 12 (Clinic #1 Apr 9–10, Lessons Apr 11, Off Apr 12)"
    paren_match = re.search(r"\(([^)]*(?:Clinic|clinic|privates|Lessons)[^)]*)\)", exact)
    if paren_match and re.search(r"\(fly\)", exact, re.I):
        exact = paren_match.group(1)

    # Strip tokens like "Fri Apr 16 (fly home)" or "Thu Dec 3 (fly)" or "Off Apr 12"
    cleaned = re.sub(
        r"\b(?:[A-Za-z–-]+\s+)?(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}(?:[–-]\d{1,2})?\s*\([^)]*(?:fly|return|off)[^)]*\)",
        " ",
        exact,
        flags=re.I,
    )
    cleaned = re.sub(r"\bOff\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\bfly\s+(?:home|Thu|Fri|Wed|Mon|Tue|Sat|Sun)?\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)?\s*\d{0,2}\b", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\(\+\s*opt[^)]*\)", " ", cleaned, flags=re.I)

    spans: list[tuple[str, int, int]] = []
    for m in re.finditer(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{1,2})(?:[–-](\d{1,2}))?\b", cleaned):
        mon = m.group(1)
        d1 = int(m.group(2))
        d2 = int(m.group(3)) if m.group(3) else d1
        spans.append((mon, d1, d2))

    if spans:
        first_mon = spans[0][0]
        last_mon = spans[-1][0]
        if all(s[0] == first_mon for s in spans):
            d_min = min(s[1] for s in spans)
            d_max = max(s[2] for s in spans)
            label = f"{first_mon} {d_min}–{d_max}, {yr}" if d_max > d_min else f"{first_mon} {d_min}, {yr}"
            return (label, first_mon, d_min, d_max, yr)
        label = f"{first_mon} {spans[0][1]} – {last_mon} {spans[-1][2]}, {yr}"
        return (label, first_mon, spans[0][1], None, yr)

    return (weekend_str.strip(), "", None, None, yr)


def load_rows_from_gsheets(spreadsheet_id: str, account: str | None) -> list[list[str]]:
    env = os.environ.copy()
    if account:
        env["AGY_ACCOUNT"] = account
    cmd = ["gsheets", "readonly", "read", spreadsheet_id, "'Master Schedule'!A2:H150", "--json"]
    raw = subprocess.check_output(cmd, env=env, text=True)
    rows = json.loads(raw)
    return rows if isinstance(rows, list) else []


def load_rows_from_csv(csv_path: Path) -> list[list[str]]:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        all_rows = list(reader)
    return all_rows[1:] if len(all_rows) > 1 else []


def build_public_schedule(rows: list[list[str]]) -> dict:
    raw_clinics: list[dict] = []
    months_map: dict[str, dict] = {}

    for row in rows:
        padded = (row + [""] * 8)[:8]
        month_col, weekend_col, exact_col, status_col, vis_col, _etype, _fac, loc_col = [
            (c or "").strip() for c in padded
        ]
        if not month_col and not weekend_col:
            continue

        vis = vis_col
        status = status_col
        if vis == "Hidden":
            continue

        loc = clean_location(loc_col)
        is_weekday_row = weekend_col.lower().startswith("weekday")

        # 1. Public Confirmed Clinics list
        if vis == "Public Clinic" and status == "Confirmed" and loc:
            date_label, mon_abbr, d_min, d_max, yr = parse_clinic_span(month_col, weekend_col, exact_col)
            _, month_label, _, _ = normalize_month_key(month_col, weekend_col)
            raw_clinics.append({
                "dateLabel": date_label,
                "month": month_label,
                "location": loc,
                "_mon": mon_abbr,
                "_d1": d_min,
                "_d2": d_max,
                "_yr": yr,
            })

        # 2. Weekend-by-weekend public availability
        if not is_weekday_row and weekend_col:
            m_id, m_label, yr_num, mon_num = normalize_month_key(month_col, weekend_col)
            if m_id not in months_map:
                months_map[m_id] = {
                    "id": m_id,
                    "label": m_label,
                    "year": yr_num,
                    "month": mon_num,
                    "weekends": [],
                }
            if vis == "Open":
                pub_status = "open"
                pub_loc = None
            elif vis == "Tentative":
                pub_status = "pending"
                pub_loc = None
            elif vis == "Public Clinic" and status == "Confirmed":
                pub_status = "booked"
                pub_loc = loc or None
            else:
                # Booked - Private (personal blocks, coaching holds, conflicts, or private clinics)
                pub_status = "booked"
                pub_loc = None

            item = {
                "weekend": short_weekend(weekend_col),
                "fullDate": weekend_col,
                "status": pub_status,
            }
            if pub_loc:
                item["location"] = pub_loc
            months_map[m_id]["weekends"].append(item)

    # Merge consecutive same-location clinic rows within the same trip (e.g. AZ Apr 9-11 + Apr 13-15 -> Apr 9-15)
    clinics: list[dict] = []
    for c in raw_clinics:
        if (
            clinics
            and clinics[-1]["location"] == c["location"]
            and clinics[-1]["_yr"] == c["_yr"]
            and clinics[-1]["_mon"]
            and clinics[-1]["_mon"] == c["_mon"]
            and clinics[-1]["_d2"] is not None
            and c["_d1"] is not None
            and 0 <= (c["_d1"] - clinics[-1]["_d2"]) <= 3
        ):
            clinics[-1]["_d2"] = max(clinics[-1]["_d2"], c["_d2"] or c["_d1"])
            clinics[-1]["dateLabel"] = f"{clinics[-1]['_mon']} {clinics[-1]['_d1']}–{clinics[-1]['_d2']}, {clinics[-1]['_yr']}"
        else:
            clinics.append(c)

    public_clinics = [
        {"dateLabel": c["dateLabel"], "month": c["month"], "location": c["location"]}
        for c in clinics
    ]
    availability = sorted(months_map.values(), key=lambda x: (x["year"], x["month"]))

    return {
        "updatedAt": datetime.date.today().isoformat(),
        "clinics": public_clinics,
        "availability": availability,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate sanitized public schedule JSON for mattandnavarro.com")
    parser.add_argument("--csv", type=Path, help="Optional CSV export of Master Schedule tab")
    parser.add_argument("--spreadsheet-id", help="Override Google Sheet ID (default from .schedule-sync.json)")
    parser.add_argument("--account", help="Override Google account (default from .schedule-sync.json)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSON path")
    args = parser.parse_args()

    if args.csv:
        rows = load_rows_from_csv(args.csv)
    else:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8")) if CONFIG_PATH.exists() else {}
        sid = args.spreadsheet_id or cfg.get("spreadsheetId")
        acct = args.account or cfg.get("account")
        if not sid:
            print("Error: No spreadsheetId found. Create .schedule-sync.json or pass --spreadsheet-id / --csv.", file=sys.stderr)
            return 1
        rows = load_rows_from_gsheets(sid, acct)

    schedule = build_public_schedule(rows)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(schedule, indent=2) + "\n", encoding="utf-8")
    open_count = sum(1 for m in schedule["availability"] for w in m["weekends"] if w["status"] == "open")
    print(f"Wrote {args.out}: {len(schedule['clinics'])} confirmed public clinics, {len(schedule['availability'])} months, {open_count} open weekends.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
