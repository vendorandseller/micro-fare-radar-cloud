
#!/usr/bin/env python3
"""
MICRO FARE RADAR CLOUD V2.6
Vendor & Seller Electronics 2026

Rolling calendar searches and detailed fare verification.

- AUS / DFW -> Paris CDG
- One-way economy
- Maximum one connection
- Calendar threshold: under $400
- One detail search every second scheduled run
- 200 API attempts/month hard local ceiling
- Preserves compatible V2.4 CYD JSON structure

Python 3.9+, standard library only.
"""

import json
import math
import os

from datetime import (
    date,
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

ORIGINS = ("AUS", "DFW")
DESTINATION = "CDG"

MONTHLY_LIMIT = 200
TARGET_PRICE = 400

WINDOW_DAYS = 60
WINDOW_COUNT = 6
FALLBACK_DAYS = 30

# One detailed request every second run.
VERIFY_EVERY_N_RUNS = 2

# Avoid repeatedly searching the same date.
VERIFY_COOLDOWN_HOURS = 48

# Detailed results become stale after 48 hours.
VERIFICATION_TTL_HOURS = 48


def now_utc():
    return datetime.now(timezone.utc)


def iso_now():
    return now_utc().isoformat()


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=timezone.utc
            )

        return parsed
    except (TypeError, ValueError, AttributeError):
        return None


def read_json(path, default):
    if not path.exists():
        return default

    with path.open(
        "r", encoding="utf-8"
    ) as file:
        return json.load(file)


def save_json(path, value):
    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    temporary = path.with_suffix(
        path.suffix + ".tmp"
    )

    with temporary.open(
        "w", encoding="utf-8"
    ) as file:
        json.dump(
            value,
            file,
            indent=2,
            sort_keys=True
        )
        file.write("\n")

    os.replace(temporary, path)


def reserve_request(state):
    if state["attempts"] >= MONTHLY_LIMIT:
        print(
            "Monthly API safety limit reached. "
            "No request sent."
        )
        return False

    # Count before contacting the provider.
    state["attempts"] += 1
    save_json(STATE_PATH, state)

    return True


def provider_request(key, state, parameters):
    if not reserve_request(state):
        return None

    parameters = dict(parameters)
    parameters.update({
        "api_key": key,
        "currency": "USD",
        "gl": "us",
        "hl": "en"
    })

    request = Request(
        "https://serpapi.com/search.json?"
        + urlencode(parameters),
        headers={
            "User-Agent": "MicroFareRadar/2.6"
        }
    )

    try:
        with urlopen(
            request, timeout=55
        ) as response:
            data = json.load(response)

    except (
        HTTPError,
        URLError,
        TimeoutError,
        ValueError
    ) as error:
        print(
            "Provider request failed:",
            type(error).__name__,
            str(error)
        )
        return None

    if not isinstance(data, dict):
        print("Unexpected provider response.")
        return None

    if data.get("error"):
        print(
            "Provider error:",
            data["error"]
        )
        return None

    return data


def calendar_search(
    key, state, origin, start, end
):
    data = provider_request(
        key,
        state,
        {
            "engine": "google_flights_calendar",
            "departure_id": origin,
            "arrival_id": DESTINATION,
            "type": "2",
            "travel_class": "1",
            "adults": "1",
            "stops": "2",
            "date_range_start": start.isoformat(),
            "date_range_end": end.isoformat()
        }
    )

    if data is None:
        return None

    raw = data.get("prices")

    if not isinstance(raw, list):
        print(
            origin,
            "calendar returned no prices array"
        )
        return None

    result = []

    for item in raw:
        if not isinstance(item, dict):
            continue

        try:
            day = date.fromisoformat(
                item["outbound_date"]
            )
            price = item["price"]
        except (KeyError, TypeError, ValueError):
            continue

        if (
            isinstance(price, bool)
            or not isinstance(price, (int, float))
            or not math.isfinite(price)
        ):
            continue

        if start <= day <= end and 0 < price < 65000:
            result.append({
                "date": day.isoformat(),
                "price_usd": round(price),
                "provider_low_price": bool(
                    item.get("low_price", False)
                ),
                "verified_itinerary": False
            })

    if not result:
        print(origin, "no usable calendar fares")
        return None

    return result


def merge_calendar(
    routes, origin, results, start, end, today
):
    previous = routes.get(origin, {}).get(
        "fares", []
    )

    by_date = {
        record["date"]: record
        for record in previous
        if (
            isinstance(record, dict)
            and isinstance(record.get("date"), str)
        )
    }

    for day in list(by_date):
        if start.isoformat() <= day <= end.isoformat():
            del by_date[day]

    for record in results:
        by_date[record["date"]] = record

    ceiling = today + timedelta(days=365)

    fares = [
        value
        for key, value in sorted(by_date.items())
        if (
            today.isoformat()
            <= key
            <= ceiling.isoformat()
        )
    ]

    routes[origin] = {
        "destination": DESTINATION,
        "checked_at_utc": iso_now(),
        "fares": fares
    }

    print(
        f"{origin}: {len(results)} returned, "
        f"{len(fares)} dates cached"
    )


