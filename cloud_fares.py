
#!/usr/bin/env python3

# MICRO FARE RADAR CLOUD V2.5
# Vendor & Seller Electronics 2026
#
# AUS / DFW -> Paris CDG
# One-way economy, maximum one stop.
#
# Improvements:
# - 60-day searches for both origins
# - Shorter fallback search if DFW fails
# - Maximum one fallback request per run
# - Preserve previously collected fares
# - Hard 200-attempt monthly safety limit
# - Keep the existing CYD JSON format
#
# Python 3.9+; standard library only.

import json
import os

from datetime import (
    datetime,
    timedelta,
    timezone
)

from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent

STATE_PATH = ROOT / "state.json"
OUTPUT_PATH = ROOT / "public" / "fare_prices.json"

MONTHLY_LIMIT = 200

ORIGINS = ("AUS", "DFW")
DESTINATION = "CDG"

WINDOW_DAYS = 60
WINDOW_COUNT = 6
FALLBACK_DAYS = 30


def read_json(path, default):
    if not path.exists():
        return default

    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    path.parent.mkdir(
        parents=True, exist_ok=True
    )

    temp = path.with_suffix(
        path.suffix + ".tmp"
    )

    with temp.open(
        "w", encoding="utf-8"
    ) as f:
        json.dump(
            data,
            f,
            indent=2,
            sort_keys=True
        )
        f.write("\n")

    os.replace(temp, path)


def reserve_request(state):
    if state["attempts"] >= MONTHLY_LIMIT:
        print(
            "API safety limit reached. "
            "Search skipped."
        )
        return False

    # Count the attempt BEFORE the request.
    state["attempts"] += 1
    save_json(STATE_PATH, state)

    print(
        "API budget:",
        state["attempts"],
        "/",
        MONTHLY_LIMIT
    )

    return True


def fetch_calendar(
    key,
    origin,
    start,
    end
):
    parameters = {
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
        "api_key": key
    }

    url = (
        "https://serpapi.com/search.json?"
        + urlencode(parameters)
    )

    request = Request(
        url,
        headers={
            "User-Agent": "MicroFareRadar/2.5"
        }
    )

    with urlopen(
        request, timeout=55
    ) as response:
        data = json.load(response)

    if data.get("error"):
        raise RuntimeError(
            str(data["error"])
        )

    raw_prices = data.get("prices")

    if not isinstance(raw_prices, list):
        raise RuntimeError(
            "No calendar prices array returned"
        )

    results = []

    for item in raw_prices:
        try:
            day = datetime.strptime(
                item["outbound_date"],
                "%Y-%m-%d"
            ).date()

            price = item["price"]

        except (
            KeyError,
            ValueError,
            TypeError
        ):
            continue

        if (
            isinstance(price, bool)
            or not isinstance(
                price, (int, float)
            )
        ):
            continue

        if (
            start <= day <= end
            and 0 < price < 65000
        ):
            results.append({
                "date": day.isoformat(),
                "price_usd": round(price),
                "provider_low_price": bool(
                    item.get("low_price", False)
                ),
                "verified_itinerary": False
            })

    if not results:
        raise RuntimeError(
            "No usable calendar fares returned"
        )

    return results


def search(
    key,
    state,
    origin,
    start,
    end
):
    if not reserve_request(state):
        return None

    try:
        results = fetch_calendar(
            key, origin, start, end
        )

        print(
            f"{origin}: "
            f"{len(results)} fares returned"
        )

        return results

    except (
        RuntimeError,
        HTTPError,
        URLError,
        TimeoutError,
        ValueError
    ) as error:
        print(
            f"{origin}: search failed "
            f"({type(error).__name__}: {error})"
        )

        return None


def merge_results(
    routes,
    origin,
    results,
    start,
    end,
    today
):
    previous = routes.get(
        origin, {}
    ).get("fares", [])

    by_date = {
        record["date"]: record
        for record in previous
        if (
            isinstance(record, dict)
            and "date" in record
        )
    }

    # Clear ONLY the successfully
    # searched date range.
    for day in list(by_date):
        if (
            start.isoformat()
            <= day
            <= end.isoformat()
        ):
            del by_date[day]

    for record in results:
        by_date[record["date"]] = record

    cutoff = today.isoformat()
    ceiling = (
        today + timedelta(days=365)
    ).isoformat()

    cleaned = [
        record
        for day, record
        in sorted(by_date.items())
        if cutoff <= day <= ceiling
    ]

    routes[origin] = {
        "destination": DESTINATION,
        "checked_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "fares": cleaned
    }

    print(
        f"{origin}: "
        f"{len(cleaned)} dates cached"
    )


def main():
    key = os.environ.get(
        "SERPAPI_API_KEY", ""
    ).strip()

    if not key:
        raise SystemExit(
            "Missing SERPAPI_API_KEY secret"
        )

    today = datetime.now(
        timezone.utc
    ).date()

    month = today.strftime("%Y-%m")

    state = read_json(
        STATE_PATH, {}
    )

    if state.get("month") != month:
        state["month"] = month
        state["attempts"] = 0

    state.setdefault("next_window", 0)
    state.setdefault("dfw_fallback_half", 0)

    published = read_json(
        OUTPUT_PATH,
        {"routes": {}}
    )

    routes = published.setdefault(
        "routes", {}
    )

    index = (
        int(state["next_window"])
        % WINDOW_COUNT
    )

    start = today + timedelta(
        days=1 + index * WINDOW_DAYS
    )

    end = min(
        start + timedelta(
            days=WINDOW_DAYS - 1
        ),
        today + timedelta(days=365)
    )

    print(
        f"Scanning {start} to {end}; "
        f"window {index+1}/{WINDOW_COUNT}"
    )

    for origin in ORIGINS:
        results = search(
            key, state,
            origin, start, end
        )

        if results is not None:
            merge_results(
                routes,
                origin,
                results,
                start,
                end,
                today
            )
            continue

        # Only DFW gets one shorter
        # diagnostic fallback search.
        if origin != "DFW":
            continue

        half = int(
            state["dfw_fallback_half"]
        ) % 2

        # Alternate which half to test
        # across failed runs.
        state["dfw_fallback_half"] = (
            half + 1
        ) % 2

        fallback_start = (
            start + timedelta(
                days=half * FALLBACK_DAYS
            )
        )

        fallback_end = min(
            fallback_start + timedelta(
                days=FALLBACK_DAYS - 1
            ),
            end
        )

        if fallback_start > fallback_end:
            continue

        print(
            "DFW fallback:",
            fallback_start,
            "to",
            fallback_end
        )

        fallback = search(
            key,
            state,
            "DFW",
            fallback_start,
            fallback_end
        )

        if fallback is not None:
            merge_results(
                routes,
                "DFW",
                fallback,
                fallback_start,
                fallback_end,
                today
            )

    state["next_window"] = (
        index + 1
    ) % WINDOW_COUNT

    save_json(STATE_PATH, state)

    published.update({
        "schema_version": 1,
        "generated_at_utc": datetime.now(
            timezone.utc
        ).isoformat(),
        "currency": "USD",
        "one_way": True,
        "max_stops": 1,
        "airline_details_available": False,
        "routes": routes
    })

    save_json(OUTPUT_PATH, published)

    print(
        "Monthly API attempts:",
        state["attempts"],
        "/",
        MONTHLY_LIMIT
    )

    print(
        "Cloud calendar update complete."
    )


if __name__ == "__main__":
    main()
