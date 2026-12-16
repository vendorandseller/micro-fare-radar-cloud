#!/usr/bin/env python3
"""Micro Fare Radar: serverless fare collection; Python 3.9+ standard library."""
import json
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "state.json"
OUTPUT_PATH = ROOT / "public" / "fare_prices.json"
LIMIT = 200
ORIGINS = ("AUS", "DFW")
DESTINATION = "CDG"
WINDOW_DAYS = 60
WINDOW_COUNT = 6


def read_json(path, default):
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
    temporary.replace(path)


def fetch(key, origin, start, end):
    params = {
        "engine": "google_flights_calendar",
        "departure_id": origin,
        "arrival_id": DESTINATION,
        "type": "2",
        "travel_class": "1",
        "adults": "1",
        "stops": "2",
        "date_range_start": start.isoformat(),
        "date_range_end": end.isoformat(),
        "currency": "USD",
        "gl": "us",
        "hl": "en",
        "api_key": key,
    }
    request = Request("https://serpapi.com/search.json?" + urlencode(params))
    with urlopen(request, timeout=55) as response:
        data = json.load(response)
    if data.get("error"):
        raise RuntimeError(str(data["error"]))
    if not isinstance(data.get("prices"), list):
        raise RuntimeError("API returned no prices array")
    results = []
    for item in data["prices"]:
        try:
            when = date.fromisoformat(item["outbound_date"])
            price = item["price"]
        except (KeyError, ValueError, TypeError):
            continue
        if not isinstance(price, (int, float)) or isinstance(price, bool):
            continue
        if start <= when <= end and 0 < price < 65000:
            results.append({
                "date": when.isoformat(),
                "price_usd": round(price),
                "provider_low_price": bool(item.get("low_price", False)),
                "verified_itinerary": False,
            })
    return results


def main():
    key = os.environ.get("SERPAPI_API_KEY", "").strip()
    if not key:
        raise SystemExit("Missing SERPAPI_API_KEY secret; no searches sent")

    today = datetime.now(timezone.utc).date()
    month_key = today.strftime("%Y-%m")
    state = read_json(STATE_PATH, {})
    if state.get("month") != month_key:
        state["month"] = month_key
        state["attempts"] = 0
    state.setdefault("next_window", 0)

    published = read_json(OUTPUT_PATH, {"routes": {}})
    routes = published.setdefault("routes", {})
    window_idx = int(state["next_window"]) % WINDOW_COUNT
    start = today + timedelta(days=1 + window_idx * WINDOW_DAYS)
    end = min(start + timedelta(days=WINDOW_DAYS - 1), today + timedelta(days=365))
    print(f"Scanning {start} through {end}; window {window_idx+1}/{WINDOW_COUNT}")

    for origin in ORIGINS:
        if state["attempts"] >= LIMIT:
            print("Local monthly limit reached. No more API requests.")
            break
        # Reserve BEFORE each request. Every attempt counts, including failures.
        state["attempts"] += 1
        save_json(STATE_PATH, state)
        try:
            updates = fetch(key, origin, start, end)
        except Exception as exc:
            print(f"{origin}: search failed ({type(exc).__name__}: {exc})")
            continue
        old = routes.get(origin, {}).get("fares", [])
        by_date = {r["date"]: r for r in old if isinstance(r, dict) and "date" in r}
        # Replace queried window, including dates for which no fare was returned.
        for iso in list(by_date):
            if start.isoformat() <= iso <= end.isoformat():
                del by_date[iso]
        for record in updates:
            by_date[record["date"]] = record
        cutoff = today.isoformat()
        ceiling = (today + timedelta(days=365)).isoformat()
        cleaned = [r for iso, r in sorted(by_date.items()) if cutoff <= iso <= ceiling]
        routes[origin] = {
            "destination": DESTINATION,
            "checked_at_utc": datetime.now(timezone.utc).isoformat(),
            "fares": cleaned,
        }
        print(f"{origin}: {len(updates)} returned, {len(cleaned)} dates cached")

    state["next_window"] = (window_idx + 1) % WINDOW_COUNT
    save_json(STATE_PATH, state)
    published.update({
        "schema_version": 1,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "currency": "USD",
        "one_way": True,
        "max_stops": 1,
        "airline_details_available": False,
        "routes": routes,
    })
    save_json(OUTPUT_PATH, published)
    print(f"Month API attempts: {state['attempts']}/{LIMIT}")


if __name__ == "__main__":
    main()
