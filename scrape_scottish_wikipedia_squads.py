"""
Pull current Scottish Premiership squads from Wikipedia.

This version is rate-limit-safe and resumable:
  * Sleeps 1.5s between requests (well under Wikipedia's anonymous quota)
  * On 429 / 503, sleeps for Retry-After (or 30s) and retries up to 3 times
  * Writes the JSON file AFTER EACH CLUB so a crash never loses progress
  * On re-run, automatically skips clubs already scraped

Run:
    pip install requests beautifulsoup4
    python scrape_wikipedia_squads.py

  If interrupted, just run it again — it'll pick up where it stopped.
  Force a full re-scrape with --fresh.
"""
from __future__ import annotations
import json, time, re, argparse
from pathlib import Path

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    print("Missing dependencies. Install with:")
    print("  pip install requests beautifulsoup4")
    raise SystemExit(1)


PREMIERSHIP_CLUBS = [
    ("Celtic",        "Celtic F.C."),
    ("Rangers",       "Rangers F.C."),
    ("Hearts",        "Heart of Midlothian F.C."),
    ("Hibernian",     "Hibernian F.C."),
    ("Aberdeen",      "Aberdeen F.C."),
    ("Dundee United", "Dundee United F.C."),
    ("Dundee",        "Dundee F.C."),
    ("Motherwell",    "Motherwell F.C."),
    ("Kilmarnock",    "Kilmarnock F.C."),
    ("St Mirren",     "St Mirren F.C."),
    ("Ross County",   "Ross County F.C."),
    ("Falkirk",       "Falkirk F.C."),
]
CHAMPIONSHIP_CLUBS = [
    ("St Johnstone",    "St Johnstone F.C."),
    ("Partick Thistle", "Partick Thistle F.C."),
    ("Ayr United",      "Ayr United F.C."),
    ("Dunfermline",     "Dunfermline Athletic F.C."),
    ("Greenock Morton", "Greenock Morton F.C."),
    ("Raith Rovers",    "Raith Rovers F.C."),
    ("Queen's Park",    "Queen's Park F.C."),
    ("Airdrieonians",   "Airdrieonians F.C."),
    ("Livingston",      "Livingston F.C."),
    ("Hamilton",        "Hamilton Academical F.C."),
]
LEAGUE_ONE_CLUBS = [
    ("Inverness CT",        "Inverness Caledonian Thistle F.C."),
    ("Cove Rangers",        "Cove Rangers F.C."),
    ("Alloa Athletic",      "Alloa Athletic F.C."),
    ("Montrose",            "Montrose F.C."),
    ("Kelty Hearts",        "Kelty Hearts F.C."),
    ("Annan Athletic",      "Annan Athletic F.C."),
    ("Stenhousemuir",       "Stenhousemuir F.C."),
    ("Queen of the South",  "Queen of the South F.C."),
    ("East Fife",           "East Fife F.C."),
    ("Stirling Albion",     "Stirling Albion F.C."),
]
LEAGUE_TWO_CLUBS = [
    ("Peterhead",       "Peterhead F.C."),
    ("Elgin City",      "Elgin City F.C."),
    ("Stranraer",       "Stranraer F.C."),
    ("East Kilbride",   "East Kilbride F.C."),
    ("Spartans",        "The Spartans F.C."),
    ("Forfar Athletic", "Forfar Athletic F.C."),
    ("Bonnyrigg Rose",  "Bonnyrigg Rose Athletic F.C."),
    ("Clyde",           "Clyde F.C."),
    ("Dumbarton",       "Dumbarton F.C."),
    ("Edinburgh City",  "FC Edinburgh"),
]

DIVISIONS = [
    ("Scottish Premiership",  PREMIERSHIP_CLUBS),
    ("Scottish Championship", CHAMPIONSHIP_CLUBS),
    ("Scottish League One",   LEAGUE_ONE_CLUBS),
    ("Scottish League Two",   LEAGUE_TWO_CLUBS),
]


WIKI_API = "https://en.wikipedia.org/w/api.php"
HEADERS = {
    # Wikipedia asks for a descriptive UA with contact info — they're more
    # tolerant of anonymous requests when you identify yourself politely.
    "User-Agent": "FootballSim-Scraper/1.0 "
                  "(personal hobby project; https://github.com/; "
                   "contact: dev@example.com)",
    "Accept": "application/json",
    "Accept-Encoding": "gzip, deflate",
}

REQUEST_SLEEP = 1.5     # seconds between successful requests
RETRY_LIMIT   = 3
BACKOFF_BASE  = 8.0     # seconds — multiplied per retry


POSITION_MAP = {
    "GK": "GK",
    "DF": "DEF", "CB": "DEF", "LB": "DEF", "RB": "DEF",
    "LWB": "DEF", "RWB": "DEF", "SW": "DEF",
    "MF": "MID", "CM": "MID", "DM": "MID", "AM": "MID",
    "LM": "MID", "RM": "MID", "CDM": "MID", "CAM": "MID",
    "FW": "FWD", "CF": "FWD", "ST": "FWD", "LW": "FWD",
    "RW": "FWD", "SS": "FWD",
}


def fetch_page_html(article_title: str) -> str:
    """Fetch wiki HTML with retry+backoff on 429/503."""
    params = {
        "action":   "parse",
        "page":     article_title,
        "prop":     "text",
        "format":   "json",
        "redirects": 1,
    }
    for attempt in range(RETRY_LIMIT):
        r = requests.get(WIKI_API, params=params, headers=HEADERS, timeout=30)
        if r.status_code in (429, 503):
            # Honour Retry-After if present, else exponential backoff
            retry_after = r.headers.get("Retry-After")
            wait = int(retry_after) if retry_after and retry_after.isdigit() else \
                   int(BACKOFF_BASE * (2 ** attempt))
            print(f"\n  ⏳  Rate-limited ({r.status_code}). "
                  f"Waiting {wait}s before retry {attempt+1}/{RETRY_LIMIT}…",
                  flush=True)
            time.sleep(wait)
            continue
        r.raise_for_status()
        data = r.json()
        return data.get("parse", {}).get("text", {}).get("*", "")
    raise RuntimeError(f"Wikipedia kept rate-limiting after {RETRY_LIMIT} retries")


