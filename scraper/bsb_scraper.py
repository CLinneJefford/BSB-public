#!/usr/bin/env python3
"""
Builds data/bsb.json for the Halo-BSB desk display.

Data comes from the same JSON files the British Superbike website itself loads:
  riders    {LOC}/json/results/<year>/42/_standings_new.json
  results   {LOC}/json/results/<year>/<sessionId>.json
  calendar  {LOC}/json/results/<year>/42/_rounds.json  (sessions with real times)
            {LOC}/json/_rounds.json                    (next season dates, before sessions exist)
  news      {LOC}/json/news/<year>/_year.json
Teams standings are read from the (server-rendered) /standings/team page.

Each section is updated independently. If one fails, the previous good data for that
section is kept and its status is set to "stale".
"""
import datetime as dt
import gzip
import json
import os
import re
import sys
import time

import requests
from bs4 import BeautifulSoup

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

SITE = "https://www.britishsuperbike.com"
LOC = "https://msvwebbsb.z33.web.core.windows.net"
CHAMP = 42                      # British Superbikes
OUT = "data/bsb.json"
DEBUG = "debug"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BSB-Halo-relay/1.0; personal desk display)"}

SERIES = {1: "ZYN British Superbike", 2: "Quattro Group British Supersport",
          3: "Pirelli British Sportbike", 4: "Pirelli National Superstock",
          5: "1pMobile National Junior Sportbike"}

# Approximate circuit coordinates, used only for the weather forecast.
CIRCUITS = {
    "oulton": (53.177, -2.613), "donington": (52.831, -1.375),
    "knockhill": (56.130, -3.508), "snetterton": (52.465, 0.946),
    "brands": (51.357, 0.262), "thruxton": (51.209, -1.579),
    "cadwell": (53.310, -0.059), "assen": (52.962, 6.523),
    "silverstone": (52.072, -1.017),
}
TZ_NAMES = {"BST": "Europe/London", "GMT": "Europe/London", "UTC": "UTC",
            "CEST": "Europe/Amsterdam", "CET": "Europe/Amsterdam"}
TZ_FIXED = {"BST": 1, "GMT": 0, "UTC": 0, "CEST": 2, "CET": 1}

warnings = []
_cache = {}


def warn(msg):
    print("WARNING:", msg)
    warnings.append(msg)


# ------------------------------------------------------------------ fetching
def fetch_json(path):
    """GET a JSON file from the data host. The host may send it gzip-compressed."""
    url = f"{LOC}{path}?v={int(time.time())}"
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    raw = r.content
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    text = raw.decode("utf-8-sig")
    os.makedirs(DEBUG, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9]+", "_", path).strip("_")
    with open(f"{DEBUG}/{name}.json", "w", encoding="utf-8") as f:
        f.write(text[:200000])
    return json.loads(text)


def fetch_html(path, debug_name):
    r = requests.get(SITE + path, headers=HEADERS, timeout=30)
    r.raise_for_status()
    os.makedirs(DEBUG, exist_ok=True)
    with open(f"{DEBUG}/{debug_name}.html", "w", encoding="utf-8") as f:
        f.write(r.text)
    return r.text


def get_rounds(year):
    """Round list with sessions for one season, or None if not published."""
    if year not in _cache:
        try:
            data = fetch_json(f"/json/results/{year}/{CHAMP}/_rounds.json")
            _cache[year] = data if isinstance(data, list) and data else None
        except Exception as e:
            print(f"(no rounds file for {year}: {e})")
            _cache[year] = None
    return _cache[year]


# ------------------------------------------------------------------- helpers
def clean_text(t):
    """Swap typographic characters the display fonts may not have."""
    for a, b in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"'),
                 ("\u2013", "-"), ("\u2014", "-"), ("\u00a0", " ")):
        t = t.replace(a, b)
    return re.sub(r"\s+", " ", t).strip()


