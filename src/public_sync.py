"""Sync public TimeTree calendars without TimeTree credentials."""
import argparse
import hashlib
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from gcalendar import GoogleCalendarClient

LOG = logging.getLogger(__name__)
BASE = "https://timetreeapp.com/api/v2/public_calendars"
SOURCE = "timetree-public-sync"
HEADERS = {"Accept": "application/json", "X-Timetreea": "web/2.1.0/en"}


def google_client():
    token = os.environ.get("GOOGLE_ACCESS_TOKEN")
    if token:
        return GoogleCalendarClient.from_access_token(token)
    credentials = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    if not credentials:
        raise RuntimeError("Google credentials missing")
    return GoogleCalendarClient(credentials)


def select_sources(sources, code):
    if not code:
        return sources
    matches = [source for source in sources if source["code"] == code]
    if len(matches) != 1:
        raise ValueError(f"Unknown or duplicate source: {code}")
    return matches


def fetch_events(session, code):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", code):
        raise ValueError("Invalid public calendar identifier")
    url = f"{BASE}/{code}/public_events"
    params = {"from": 0}
    seen = set()
    events = []
    while True:
        response = session.get(url, headers=HEADERS, params=params, timeout=30)
        response.raise_for_status()
        data = response.json()
        page = data["public_events"]
        if not isinstance(page, list):
            raise ValueError("Invalid events payload")
        events.extend(page)
        paging = data.get("paging") or {}
        if not paging.get("next"):
            return events
        cursor = paging.get("next_cursor")
        if not cursor or cursor in seen:
            raise ValueError("Incomplete or repeating pagination")
        seen.add(cursor)
        params["cursor"] = cursor


def normalize(raw, code, name):
    raw_id = raw.get("uuid") or raw.get("id")
    if raw_id is None or not raw.get("title"):
        raise ValueError("Event identity/title missing")
    event_id = str(raw_id)
    start_zone = ZoneInfo(raw.get("start_timezone") or "Asia/Tokyo")
    end_zone = ZoneInfo(raw.get("end_timezone") or "Asia/Tokyo")
    start = datetime.fromtimestamp(raw["start_at"] / 1000, start_zone)
    end = datetime.fromtimestamp(raw["end_at"] / 1000, end_zone)
    if end < start:
        raise ValueError("Invalid event interval")
    if raw.get("all_day"):
        start_value = {"date": start.date().isoformat()}
        end_value = {"date": (end.date() + timedelta(days=1)).isoformat()}
    else:
        if end == start:
            end = start + timedelta(minutes=1)
        start_value = {"dateTime": start.isoformat(), "timeZone": start_zone.key}
        end_value = {"dateTime": end.isoformat(), "timeZone": end_zone.key}
    location = raw.get("location") or " ".join(
        str(raw.get(key) or "") for key in ("location_name", "location_address")
    ).strip()
    description = "\n\n".join(dict.fromkeys(str(value) for value in (
        raw.get("note"), raw.get("overview"), raw.get("link_url"), raw.get("url"),
        f"TimeTree: https://timetreeapp.com/public_calendars/{code}",
    ) if value))
    event = {
        "id": hashlib.sha256(f"{SOURCE}:{code}:{event_id}".encode()).hexdigest(),
        "summary": f"[{name}] {raw['title']}",
        "start": start_value,
        "end": end_value,
        "location": str(location or ""),
        "description": description,
        "extendedProperties": {"private": {
            "sync_source": SOURCE,
            "timetree_calendar_code": code,
            "timetree_id": event_id,
        }},
    }
    recurrences = raw.get("recurrences") or []
    if recurrences:
        if not isinstance(recurrences, list) or not all(
            isinstance(rule, str) and rule.startswith("RRULE:") for rule in recurrences
        ):
            raise ValueError("Unsupported recurrence")
        event["recurrence"] = []
        for rule in recurrences:
            if not raw.get("all_day") and re.search(r"(?:^|;)UNTIL=\d{8}(?:;|$)", rule):
                if not raw.get("until_at"):
                    raise ValueError("Timed recurrence has no reliable end")
                until = datetime.fromtimestamp(raw["until_at"] / 1000, timezone.utc)
                rule = re.sub(r"UNTIL=\d{8}(?=;|$)",
                              "UNTIL=" + until.strftime("%Y%m%dT%H%M%SZ"), rule)
            event["recurrence"].append(rule)
    return event


def canonical_time(value):
    if "date" in value:
        return ("date", value["date"])
    return ("dateTime", datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
            .astimezone(timezone.utc))


def equivalent(old, new):
    return (
        all((old.get(k) or "") == (new.get(k) or "")
            for k in ("summary", "location", "description"))
        and (old.get("recurrence") or []) == (new.get("recurrence") or [])
        and all(canonical_time(old[k]) == canonical_time(new[k]) for k in ("start", "end"))
        and old.get("extendedProperties", {}).get("private", {})
        == new["extendedProperties"]["private"]
    )


def sync_one(google, target, code, expected):
    existing = {}
    for item in google.list_events(target, single_events=False):
        props = item.get("extendedProperties", {}).get("private", {})
        if props.get("sync_source") == SOURCE and props.get("timetree_calendar_code") == code:
            existing[item["id"]] = item
    created = updated = skipped = 0
    for event_id, body in expected.items():
        old = existing.get(event_id)
        if old is None:
            google.create_event(target, body)
            created += 1
        elif equivalent(old, body):
            skipped += 1
        else:
            google.update_event(target, event_id, body)
            updated += 1
    missing = len(set(existing) - set(expected))
    # Never delete based on absence alone: a partial or changed upstream feed
    # must not destroy existing Google events. Report missing IDs as a warning.
    LOG.info("%s: created=%d updated=%d skipped=%d absent=%d (not deleted)",
             code, created, updated, skipped, missing)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Fetch and validate only")
    parser.add_argument("--source", help="Sync one public calendar code")
    args = parser.parse_args()
    config = json.loads(Path("public_calendars.json").read_text(encoding="utf-8"))
    sources = select_sources(config["sources"], args.source)
    if not sources:
        raise RuntimeError("No public calendars configured")
    codes = [source["code"] for source in sources]
    if len(codes) != len(set(codes)):
        raise ValueError("Duplicate public calendar code")
    google = None
    targets = {}
    if not args.check:
        targets = json.loads(os.environ.get("PUBLIC_GOOGLE_CALENDAR_IDS", "{}"))
        if not targets:
            raise RuntimeError("Google credentials or target calendar mapping missing")
        missing = set(codes) - set(targets)
        if missing:
            raise RuntimeError(f"Target calendar mapping missing for {sorted(missing)}")
        if any(not str(targets[code]).endswith("@group.calendar.google.com") for code in codes):
            raise ValueError("Use dedicated secondary Google calendars, not a primary calendar")
        if len({targets[code] for code in codes}) != len(codes):
            raise ValueError("Each source must have a dedicated target")
        google = google_client()
    failures = []
    with requests.Session() as session:
        for source in sources:
            code, name = source["code"], source["name"]
            try:
                expected = {}
                for raw in fetch_events(session, code):
                    body = normalize(raw, code, name)
                    if body["id"] in expected:
                        raise ValueError("Duplicate source event ID")
                    expected[body["id"]] = body
                LOG.info("%s: %d validated public events", code, len(expected))
                if not args.check:
                    sync_one(google, targets[code], code, expected)
            except Exception:
                LOG.exception("Source %s failed; no deletion performed", code)
                failures.append(code)
    if failures:
        raise RuntimeError(f"Failed public calendars: {failures}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