def detailed_search(
    key, state, origin, departure_date
):
    data = provider_request(
        key,
        state,
        {
            "engine": "google_flights",
            "departure_id": origin,
            "arrival_id": DESTINATION,
            "outbound_date": departure_date,
            "type": "2",
            "travel_class": "1",
            "adults": "1",
            "stops": "2"
        }
    )

    if data is None:
        return None

    flights = (
        data.get("best_flights", [])
        + data.get("other_flights", [])
    )

    if not isinstance(flights, list):
        return None

    valid = []

    for option in flights:
        if not isinstance(option, dict):
            continue

        legs = option.get("flights")

        if not isinstance(legs, list):
            continue

        if not (1 <= len(legs) <= 2):
            continue

        price = option.get("price")

        if (
            isinstance(price, bool)
            or not isinstance(price, (int, float))
            or not math.isfinite(price)
            or not (0 < price < TARGET_PRICE)
        ):
            continue

        first = legs[0]
        last = legs[-1]

        if not all(
            isinstance(leg, dict)
            for leg in legs
        ):
            continue

        departure = first.get(
            "departure_airport", {}
        )
        arrival = last.get(
            "arrival_airport", {}
        )

        if not isinstance(departure, dict):
            continue

        if not isinstance(arrival, dict):
            continue

        if departure.get("id") != origin:
            continue

        if arrival.get("id") != DESTINATION:
            continue

        # Verify actual departure date.
        departure_time = departure.get(
            "time", ""
        )

        if not departure_time.startswith(
            departure_date
        ):
            continue

        # For a two-leg itinerary, check
        # that the airports connect.
        if len(legs) == 2:
            intermediate_arrival = legs[0].get(
                "arrival_airport", {}
            )
            intermediate_departure = legs[1].get(
                "departure_airport", {}
            )

            if not isinstance(
                intermediate_arrival, dict
            ):
                continue

            if not isinstance(
                intermediate_departure, dict
            ):
                continue

            if (
                intermediate_arrival.get("id")
                != intermediate_departure.get("id")
            ):
                continue

        airlines = []

        for leg in legs:
            airline = str(
                leg.get("airline", "")
            ).strip()

            if airline and airline not in airlines:
                airlines.append(airline)

        connection = ""

        if len(legs) == 2:
            connection = legs[0].get(
                "arrival_airport", {}
            ).get("id", "")

        valid.append({
            "origin": origin,
            "destination": DESTINATION,
            "date": departure_date,
            "price_usd": round(price),
            "airline": " / ".join(airlines)
                       or "Unknown airline",
            "stops": len(legs) - 1,
            "connection": connection,
            "duration_minutes": option.get(
                "total_duration"
            ),
            "verified_at_utc": iso_now(),
            "baggage_verified": False,
            "booking_verified": False
        })

    if not valid:
        return None

    return min(
        valid,
        key=lambda value: value["price_usd"]
    )


def find_candidate(routes, state, today):
    attempts = state.setdefault(
        "verification_attempts", {}
    )

    candidates = []

    for origin in ORIGINS:
        route = routes.get(origin, {})

        for fare in route.get("fares", []):
            if not isinstance(fare, dict):
                continue

            price = fare.get("price_usd")
            date_text = fare.get("date", "")

            try:
                departure = date.fromisoformat(
                    date_text
                )
            except (TypeError, ValueError):
                continue

            if (
                isinstance(price, bool)
                or not isinstance(price, (int, float))
                or not (0 < price < TARGET_PRICE)
                or departure <= today
                or departure > today + timedelta(days=365)
            ):
                continue

            lookup_key = (
                f"{origin}|{date_text}"
            )

            last = parse_time(
                attempts.get(lookup_key)
            )

            if last is not None:
                age = now_utc() - last

                if age < timedelta(
                    hours=VERIFY_COOLDOWN_HOURS
                ):
                    continue

            # Prefer Friday, then lower prices.
            friday_priority = (
                0 if departure.weekday() == 4 else 1
            )

            candidates.append((
                friday_priority,
                price,
                date_text,
                origin
            ))

    if not candidates:
        return None

    candidates.sort()

    _, _, day, origin = candidates[0]

    return origin, day


def expire_old_verifications(routes):
    for route in routes.values():
        for fare in route.get("fares", []):
            if not isinstance(fare, dict):
                continue

            stamp = parse_time(
                fare.get("verified_at_utc")
            )

            if stamp is None:
                fare["verified_itinerary"] = False
                continue

            if now_utc() - stamp > timedelta(
                hours=VERIFICATION_TTL_HOURS
            ):
                fare["verified_itinerary"] = False


