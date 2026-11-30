#!/usr/bin/env python3
"""
Builds data/bsb.json for the Halo-BSB desk display.

Sources
  britishsuperbike.com : rider standings, team standings, latest race result, news
  TheSportsDB (free)   : race calendar (Race 1 / 2 / 3 per round)

Each section is updated independently. If one fails to parse, the previous
good data for that section is kept and its status is set to "stale".
"""
import datetime as dt
import json
import os
import re
import sys

import requests
from bs4 import BeautifulSoup

BASE = "https://www.britishsuperbike.com"
TSDB = "https://www.thesportsdb.com/api/v1/json/123/eventsseason.php?id=5264&s={}"
OUT = "data/bsb.json"
DEBUG = "debug"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; BSB-Halo-relay/1.0; personal desk display)"}

ORD = re.compile(r"^(\d+)(st|nd|rd|th)$", re.I)
TIMELIKE = re.compile(r"^(\d+:)?\d+[:.]\d+([:.]\d+)?$|^(DNF|DNS|DSQ|NC|NS|\+\d+ ?Lap.*)$", re.I)

# Approximate circuit coordinates, used only for the weather forecast.
CIRCUITS = {
    "oulton": (53.177, -2.613), "donington": (52.831, -1.375),
    "knockhill": (56.130, -3.508), "snetterton": (52.465, 0.946),
    "brands": (51.357, 0.262), "thruxton": (51.209, -1.579),
    "cadwell": (53.310, -0.059), "assen": (52.962, 6.523),
    "silverstone": (52.072, -1.017),
}

warnings = []


def warn(msg):
    print("WARNING:", msg)
    warnings.append(msg)


def fetch(url, debug_name):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    os.makedirs(DEBUG, exist_ok=True)
    with open(f"{DEBUG}/{debug_name}.html", "w", encoding="utf-8") as f:
        f.write(r.text)
    return r.text


def soup_of(html):
    s = BeautifulSoup(html, "html.parser")
    for t in s(["script", "style", "noscript"]):
        t.decompose()
    return s


def text_lines(soup):
    return list(soup.stripped_strings)


def split_name_team(pre):
    """['Kyle','Ryde','Nitrous ...'] or ['Kyle Ryde','Team'] -> (name, team)"""
    if len(pre) >= 3:
        return f"{pre[0]} {pre[1]}", " ".join(pre[2:])
    if len(pre) == 2:
        return pre[0], pre[1]
    return (pre[0] if pre else ""), ""


def to_int(s):
    s = re.sub(r"[^\d]", "", s)
    return int(s) if s else None


# ---------------------------------------------------------------- standings
def parse_standings(lines, teams=False):
    out, seen, i = [], set(), 0
    while i < len(lines):
        m = ORD.match(lines[i])
        if not m:
            i += 1
            continue
        pos = int(m.group(1))
        j, blk = i + 1, []
        while j < len(lines) and len(blk) < 8 and not ORD.match(lines[j]):
            blk.append(lines[j])
            j += 1
            if blk[-1].upper().endswith("PTS"):
                break
        if blk and blk[-1].upper().endswith("PTS") and pos not in seen:
            last = blk[-1]
            if last.upper() == "PTS" and len(blk) >= 2:
                pts, pre = to_int(blk[-2]), blk[:-2]
            else:
                pts, pre = to_int(last), blk[:-1]
            if pts is not None and pre:
                if teams:
                    out.append({"pos": pos, "team": pre[0], "pts": pts})
                else:
                    name, team = split_name_team(pre)
                    out.append({"pos": pos, "name": name, "team": team, "pts": pts})
                seen.add(pos)
        i = j if j > i else i + 1
    return out


def parse_team_table(soup):
    out = []
    for tr in soup.select("table.results tr"):
        pos, name, pts = tr.select_one("td.pos"), tr.select_one("td.name"), tr.select_one("td.points")
        if not (pos and name and pts):
            continue
        p, n, t = to_int(pos.get_text()), name.get_text(" ", strip=True), to_int(pts.get_text())
        if p is not None and n and t is not None:
            out.append({"pos": p, "team": n, "pts": t})
    return out[:20]


# ------------------------------------------------------------------ results
def parse_results(lines):
    title = None
    for ln in lines:
        m = re.match(r"^(.+?)\s+-\s+Round\s+(\d+)\s+-\s+(Race\s*\d)$", ln, re.I)
        if m:
            title = {"venue": m.group(1), "round": int(m.group(2)), "race": m.group(3)}
            lines = lines[lines.index(ln) + 1:]
            break
    rows, seen, i = [], set(), 0
    while i < len(lines):
        m = ORD.match(lines[i])
        if not m:
            i += 1
            continue
        pos = int(m.group(1))
        j, blk = i + 1, []
        while j < len(lines) and len(blk) < 9 and not ORD.match(lines[j]):
            blk.append(lines[j])
            j += 1
        k = next((n for n, x in enumerate(blk) if TIMELIKE.match(x)), None)
        if k is not None and k >= 2 and pos not in seen:
            name, team = split_name_team(blk[:k])
            rest = blk[k:]
            rows.append({"pos": pos, "name": name, "team": team,
                         "best": rest[0], "gap": rest[1] if len(rest) > 1 else ""})
            seen.add(pos)
        i = j if j > i else i + 1
    rows.sort(key=lambda r: r["pos"])
    return {"title": title, "rows": rows[:30]}


