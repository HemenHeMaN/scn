from datetime import datetime, timedelta
import json
import os
import re
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
import cloudscraper

MAX_ITEMS = 5
DATA_FILE = "data.json"
SHOWS_FILE = "shows.txt"

BERLIN_TZ = ZoneInfo("Europe/Berlin")
SOURCE_TZ = ZoneInfo("UTC")  # Falls die Quelle doch schon Berliner Zeit liefert, hier auf BERLIN_TZ ändern

# Shows dynamisch aus der shows.txt einlesen
URLS = {}
if os.path.exists(SHOWS_FILE):
    try:
        with open(SHOWS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "|" in line:
                    parts = line.split("|", 1)
                    show_name = parts[0].strip()
                    show_url = parts[1].strip()
                    show_url = re.sub(
                        r"(%20|\+)?german", "", show_url, flags=re.IGNORECASE
                    )
                    URLS[show_name] = show_url
    except Exception as e:
        print(f"Fehler beim Lesen der {SHOWS_FILE}: {e}")

old_data = {}
if os.path.exists(DATA_FILE):
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            old_data = loaded.get("categories", loaded)
    except Exception:
        old_data = {}

scraper = cloudscraper.create_scraper()
all_data = {}

months_pattern = (
    r"(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+\d{1,2}(?:st|nd|rd|th)?,\s+\d{4}"
)
time_pattern = r"\b\d{1,2}:\d{2}\b"


def parse_scnlog_datetime(date_str, time_str):
    try:
        clean_date = re.sub(r"(\d+)(st|nd|rd|th)", r"\1", date_str)
        full_str = f"{clean_date} {time_str}"
        dt_naive = datetime.strptime(full_str.strip(), "%B %d, %Y %H:%M")
        dt_source = dt_naive.replace(tzinfo=SOURCE_TZ)
        return dt_source.astimezone(BERLIN_TZ)
    except Exception:
        return None


berlin_now = datetime.now(BERLIN_TZ)
cutoff_date = (berlin_now - timedelta(days=4)).replace(
    hour=0, minute=0, second=0, microsecond=0
)

for category, url in URLS.items():
    try:
        print(f"Scrape {category}: {url}")
        response = scraper.get(url, timeout=20)
        if response.status_code != 200:
            print(f"Fehler bei {category}: HTTP {response.status_code}")
            all_data[category] = old_data.get(category, [])
            continue

        soup = BeautifulSoup(response.text, "html.parser")
        items = []

        for a in soup.find_all("a", href=True):
            title = a.get_text(strip=True)
            detail_link = a["href"]

            if not title or len(title) < 8:
                continue
            if not detail_link or "scnlog.me" not in detail_link:
                continue

            upper_title = title.upper()
            is_german = "GERMAN" in upper_title
            has_marker = any(
                k in upper_title for k in ["S0", "S1", "S2", "STAFFEL", "VIP"]
            )

            if is_german and has_marker:
                if detail_link.startswith("/"):
                    detail_link = "https://scnlog.me" + detail_link

                row_container = a
                text_block = ""
                for _ in range(6):
                    if row_container.parent:
                        row_container = row_container.parent
                        text_block = row_container.get_text(separator=" ")
                        if re.search(months_pattern, text_block):
                            break

                date_match = re.search(months_pattern, text_block)
                time_match = re.search(time_pattern, text_block)

                date_str = date_match.group(0) if date_match else ""
                time_str = time_match.group(0) if time_match else "00:00"

                dt = parse_scnlog_datetime(date_str, time_str)
                if dt and dt < cutoff_date:
                    continue

                raw_dt = dt if dt else datetime.now(BERLIN_TZ)
                item_datetime_str = raw_dt.strftime("%d.%m.%Y %H:%M")

                download_links = []
                try:
                    detail_resp = scraper.get(detail_link, timeout=10)
                    if detail_resp.status_code == 200:
                        detail_soup = BeautifulSoup(detail_resp.text, "html.parser")
                        for tag in detail_soup.find_all(["a", "pre", "code", "div"]):
                            text_to_check = tag.get("href", "") + " " + tag.get_text()
                            found_urls = re.findall(r'https?://[^\s<>"]+', text_to_check)
                            for url_item in found_urls:
                                if any(
                                    h in url_item.lower()
                                    for h in ["multiup.io", "ddownload.com", "nitroflare.com"]
                                ):
                                    clean_url = url_item.rstrip(".,;:)'\"]")
                                    if clean_url not in download_links:
                                        download_links.append(clean_url)
                except Exception as e:
                    print(f"Fehler beim Laden der Detailseite {detail_link}: {e}")

                multiup_link = next(
                    (l for l in download_links if "multiup.io" in l), None
                )
                if not multiup_link and download_links:
                    multiup_link = download_links[0]
                if not multiup_link:
                    multiup_link = detail_link

                if not any(item["title"] == title for item in items):
                    items.append({
                        "title": title,
                        "link": detail_link,
                        "multiup": multiup_link,
                        "datetime": item_datetime_str,
                        "_raw_dt": raw_dt,
                    })

            if len(items) >= MAX_ITEMS:
                break

        # 1. Einträge innerhalb der Show nach Datum sortieren (neueste oben)
        items.sort(key=lambda x: x["_raw_dt"], reverse=True)

        for item in items:
            item.pop("_raw_dt", None)

        all_data[category] = items

    except Exception as e:
        print(f"Fehler bei {category}: {e}")
        all_data[category] = old_data.get(category, [])

# 2. KATEGORIEN-SORTIERUNG: Das Neueste (heute) ganz nach oben, ältere nach unten, leere ganz nach unten
sorted_categories = dict(
    sorted(
        all_data.items(),
        key=lambda item: (
            bool(item[1]),
            (
                datetime.strptime(item[1][0]["datetime"], "%d.%m.%Y %H:%M").replace(
                    tzinfo=BERLIN_TZ
                )
                if item[1]
                else datetime(1970, 1, 1, tzinfo=BERLIN_TZ)
            ),
        ),
        reverse=True,
    )
)

berlin_now = datetime.now(BERLIN_TZ)
output_structure = {
    "last_updated": berlin_now.strftime("%d.%m.%Y %H:%M"),
    "categories": sorted_categories,
}

with open(DATA_FILE, "w", encoding="utf-8") as f:
    json.dump(output_structure, f, ensure_ascii=False, indent=4)

print("Scraping beendet und data.json perfekt nach Aktualität sortiert.")