def verify_one_candidate(
    key, state, routes, today
):
    candidate = find_candidate(
        routes, state, today
    )

    if candidate is None:
        print("No eligible date for verification.")
        return

    origin, departure = candidate

    print(
        f"Verifying {origin} -> CDG "
        f"on {departure}"
    )

    attempt_key = f"{origin}|{departure}"

    state.setdefault(
        "verification_attempts", {}
    )[attempt_key] = iso_now()

    # Persist the attempt before the search.
    save_json(STATE_PATH, state)

    result = detailed_search(
        key, state, origin, departure
    )

    if result is None:
        print(
            "No qualifying detailed itinerary "
            "returned. No confirmed deal."
        )
        return

    for fare in routes.get(
        origin, {}
    ).get("fares", []):

        if fare.get("date") != departure:
            continue

        fare.update({
            "verified_itinerary": True,
            "verified_at_utc": result[
                "verified_at_utc"
            ],
            "verified_price_usd": result[
                "price_usd"
            ],
            "airline": result["airline"],
            "stops": result["stops"],
            "connection": result["connection"],
            "duration_minutes": result[
                "duration_minutes"
            ],
            "baggage_verified": False,
            "booking_verified": False
        })

        print(
            "QUALIFYING ITINERARY:",
            origin,
            departure,
            f"${result['price_usd']}",
            result["airline"],
            f"{result['stops']} stop(s)"
        )

        return


def main():
    key = os.environ.get(
        "SERPAPI_API_KEY", ""
    ).strip()

    if not key:
        raise SystemExit(
            "SERPAPI_API_KEY secret missing"
        )

    today = now_utc().date()
    month_key = today.strftime("%Y-%m")

    state = read_json(STATE_PATH, {})

    if state.get("month") != month_key:
        state["month"] = month_key
        state["attempts"] = 0

    state.setdefault("next_window", 0)
    state.setdefault("dfw_fallback_half", 0)
    state.setdefault("run_count", 0)
    state.setdefault("verification_attempts", {})

    published = read_json(
        OUTPUT_PATH, {"routes": {}}
    )

    routes = published.setdefault(
        "routes", {}
    )

    window = (
        int(state["next_window"])
        % WINDOW_COUNT
    )

    start = today + timedelta(
        days=1 + window * WINDOW_DAYS
    )

    end = min(
        start + timedelta(
            days=WINDOW_DAYS - 1
        ),
        today + timedelta(days=365)
    )

    print(
        f"Scanning {start} through {end}; "
        f"window {window+1}/{WINDOW_COUNT}"
    )

    for origin in ORIGINS:
        results = calendar_search(
            key, state, origin, start, end
        )

        if results is not None:
            merge_calendar(
                routes, origin,
                results, start, end, today
            )
            continue

        if origin != "DFW":
            continue

        # One shorter DFW fallback.
        half = int(
            state["dfw_fallback_half"]
        ) % 2

        state["dfw_fallback_half"] = (
            half + 1
        ) % 2

        fallback_start = start + timedelta(
            days=half * FALLBACK_DAYS
        )

        fallback_end = min(
            fallback_start + timedelta(
                days=FALLBACK_DAYS - 1
            ),
            end
        )

        if fallback_start <= fallback_end:
            print(
                "DFW fallback:",
                fallback_start,
                "through",
                fallback_end
            )

            fallback = calendar_search(
                key,
                state,
                "DFW",
                fallback_start,
                fallback_end
            )

            if fallback is not None:
                merge_calendar(
                    routes,
                    "DFW",
                    fallback,
                    fallback_start,
                    fallback_end,
                    today
                )

    expire_old_verifications(routes)

    state["run_count"] += 1

    if (
        state["run_count"]
        % VERIFY_EVERY_N_RUNS == 0
    ):
        verify_one_candidate(
            key, state, routes, today
        )
    else:
        print(
            "Skipping detail verification "
            "this run to conserve API credits."
        )

    state["next_window"] = (
        window + 1
    ) % WINDOW_COUNT

    # Remove old cooldown records.
    cutoff = now_utc() - timedelta(days=7)

    state["verification_attempts"] = {
        key: value
        for key, value
        in state["verification_attempts"].items()
        if (
            parse_time(value) is not None
            and parse_time(value) >= cutoff
        )
    }

    published.update({
        "schema_version": 1,
        "generated_at_utc": iso_now(),
        "currency": "USD",
        "one_way": True,
        "max_stops": 1,
        "airline_details_available": True,
        "routes": routes
    })

    save_json(STATE_PATH, state)
    save_json(OUTPUT_PATH, published)

    print(
        f"Monthly API attempts: "
        f"{state['attempts']}/{MONTHLY_LIMIT}"
    )

    print("Cloud calendar update complete.")


if __name__ == "__main__":
    main()
