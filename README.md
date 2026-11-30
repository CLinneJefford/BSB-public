# BSB-public

Scheduled relay for the Halo-BSB desk display. A GitHub Action runs every 3 hours,
reads British Superbike data and commits one small file: `data/bsb.json`.
The ESP32 downloads only that file:

    https://raw.githubusercontent.com/CLinneJefford/BSB-public/main/data/bsb.json

## Sections in bsb.json
| key | source | content |
|---|---|---|
| riders | britishsuperbike.com/standings | pos, name, team, pts |
| teams | britishsuperbike.com/standings/team | pos, team, pts |
| results | latest "View Full Results" link | venue, round, race, rows (pos, name, team, time, gap) |
| news | britishsuperbike.com/news | date, title, series, bsb flag, url |
| calendar | TheSportsDB league 5264 | next round + upcoming rounds, Race 1/2/3 with date and UTC time (null if unknown) |
| status | | "ok" or "stale" per section (stale = kept previous data because parsing failed) |

## Setup
1. Upload these files to the repo root (keep the folder structure, including `.github/workflows`).
2. Settings > Actions > General > Workflow permissions > **Read and write permissions** > Save.
3. Actions tab > "Update BSB data" > **Run workflow**.
4. Check `data/bsb.json` appears and every status is "ok". If one says "stale", open the
   run, download the `debug-html` artifact and send me that page.

Note: GitHub pauses scheduled workflows after 60 days with no repo activity. In the
off-season, if the file stops updating, press Run workflow once to re-enable it.