def to_int(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


def venue_coords(venue):
    v = (venue or "").lower()
    for key, (lat, lon) in CIRCUITS.items():
        if key in v:
            return lat, lon
    return None, None


def local_to_utc(local, tzname):
    """Naive local datetime + 'BST'/'GMT'/... -> aware UTC datetime."""
    if ZoneInfo is not None:
        try:
            return local.replace(tzinfo=ZoneInfo(TZ_NAMES.get(tzname, "Europe/London"))).astimezone(dt.timezone.utc)
        except Exception:
            pass
    off = dt.timedelta(hours=TZ_FIXED.get(tzname, 1))
    return (local - off).replace(tzinfo=dt.timezone.utc)


def iso_z(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def race_sessions(rnd):
    """The BSB race sessions of one round (Type 2 = race), oldest first."""
    for ser in rnd.get("Series") or []:
        if ser.get("ChampionshipID") == CHAMP:
            s = [x for x in ser.get("Sessions") or []
                 if x.get("Type") == 2 and (x.get("Name") or "").lower().startswith("race")]
            return sorted(s, key=lambda x: x["DateTime"])
    return []


# ------------------------------------------------------------------- riders
def build_riders(now):
    for year in (now.year, now.year - 1):
        for fname in ("_standings_new.json", "_standings.json"):
            try:
                data = fetch_json(f"/json/results/{year}/{CHAMP}/{fname}")
            except Exception as e:
                print(f"(riders {year}/{fname}: {e})")
                continue
            rows = []
            for x in sorted(data, key=lambda r: to_int(r.get("Position")) or 999):
                pos, pts = to_int(x.get("Position")), to_int(x.get("Points"))
                name = clean_text(f'{x.get("Firstname") or ""} {x.get("Surname") or ""}')
                if pos is None or pts is None or not name:
                    continue
                rows.append({"pos": pos, "name": name, "team": clean_text(x.get("Team") or ""), "pts": pts})
            if rows:
                return rows[:40]
    return None


# -------------------------------------------------------------------- teams
def parse_team_table(soup):
    out = []
    for tr in soup.select("table.results tr"):
        pos, name, pts = tr.select_one("td.pos"), tr.select_one("td.name"), tr.select_one("td.points")
        if not (pos and name and pts):
            continue
        p, n, t = to_int(re.sub(r"\D", "", pos.get_text())), clean_text(name.get_text(" ", strip=True)), \
            to_int(re.sub(r"[^\d.]", "", pts.get_text()))
        if p is not None and n and t is not None:
            out.append({"pos": p, "team": n, "pts": t})
    return out[:20]


def build_teams(now):
    soup = BeautifulSoup(fetch_html("/standings/team", "standings_team"), "html.parser")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    return parse_team_table(soup)


# ------------------------------------------------------------------ results
def build_results(now):
    for year in (now.year, now.year - 1):
        rounds = get_rounds(year)
        if not rounds:
            continue
        done = []
        for rnd in rounds:
            if rnd.get("IsTest"):
                continue
            for s in race_sessions(rnd):
                start = local_to_utc(dt.datetime.fromisoformat(s["DateTime"]), s.get("Timezone"))
                if start <= now:
                    done.append((start, rnd, s))
        done.sort(key=lambda t: t[0], reverse=True)
        for start, rnd, s in done[:3]:          # newest race that already has results
            try:
                data = fetch_json(f"/json/results/{year}/{s['Id']}.json")
            except Exception as e:
                print(f"(results {s['Id']}: {e})")
                continue
            rows = []
            for x in data[:30]:
                pos = str(x.get("Position") or "").strip()
                name = clean_text(f'{x.get("Firstname") or ""} {x.get("Surname") or ""}')
                if not pos or not name:
                    continue
                rows.append({"pos": pos, "name": name, "team": clean_text(x.get("Team") or ""),
                             "best": (x.get("FastestLap") or "").strip(),
                             "gap": (x.get("Gap") or "").strip(),
                             "time": (x.get("TotalTime") or "").strip()})
            if rows:
                rnum = to_int(re.sub(r"\D", "", str(rnd.get("Id") or ""))) or 0
                return {"title": {"venue": rnd.get("Venue") or "", "round": rnum,
                                  "race": (s.get("Name") or "").strip()},
                        "rows": rows}
    return None


# --------------------------------------------------------------------- news
def build_news(now):
    items = []
    for year in (now.year, now.year - 1):
        try:
            data = fetch_json(f"/json/news/{year}/_year.json")
        except Exception as e:
            print(f"(news {year}: {e})")
            continue
        for n in data:
            if n.get("NewsType") != 0 or not n.get("ExternalUrl") or not n.get("Teaser"):
                continue
            try:
                d = dt.datetime.fromisoformat(n["StoryDate"])
            except Exception:
                continue
            series = SERIES.get(n.get("Color"), "")
            url = n["ExternalUrl"]
            items.append({"d": d, "date": d.strftime("%d.%m.%y"), "title": clean_text(n["Teaser"]),
                          "series": series, "bsb": n.get("Color") == 1,
                          "url": url if url.startswith("http") else SITE + url})
        if items:
            break
    items.sort(key=lambda i: i["d"], reverse=True)
    bsb = [i for i in items if i["bsb"]][:8]
    other = [i for i in items if not i["bsb"]][:4]
    keep = sorted(bsb + other, key=lambda i: i["d"], reverse=True)
    for i in keep:
        del i["d"]
    return keep


# ----------------------------------------------------------------- calendar
def official_rounds(year, tag_year=True):
    """Rounds that already have a published session list (real race times)."""
    out = []
    for rnd in get_rounds(year) or []:
        if rnd.get("IsTest"):
            continue
        races = []
        for s in race_sessions(rnd):
            local = dt.datetime.fromisoformat(s["DateTime"])
            races.append({"race": (s.get("Name") or "").strip(), "date": local.date().isoformat(),
                          "utc": iso_z(local_to_utc(local, s.get("Timezone")))})
        # A BSB weekend has Race 1, 2 and 3. Before the timetable is published the site lists a
        # single placeholder "Race" per weekend: ignore that and use the dated fallback instead.
        if len(races) >= 3:
            lat, lon = venue_coords(rnd.get("Venue"))
            out.append({"venue": rnd.get("Venue"), "lat": lat, "lon": lon, "races": races})
    return out


def dated_rounds():
    """Next season's round dates, before BSB publishes session times.
    Race weekends span 3 days (tests span 2). Pattern: Race 1 on day 2, Races 2 and 3 on day 3."""
    out = []
    for rnd in fetch_json("/json/_rounds.json"):
        if rnd.get("IsTest") or rnd.get("HideFromCalendar"):
            continue
        first = dt.date.fromisoformat(rnd["FirstDate"][:10])
        last = dt.date.fromisoformat(rnd["LastDate"][:10])
        if (last - first).days < 2:
            continue
        lat, lon = venue_coords(rnd.get("Venue"))
        out.append({"venue": rnd["Venue"], "lat": lat, "lon": lon, "races": [
            {"race": "Race 1", "date": (first + dt.timedelta(days=1)).isoformat(), "utc": None},
            {"race": "Race 2", "date": last.isoformat(), "utc": None},
            {"race": "Race 3", "date": last.isoformat(), "utc": None}]})
    return out


def build_calendar(now):
    today = now.date().isoformat()
    rounds = official_rounds(now.year) + official_rounds(now.year + 1)
    try:
        for g in dated_rounds():          # add dated-only rounds that have no session list yet
            gd = dt.date.fromisoformat(g["races"][-1]["date"])
            if not any(r["venue"] == g["venue"] and
                       abs((dt.date.fromisoformat(r["races"][-1]["date"]) - gd).days) <= 3 for r in rounds):
                rounds.append(g)
    except Exception as e:
        warn(f"calendar (dated rounds): {e}")
    rounds.sort(key=lambda r: r["races"][0]["date"])
    upcoming = [r for r in rounds if r["races"][-1]["date"] >= today]
    if not upcoming:
        return None
    return {"next": upcoming[0], "rounds": upcoming[:14]}


# --------------------------------------------------------------------- main
def main():
    now = dt.datetime.now(dt.timezone.utc)
    old = {}
    if os.path.exists(OUT):
        try:
            old = json.load(open(OUT, encoding="utf-8"))
        except Exception:
            old = {}
    new = {"status": {}}
    ok_count = 0

    def section(name, fn):
        nonlocal ok_count
        try:
            val = fn(now)
            if not val:
                raise ValueError("parsed nothing")
            new[name] = val
            new["status"][name] = "ok"
            ok_count += 1
        except Exception as e:
            warn(f"{name}: {e}")
            if name in old:
                new[name] = old[name]
            new["status"][name] = "stale"

    section("riders", build_riders)
    section("teams", build_teams)
    section("results", build_results)
    section("news", build_news)
    section("calendar", build_calendar)

    if ok_count == 0:
        print("All sections failed")
        sys.exit(1)

    new["warnings"] = warnings[:10]
    cmp_new = {k: v for k, v in new.items() if k != "updated"}
    cmp_old = {k: v for k, v in old.items() if k != "updated"}
    new["updated"] = old.get("updated", "") if cmp_new == cmp_old else iso_z(now)
    if not new["updated"]:
        new["updated"] = iso_z(now)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(new, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Wrote {OUT} ({os.path.getsize(OUT)} bytes), status: {new['status']}")


if __name__ == "__main__":
    main()
