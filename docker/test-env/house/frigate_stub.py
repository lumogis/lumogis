# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A Frigate HTTP stub that replays the test house's night (LUM-1100).

Runs in its own container on the test environment's internal network, next to
the Home Assistant fixture, and answers the read side of Frigate's API from the
same ``house-night.json`` the Home Assistant seed uses.

The event shape follows Frigate 0.16's ``/api/events`` response. Known
differences from real Frigate: no clip route (so ``has_clip`` is false),
``thumbnail`` is always null, there are no in-progress events (``end_time`` is
never null), and there is no authentication. A later issue compares the stub
with the owner's real Frigate.

``GET /api/stub/night`` is test-only (outside Frigate's API): the night the
stub resolved, so the preparation step can check that Home Assistant resolved
the same one.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from urllib.parse import unquote
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

import house_night

VERSION = "0.16.0-stub"
TZ_ENV = "LUMOGIS_TEST_HA_TZ"
DEFAULT_LIMIT = 100

# Drawn cartoons of the night's person and car, named by the event's ``id_suffix``.
PICTURES = Path(__file__).resolve().parent / "pictures"

# A 1x1 grey JPEG (generated once with Pillow), served for an event without a drawing.
_PLACEHOLDER_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwAooooA/9k="
)


def build_events(night: house_night.Night) -> list[dict[str, Any]]:
    events = []
    for item in night.items:
        if item.kind != "frigate":
            continue
        d = item.data
        events.append(
            {
                "id": f"{d['start_ts']:.6f}-{d['id_suffix']}",
                "label": d["label"],
                "sub_label": None,
                "camera": d["camera"],
                "start_time": d["start_ts"],
                "end_time": d["end_ts"],
                "false_positive": d["false_positive"],
                "zones": list(d["zones"]),
                "thumbnail": None,
                "has_clip": False,
                "has_snapshot": True,
                "retain_indefinitely": False,
                "plus_id": None,
                "model_hash": None,
                "detector_type": "cpu",
                "model_type": "ssd",
                "data": {
                    "box": [0.4, 0.3, 0.2, 0.5],
                    "region": [0.3, 0.2, 0.4, 0.6],
                    "score": d["score"],
                    "top_score": d["score"],
                    "attributes": [],
                    "type": "object",
                },
            }
        )
    return events


class BadParameter(ValueError):
    """A query parameter Frigate would answer with a 400."""


def _csv(params: dict[str, list[str]], *names: str) -> list[str] | None:
    """Comma-separated values of the first name present; None for absent or `all`."""
    for name in names:
        if name in params:
            values = [v for raw in params[name] for v in raw.split(",") if v]
            return None if not values or "all" in values else values
    return None


def _number(params: dict[str, list[str]], name: str) -> float | None:
    if name not in params:
        return None
    try:
        return float(params[name][0])
    except ValueError as exc:
        raise BadParameter(f"{name} must be a number") from exc


def filter_events(
    events: list[dict[str, Any]], params: dict[str, list[str]]
) -> list[dict[str, Any]]:
    after, before = _number(params, "after"), _number(params, "before")
    min_score = _number(params, "min_score")
    limit = _number(params, "limit")
    cameras = _csv(params, "camera", "cameras")
    labels = _csv(params, "label", "labels")
    zones = _csv(params, "zone", "zones")
    has_clip = _number(params, "has_clip")
    has_snapshot = _number(params, "has_snapshot")
    out = []
    for ev in events:
        if after is not None and not ev["start_time"] > after:
            continue
        if before is not None and not ev["start_time"] < before:
            continue
        if cameras and ev["camera"] not in cameras:
            continue
        if labels and ev["label"] not in labels:
            continue
        if zones and not set(zones) & set(ev["zones"]):
            continue
        if has_clip is not None and ev["has_clip"] != bool(has_clip):
            continue
        if has_snapshot is not None and ev["has_snapshot"] != bool(has_snapshot):
            continue
        if min_score is not None and ev["data"]["top_score"] < min_score:
            continue
        out.append(ev)
    out.sort(key=lambda ev: ev["start_time"], reverse=True)
    if limit is None:
        return out[:DEFAULT_LIMIT]
    if limit != limit or limit in (float("inf"), float("-inf")):
        raise BadParameter("limit must be a finite number")
    return out if limit < 0 else out[: int(limit)]  # -1 means no limit, as in Frigate


def picture_of(event_id: str) -> bytes:
    """The drawing for an id this stub made up itself (``<start>-<suffix>``), else the grey one."""
    drawing = PICTURES / f"{event_id.rsplit('-', 1)[-1]}.jpg"
    return drawing.read_bytes() if drawing.is_file() else _PLACEHOLDER_JPEG


def make_handler(night: house_night.Night, events: list[dict[str, Any]]):
    by_id = {ev["id"]: ev for ev in events}
    night_info = {
        "night_date": night.date.isoformat(),
        "time_zone": night.time_zone,
        "window_start": night.window_start.isoformat(),
        "window_end": night.window_end.isoformat(),
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: Any) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            url = urlparse(self.path)
            parts = [unquote(p) for p in url.path.split("/") if p]
            if parts == ["api", "version"]:
                self._send(200, VERSION.encode(), "text/plain")
            elif parts == ["api", "stub", "night"]:
                self._json(200, night_info)
            elif parts == ["api", "events"]:
                try:
                    self._json(200, filter_events(events, parse_qs(url.query)))
                except BadParameter as exc:
                    self._json(400, {"success": False, "message": str(exc)})
            elif len(parts) in (3, 4) and parts[:2] == ["api", "events"]:
                ev = by_id.get(parts[2])
                if ev is None:
                    self._json(404, {"success": False, "message": "Event not found"})
                elif len(parts) == 3:
                    self._json(200, ev)
                elif parts[3] in ("thumbnail.jpg", "snapshot.jpg"):
                    self._send(200, picture_of(ev["id"]), "image/jpeg")
                else:
                    self._json(404, {"success": False, "message": "Not found"})
            else:
                self._json(404, {"success": False, "message": "Not found"})

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[frigate-stub] {self.address_string()} {fmt % args}\n")

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--night", required=True, help="path to house-night.json")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - internal test network
    args = parser.parse_args(argv)

    tz_name = os.environ.get(TZ_ENV, "")
    if not tz_name:
        print(f"[frigate-stub] {TZ_ENV} is required", file=sys.stderr)
        return 2
    try:
        ZoneInfo(tz_name)
        night = house_night.resolve(
            house_night.load(args.night), tz_name, datetime.now(ZoneInfo(tz_name))
        )
    except ZoneInfoNotFoundError:
        print(f"[frigate-stub] unknown time zone {tz_name!r} in {TZ_ENV}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"[frigate-stub] bad night file {args.night}: {exc}", file=sys.stderr)
        return 2

    events = build_events(night)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(night, events))
    print(
        f"[frigate-stub] {len(events)} events for the night of {night.date} "
        f"({tz_name}) on :{args.port}",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
