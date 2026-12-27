import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

URL = "https://autocj.co.jp/japan_shipping_search?hasSearch=1&leavePort=&arrivalPort=Hambantota&shipName=&voyage="
JSON_FILE = "Data/Shipping/shipping_schedule.json"

# Leave False to match your current live output exactly.
# Change to True only if you want to hide already-arrived vessels or replace "O" with "TBA".
FILTER_PAST_VESSELS = False
NORMALIZE_TBA_DATES = False

DATE_PORT_RE = re.compile(r"^(\d{4}/\d{2}/\d{2})\s+(.+)$")
SL_TZ = timezone(timedelta(hours=5, minutes=30))


def is_vessel_card(tag):
    return (
        tag.name == "div"
        and {"bg-white", "p-4"}.issubset(tag.get("class", []))
    )


def get_labeled_value(card, label_pattern):
    label = card.find("span", string=re.compile(label_pattern, re.IGNORECASE))
    if not label:
        return ""
    value_span = label.find_next_sibling("span")
    return value_span.get_text(strip=True) if value_span else ""


def parse_port_row(text):
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    match = DATE_PORT_RE.match(text)
    if match:
        return {"date": match.group(1), "port": match.group(2).strip()}
    parts = text.split(" ", 1)
    if len(parts) == 2:
        raw_date, port = parts[0].strip(), parts[1].strip()
        if NORMALIZE_TBA_DATES and not re.match(r"^\d{4}/\d{2}/\d{2}$", raw_date):
            raw_date = "TBA"
        return {"date": raw_date, "port": port}
    return None


def parse_date_safe(date_str):
    try:
        return datetime.strptime(date_str, "%Y/%m/%d").date()
    except (TypeError, ValueError):
        return None


def scrape_shipping_schedule():
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }

    response = requests.get(URL, headers=headers, timeout=30)
    print(f"HTTP {response.status_code} | HTML bytes: {len(response.text)}")
    response.raise_for_status()

    has_company_marker = "Company:" in response.text
    print(f"Contains 'Company:' marker in raw HTML: {has_company_marker}")

    soup = BeautifulSoup(response.text, "html.parser")
    company_labels = soup.find_all("span", string=re.compile(r"^\s*Company:\s*$", re.IGNORECASE))

    if not company_labels:
        raise RuntimeError(
            "0 vessels found in raw HTML. The page may be client-side rendered (Next.js), "
            "blocked by bot protection, or its markup changed."
        )

    schedule_data = []

    for label in company_labels:
        card = label.find_parent(is_vessel_card)
        if not card:
            continue

        company_span = label.find_next_sibling("span")
        shipping_line = company_span.get_text(strip=True) if company_span else "Unknown"

        ship_name = get_labeled_value(card, r"^\s*Ship Name:\s*$")
        voyage = get_labeled_value(card, r"^\s*Voyage:\s*$")
        vessel_voyage = f"{ship_name} V.{voyage}" if voyage else ship_name

        type_badge = card.find("span", attrs={"data-slot": "badge"})
        ship_type = type_badge.get_text(strip=True) if type_badge else "RO-RO"

        departures = []
        leave_header = card.find("div", string=re.compile(r"^\s*LEAVE\s*$", re.IGNORECASE))
        if leave_header:
            for row in leave_header.find_next_siblings("div"):
                parsed = parse_port_row(row.get_text(" ", strip=True))
                if parsed:
                    departures.append(parsed)

        arrival = {}
        arrival_header = card.find("div", string=re.compile(r"^\s*ARRIVALS?\s*$", re.IGNORECASE))
        if arrival_header:
            for row in arrival_header.find_next_siblings("div"):
                parsed = parse_port_row(row.get_text(" ", strip=True))
                if parsed:
                    arrival = parsed
                    break

        if arrival:
            schedule_data.append({
                "vessel_voyage": vessel_voyage,
                "type": ship_type,
                "shipping_line": shipping_line,
                "departures": departures,
                "arrival": arrival,
            })

    if not schedule_data:
        raise RuntimeError("Found 'Company:' labels, but extracted 0 complete vessel records.")

    print(f"Parsed {len(schedule_data)} total vessels from page.")

    if FILTER_PAST_VESSELS:
        today = datetime.now(SL_TZ).date()
        filtered = []
        for item in schedule_data:
            arr_date = parse_date_safe(item["arrival"].get("date"))
            if arr_date is not None:
                if arr_date >= today:
                    filtered.append(item)
            else:
                dep_dates = [d for dep in item["departures"] if (d := parse_date_safe(dep.get("date")))]
                if not dep_dates or max(dep_dates) >= today - timedelta(days=30):
                    filtered.append(item)
        schedule_data = filtered
        print(f"Kept {len(schedule_data)} upcoming/active vessels after date filter.")

    def sort_key(item):
        arr_date = parse_date_safe(item["arrival"].get("date"))
        if arr_date is not None:
            return (0, arr_date)
        dep_dates = [d for dep in item["departures"] if (d := parse_date_safe(dep.get("date")))]
        fallback = max(dep_dates) if dep_dates else datetime.max.date()
        return (1, fallback)

    schedule_data.sort(key=sort_key)
    return schedule_data


if __name__ == "__main__":
    try:
        vessels = scrape_shipping_schedule()
        os.makedirs(os.path.dirname(JSON_FILE), exist_ok=True)
        with open(JSON_FILE, "w", encoding="utf-8") as f:
            json.dump(vessels, f, indent=4, ensure_ascii=False)
        print(f"Successfully wrote {len(vessels)} vessels to {JSON_FILE}")
    except Exception as err:
        print(f"ERROR: {err}", file=sys.stderr)
        sys.exit(1)