def find_results_url(home_soup):
    a = home_soup.find("a", string=re.compile(r"View Full Results", re.I))
    if a and a.get("href"):
        href = a["href"]
        return href if href.startswith("http") else BASE + href
    return None


# --------------------------------------------------------------------- news
def clean_text(t):
    """Swap typographic characters the display fonts may not have."""
    for a, b in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"'),
                 ("\u2013", "-"), ("\u2014", "-"), ("\u00a0", " ")):
        t = t.replace(a, b)
    return t


def parse_news(soup, limit=12):
    """Home page news links read: date, series, headline."""
    items, seen = [], set()
    for a in soup.find_all("a", href=re.compile(r"/news/\d{4}/")):
        href = a["href"]
        url = href if href.startswith("http") else BASE + href
        strings = list(a.stripped_strings)
        if url in seen or not strings or not re.match(r"^\d\d\.\d\d\.\d\d$", strings[0]):
            continue
        rest = strings[1:]
        if len(rest) < 2:
            continue
        series, title = rest[0], rest[-1]
        support = re.search(r"Supersport|Sportbike|Superstock|Moto4|Junior|Cup", series, re.I)
        items.append({"date": strings[0], "title": clean_text(title), "series": series,
                      "bsb": bool(re.search(r"Superbike|BSB", series, re.I)) and not support,
                      "url": url})
        seen.add(url)
        if len(items) >= limit:
            break
    return items


# ----------------------------------------------------------------- calendar
def venue_coords(venue):
    v = venue.lower()
    for key, (lat, lon) in CIRCUITS.items():
        if key in v:
            return lat, lon
    return None, None


def parse_event_time(ev):
    ts = ev.get("strTimestamp")
    if ts and not ts.endswith("00:00:00"):
        return ts.replace(" ", "T")[:19] + "Z"
    t = ev.get("strTime")
    d = ev.get("dateEvent")
    if d and t and t not in ("00:00:00", ""):
        return f"{d}T{t[:8]}Z"
    return None


def build_calendar(today):
    events = []
    for year in (today.year, today.year + 1):
        try:
            r = requests.get(TSDB.format(year), headers=HEADERS, timeout=30)
            r.raise_for_status()
            events += (r.json() or {}).get("events") or []
        except Exception as e:
            warn(f"TheSportsDB {year}: {e}")
    parsed = []
    for ev in events:
        m = re.match(r"^(.*?)\s+(Race\s*\d)$", ev.get("strEvent", ""), re.I)
        if not m or not ev.get("dateEvent"):
            continue
        parsed.append({"venue": m.group(1), "race": re.sub(r"\s+", " ", m.group(2).title()),
                       "date": ev["dateEvent"], "utc": parse_event_time(ev)})
    parsed = list({(e["venue"], e["race"], e["date"]): e for e in parsed}.values())
    parsed.sort(key=lambda e: (e["date"], e["race"]))
    rounds = []
    for e in parsed:
        d = dt.date.fromisoformat(e["date"])
        if rounds and rounds[-1]["venue"] == e["venue"] and \
                (d - dt.date.fromisoformat(rounds[-1]["races"][-1]["date"])).days <= 4:
            rounds[-1]["races"].append(e)
        else:
            lat, lon = venue_coords(e["venue"])
            rounds.append({"venue": e["venue"], "lat": lat, "lon": lon, "races": [e]})
    for r in rounds:
        for race in r["races"]:
            race.pop("venue", None)
    upcoming = [r for r in rounds if r["races"][-1]["date"] >= today.isoformat()]
    return {"next": upcoming[0] if upcoming else None, "rounds": upcoming[:14]}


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
            val = fn()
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

    home = {}

    def get_home():
        if "s" not in home:
            home["s"] = soup_of(fetch(BASE + "/", "home"))
        return home["s"]

    # /standings and /results are empty shells filled in by JavaScript, so the
    # rider standings (top 12) and last race result (top 10) come from the home page.
    section("riders", lambda: parse_standings(text_lines(get_home())))
    section("teams", lambda: parse_team_table(soup_of(fetch(BASE + "/standings/team", "standings_team"))))

    def results():
        res = parse_results(text_lines(get_home()))
        link = find_results_url(get_home())
        if link:
            res["source"] = link
        return res if res["rows"] else None

    section("results", results)

    def news():
        return parse_news(get_home())

    section("news", news)
    section("calendar", lambda: build_calendar(now.date()))

    if ok_count == 0:
        print("All sections failed")
        sys.exit(1)

    new["warnings"] = warnings[:10]
    cmp_new = {k: v for k, v in new.items() if k != "updated"}
    cmp_old = {k: v for k, v in old.items() if k != "updated"}
    new["updated"] = old.get("updated", "") if cmp_new == cmp_old else now.strftime("%Y-%m-%dT%H:%M:%SZ")
    if not new["updated"]:
        new["updated"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(new, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Wrote {OUT} ({os.path.getsize(OUT)} bytes), status: {new['status']}")


if __name__ == "__main__":
    main()