def normalise_position(raw: str) -> str:
    if not raw:
        return "MID"
    raw = raw.strip().upper().replace(",", "").replace(" ", "")
    for token in re.split(r"[/&]", raw):
        token = token.strip()
        if token in POSITION_MAP:
            return POSITION_MAP[token]
    if raw.startswith("G"): return "GK"
    if raw.startswith("D"): return "DEF"
    if raw.startswith("F") or raw.startswith("S"): return "FWD"
    return "MID"


def _is_country_code_anchor(a) -> bool:
    """Anchor that's just a 2-3 letter country code (e.g. 'UGA', 'SCO').
    These are the flag-icon links Wikipedia includes alongside player names."""
    text = a.get_text(strip=True)
    if a.find("img"):
        return True
    if len(text) <= 3 and text.isupper() and text.isalpha():
        return True
    return False


def parse_squad_from_html(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    players: list[dict] = []
    tables = soup.find_all("table",
                            class_=lambda c: c and "football-squad" in c)
    for t in tables:
        for row in t.find_all("tr"):
            cells = row.find_all("td")
            if len(cells) < 3:
                continue
            try:
                pos_cell = cells[1].get_text(" ", strip=True)

                # Find the player name by skipping flag/country-code links
                name = None
                for c in cells[2:]:
                    for a in c.find_all("a"):
                        if _is_country_code_anchor(a):
                            continue
                        text = a.get_text(strip=True)
                        if not text:
                            continue
                        # The first real-name anchor wins
                        name = text
                        break
                    if name:
                        break
                if not name:
                    continue

                # Nationality — prefer the flag's <img alt="..."> in cell 2/3
                nationality = "Unknown"
                for c in cells[2:]:
                    img = c.find("img")
                    if img and img.get("alt"):
                        candidate = img["alt"].strip()
                        # Wikipedia flag alts are e.g. "Scotland", "Uganda"
                        if candidate and len(candidate) > 2:
                            nationality = candidate
                            break

                players.append({
                    "name":         name,
                    "position":     normalise_position(pos_cell),
                    "raw_position": pos_cell,
                    "nationality":  nationality,
                })
            except Exception:
                continue

    seen, unique = set(), []
    for p in players:
        if p["name"] in seen:
            continue
        seen.add(p["name"])
        unique.append(p)
    return unique


# ---------- Incremental write & resume ----------

def _ensure_data_skeleton(out_path: Path) -> dict:
    """Create / load the JSON with all divisions pre-populated as empty.
    Any club without a non-empty squad will be re-scraped on subsequent runs.
    """
    if out_path.exists():
        try:
            data = json.loads(out_path.read_text(encoding="utf-8"))
            if "divisions" in data:
                return data
        except Exception:
            pass
    # Build empty structure
    data = {"divisions": []}
    for division_name, clubs in DIVISIONS:
        data["divisions"].append({
            "name":  division_name,
            "clubs": [{"name": s, "wiki": w, "squad": []}
                       for s, w in clubs],
        })
    return data


def _save(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(path)


def _is_already_done(club_entry: dict) -> bool:
    return bool(club_entry.get("squad"))


def scrape_all(fresh: bool = False) -> None:
    out_path = Path(__file__).parent / "data" / "real-squads-spfl.json"

    if fresh and out_path.exists():
        out_path.unlink()

    data = _ensure_data_skeleton(out_path)
    _save(data, out_path)   # write skeleton immediately

    total_clubs = sum(len(div["clubs"]) for div in data["divisions"])
    done_clubs = sum(1 for div in data["divisions"]
                       for c in div["clubs"] if _is_already_done(c))
    print(f"Scrape state: {done_clubs}/{total_clubs} clubs already have data.")
    if done_clubs == total_clubs:
        print("Everything already scraped. Use --fresh to redo.")
        return

    for division in data["divisions"]:
        for club in division["clubs"]:
            if _is_already_done(club):
                print(f"  ✓ {club['wiki']:38s} (already saved — skipped)")
                continue
            print(f"  {club['wiki']:38s} ... ", end="", flush=True)
            try:
                html = fetch_page_html(club["wiki"])
                squad = parse_squad_from_html(html)
                club["squad"] = squad
                _save(data, out_path)   # WRITE AFTER EVERY CLUB
                print(f"{len(squad)} players  ✓ saved")
            except KeyboardInterrupt:
                print("\nInterrupted. Progress is saved — re-run to resume.")
                return
            except Exception as e:
                print(f"FAILED ({e})")
                # Don't write a failed scrape; club stays empty for next attempt
            time.sleep(REQUEST_SLEEP)

    print()
    total_players = sum(len(c["squad"])
                        for div in data["divisions"] for c in div["clubs"])
    print(f"Done. {total_players} players across "
          f"{sum(len(div['clubs']) for div in data['divisions'])} clubs.")
    print(f"Output: {out_path}")
    print("\nNext: python generate_database.py --use-real-names")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--fresh", action="store_true",
                   help="Delete existing data file and re-scrape everything.")
    args = p.parse_args()
    print("Scraping current SPFL squads from Wikipedia...")
    scrape_all(fresh=args.fresh)
