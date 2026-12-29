# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What happened at home: Core, not the model, filters, groups, ranks and caps it.

Pure functions first (``build_items`` → ``compact`` → ``render``), then the one-call
orchestration in :func:`timeline`. The result a model reads is a compact JSON string of
at most ``CAP_TOKENS`` tokens, measured on exactly that string.

NOTE (cap size): the 1 000-token cap counts ``ceil(len(json) / 3)`` characters, stricter
than the chars/4 of ``context_budget.estimate_tokens``: timestamps, colons and short names
tokenise nearer three characters per token in the Llama and Qwen families. Measured on the
fixture night (LUM-1100): 525 characters, 175 of these tokens. The real-house figure is
recorded at owner acceptance and written here when known.

NOTE (model quality, 2026-12-22, ``test_house_model_answer_live``): llama3.2:3b passes one
question of three. For "overnight" it picks ``house_timeline`` but makes up a start date. It
sends ``things`` as text, which ``_name_list`` in ``services.tools`` accepts. It then answers
"did I lock up?", but says the garage "is closed" although the result says the switch does
not show that. Ollama counted 532 prompt tokens for the question with both tools and 358 for
the turn that holds the night. ``qwen3:8b`` is checked at owner acceptance.
"""

from __future__ import annotations

import json
import logging
import math
import re
import sys
from bisect import bisect_right
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime
from datetime import timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from services.house import names
from services.house.windows import Window

_log = logging.getLogger(__name__)

CAP_TOKENS = 1000
MAX_LINE = 160
FLAP_GAP = timedelta(seconds=60)
BURST_GAP = timedelta(minutes=10)
#: From this many lines on, a thing's changes become one line when the answer is too long.
FOLD_FROM = 4
OFFLINE_CLUSTER_GAP = timedelta(minutes=5)
OFFLINE_RETURN_WITHIN = timedelta(minutes=30)

_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_OFFLINE = ("unavailable", "unknown")
_SOURCE_ORDER = {"logbook": 0, "history": 1, "camera": 2}
_RANK_WORDS = {0: "security events", 1: "lights, switches and camera detections", 2: "other"}

CamerasState = Literal["connected", "not_connected", "off", "unreachable", "not_asked"]


@dataclass
class TimelineItem:
    at_local: datetime
    source: Literal["logbook", "history", "camera"]
    key: str
    text: str
    rank: int
    count: int = 1
    end_local: datetime | None = None
    frigate_id: str | None = None
    # A state change: the thing's name and the words of its (last) state.
    change: tuple[str, str] | None = None


@dataclass
class TimelineResult:
    window: Window
    items: list[TimelineItem]
    left_out: dict[int, int] = field(default_factory=dict)
    cameras: CamerasState = "not_connected"
    notes: list[str] = field(default_factory=list)
    at_least_events: bool = False
    not_found: list[str] = field(default_factory=list)
    # Speaker view only: everything asked about was personal. Never rendered to the model.
    personal_only: bool = False


# NOTE: chars/3 undercounts non-Latin names (CJK, Cyrillic, Devanagari tokenise to several tokens
# per character); a household with such names should measure with its own model.
def house_tokens(text: str) -> int:
    """Tokens the cap counts: ``ceil(chars / 3)``, stricter than chars/4 (see the module note)."""
    return math.ceil(len(text) / 3)


def clean(text: str) -> str:
    """Strip control characters and cut to the line limit (names are outside text)."""
    text = _CTRL.sub(" ", text or "").strip()
    return text if len(text) <= MAX_LINE else text[: MAX_LINE - 1].rstrip() + "…"


# --- rows ------------------------------------------------------------------------------


@dataclass
class _Row:
    at: datetime
    source: Literal["logbook", "history"]
    entity_id: str | None
    name: str
    state: str | None
    message: str | None
    domain: str | None
    # Only reachable again after an outage: nobody turned, opened or locked anything.
    back: bool = False


def _parse_when(value, tz: ZoneInfo) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(tz)


def _run_by_the_clock(row: dict) -> bool:
    """An automation started by a timer, often every minute: nothing happened at home."""
    if row.get("domain") != "automation" or not isinstance(row.get("message"), str):
        return False
    return re.search(r"\btriggered by time\b", row["message"]) is not None


def _logbook_rows(
    rows: list,
    tz: ZoneInfo,
    excluded: list[str],
    index: dict[str, names.EntityRef],
    timers: bool,
) -> list[_Row]:
    out: list[_Row] = []
    for r in rows:
        if not isinstance(r, dict) or names.row_hidden(r, excluded, index):
            continue
        if not timers and _run_by_the_clock(r):
            continue
        at = _parse_when(r.get("when"), tz)
        if at is None:
            continue
        eid = r.get("entity_id") if isinstance(r.get("entity_id"), str) else None
        name = r.get("name") if isinstance(r.get("name"), str) and r.get("name") else (eid or "")
        state = r.get("state") if isinstance(r.get("state"), str) else None
        msg = r.get("message") if isinstance(r.get("message"), str) else None
        dom = r.get("domain") if isinstance(r.get("domain"), str) else None
        out.append(_Row(at, "logbook", eid, name, state, msg, dom))
    return out


def history_rows(
    history: list,
    tz: ZoneInfo,
    start: datetime,
    excluded: list[str],
    index: dict[str, names.EntityRef] | None = None,
) -> list[_Row]:
    """Rows of a ``minimal_response`` history read; each list belongs to its own first row's id."""
    out: list[_Row] = []
    for series in history or []:
        if not isinstance(series, list) or not series or not isinstance(series[0], dict):
            continue
        eid = series[0].get("entity_id")
        if not isinstance(eid, str) or (
            names.excluded_by_camera(eid, excluded) and eid not in (index or {})
        ):
            continue
        for r in series:
            if not isinstance(r, dict) or not isinstance(r.get("state"), str):
                continue
            at = _parse_when(r.get("last_changed") or r.get("last_updated"), tz)
            if at is None or at <= start:
                continue  # the first row is the state at the start of the period
            ref = (index or {}).get(eid)
            out.append(_Row(at, "history", eid, ref.name if ref else eid, r["state"], None, None))
    return out


def _spread(n: int) -> list[int]:
    """The positions 0..n-1 in an order whose every beginning covers them evenly (0, middle,
    quarters, ...): keeping the first k of it keeps the whole night, not its first hour."""
    bits = max(n - 1, 1).bit_length()
    return sorted(range(n), key=lambda i: int(f"{i:0{bits}b}"[::-1], 2))


# --- rendering one row -----------------------------------------------------------------


def _hm(dt: datetime, with_day: bool) -> str:
    return f"{dt:%a} {dt:%H:%M}" if with_day else f"{dt:%H:%M}"


def _domain_dc(eid: str | None, index: dict[str, names.EntityRef]) -> tuple[str, str | None]:
    if not eid:
        return "", None
    ref = index.get(eid)
    if ref is not None:
        return ref.domain, ref.device_class
    return eid.split(".", 1)[0], None


def _row_rank(row: _Row, index: dict[str, names.EntityRef]) -> int:
    if row.domain == "homeassistant":
        return 1
    if row.entity_id:
        return names.rank_of(row.entity_id, index, row.name)
    return 0 if names.has_word(row.name, "") else 2


def _row_change(row: _Row, index: dict[str, names.EntityRef]) -> tuple[str, str] | None:
    """The thing's name and the words for its new state, for a row that is a state change."""
    if row.domain != "homeassistant" and row.state is not None:
        domain, dc = _domain_dc(row.entity_id, index)
        if row.back:
            words = f"back online ({names.phrase(domain, dc, row.state)})"
        elif domain == "sensor":
            words = (
                row.state
                if row.state not in _OFFLINE
                else names.phrase(domain, dc, row.state, change=True)
            )
        else:
            words = names.phrase(domain, dc, row.state, change=True)
        return row.name, words
    return None


def _row_text(row: _Row, index: dict[str, names.EntityRef]) -> str:
    if change := _row_change(row, index):
        return ": ".join(change)
    name = "Home Assistant" if row.domain == "homeassistant" else row.name
    return f"{name} {row.message or ''}".strip()


def _reports_a_door(eid: str, index: dict[str, names.EntityRef]) -> bool:
    ref = index.get(eid)
    if ref is None:
        return eid.startswith("lock.")
    return names.tells_of_a_door(ref) and not names.is_shade(ref)


def _told_alone(eid: str, index: dict[str, names.EntityRef]) -> bool:
    """What matters most (a door, the alarm, a leak, smoke, a person): its state after an outage
    is always told. A switch is not, "Front door detection" has many of them."""
    lesser = eid.split(".", 1)[0] in ("switch", "input_boolean")
    return _reports_a_door(eid, index) or (names.rank_of(eid, index) == 0 and not lesser)


def _fold_returns(
    rows: list[_Row], index: dict[str, names.EntityRef]
) -> tuple[list[_Row], list[TimelineItem]]:
    """Lesser things that came back about the same time are one line, not one each."""
    lesser = [r for r in rows if r.back and not _told_alone(r.entity_id, index)]
    clusters: list[list[_Row]] = []
    for r in sorted(lesser, key=lambda r: r.at.timestamp()):
        if clusters and r.at - clusters[-1][-1].at <= OFFLINE_CLUSTER_GAP:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    drop: set[int] = set()
    items: list[TimelineItem] = []
    for cl in clusters:
        things = len({r.entity_id for r in cl})
        if things < 3:
            continue
        drop.update(id(r) for r in cl)
        text = f"Home Assistant: {things} things came back online"
        items.append(TimelineItem(cl[0].at, "logbook", "offline-flood", text, 1, things, cl[-1].at))
    return [r for r in rows if id(r) not in drop], items


def _went_offline(row: _Row, index: dict[str, names.EntityRef]) -> TimelineItem:
    """A change like any other: it is the thing's last known state until it comes back."""
    rank = names.rank_of(row.entity_id, index, row.name)
    change = (row.name, "went offline")
    text = ": ".join(change)
    return TimelineItem(row.at, "logbook", row.entity_id, text, rank, change=change)


def _fold_offline(
    rows: list[_Row], index: dict[str, names.EntityRef], with_day: bool
) -> tuple[list[_Row], list[TimelineItem]]:
    """D24: a restart's unavailable/return flood becomes one line; a lone lock stays a line."""
    state_rows = sorted(
        (r for r in rows if r.state is not None and r.entity_id), key=lambda r: r.at.timestamp()
    )
    offline = [r for r in state_rows if r.state in _OFFLINE]
    if not offline:
        return rows, []
    by_entity: dict[str, list[_Row]] = {}
    for r in state_rows:
        own = by_entity.setdefault(r.entity_id, [])
        r.back = r.state not in _OFFLINE and bool(own) and own[-1].state in _OFFLINE
        own.append(r)
    returns: dict[int, _Row | None] = {}
    for r in offline:
        own = by_entity[r.entity_id]
        after = bisect_right(own, r.at.timestamp(), key=lambda s: s.at.timestamp())
        nxt = own[after] if after < len(own) else None
        if nxt is not None and nxt.at - r.at > OFFLINE_RETURN_WITHIN:
            nxt = None
        # NOTE: unavailable → unknown → value reads as "not back" (the first later row decides).
        returns[id(r)] = nxt if nxt is not None and nxt.state not in _OFFLINE else None
    clusters: list[list[_Row]] = [[offline[0]]]
    for r in offline[1:]:
        if r.at - clusters[-1][-1].at <= OFFLINE_CLUSTER_GAP:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    drop: set[int] = set()
    items: list[TimelineItem] = []
    for cl in clusters:
        ents = list(dict.fromkeys(r.entity_id for r in cl))
        for r in cl:
            drop.add(id(r))
        rets = [returns[id(r)] for r in cl]
        for ret in rets:
            if ret is not None and not _told_alone(ret.entity_id, index):
                drop.add(id(ret))
        if len(ents) >= 3:
            start = cl[0].at
            ends = [r.at for r in rets if r is not None]
            end = max(ends) if ends else cl[-1].at
            ha = [
                r
                for r in rows
                if r.domain == "homeassistant"
                and r.message
                and re.search(r"start|stop|restart", r.message)
                and start <= r.at <= end
            ]
            for r in ha:
                drop.add(id(r))
            all_back = all(ret is not None for ret in rets)
            if ha:
                text = f"Home Assistant restarted; {len(ents)} things were offline briefly"
            elif all_back:
                text = f"Home Assistant: {len(ents)} things were offline briefly"
            else:
                text = (
                    f"Home Assistant: {len(ents)} things went offline and some had not "
                    f"come back by {_hm(end, with_day)}"
                )
            # A lock or door that stayed away is named: its last line must not be "locked".
            # The last outage decides: it may have come back once before.
            final = {r.entity_id: (r, ret) for r, ret in zip(cl, rets)}
            gone = {
                eid: r
                for eid, (r, ret) in final.items()
                if ret is None and _reports_a_door(eid, index)
            }
            items.append(
                TimelineItem(start, "logbook", "offline-flood", text, 1, len(ents) - len(gone), end)
            )
            items += [_went_offline(r, index) for r in gone.values()]
        else:
            for r, ret in zip(cl, rets):
                rank = names.rank_of(r.entity_id, index, r.name)
                if ret is None:
                    items.append(_went_offline(r, index))
                    continue
                text = f"{r.name}: offline until {_hm(ret.at, with_day)}"
                change = _row_change(ret, index)
                items.append(
                    TimelineItem(r.at, "logbook", r.entity_id, text, rank, 1, ret.at, change=change)
                )
    return [r for r in rows if id(r) not in drop], items


def _collapse_flapping(
    rows: list[_Row], index: dict[str, names.EntityRef], with_day: bool
) -> tuple[list[_Row], list[TimelineItem]]:
    """Three or more changes of one entity, each under a minute after the last, become one line."""
    by_ent: dict[str, list[_Row]] = {}
    for r in sorted(rows, key=lambda r: r.at.timestamp()):
        if r.state is not None and r.entity_id and r.state not in _OFFLINE:
            by_ent.setdefault(r.entity_id, []).append(r)
    drop: set[int] = set()
    items: list[TimelineItem] = []
    for eid, rs in by_ent.items():
        groups: list[list[_Row]] = [[rs[0]]]
        for r in rs[1:]:
            if r.at - groups[-1][-1].at < FLAP_GAP:
                groups[-1].append(r)
            else:
                groups.append([r])
        for g in groups:
            if len(g) < 3:
                continue
            name, last = _row_change(g[-1], index)
            text = (
                f"{name}: changed {len(g)} times, "
                f"{_hm(g[0].at, with_day)}–{_hm(g[-1].at, with_day)}, last: {last}"
            )
            items.append(
                TimelineItem(
                    g[0].at,
                    "logbook",
                    eid,
                    text,
                    names.rank_of(eid, index, name),
                    len(g),
                    g[-1].at,
                    change=(name, last),
                )
            )
            drop.update(id(r) for r in g)
    return [r for r in rows if id(r) not in drop], items


# --- cameras ---------------------------------------------------------------------------


def _event_sub_label(ev: dict) -> str | None:
    sub = ev.get("sub_label")
    if isinstance(sub, (list, tuple)):
        sub = sub[0] if sub else None
    return sub if isinstance(sub, str) and sub else None


def _picture_id(burst: list[dict]) -> str | None:
    """The one event whose picture stands for a burst: with a snapshot, best score, latest."""

    def worth(ev: dict) -> tuple[bool, float, float]:
        data = ev.get("data")
        score = data.get("top_score") if isinstance(data, dict) else None
        # ``true`` is an int in Python. The comparison is exact for a huge integer and False for
        # NaN, where ``math.isfinite`` would raise on the first.
        ok = isinstance(score, (int, float)) and not isinstance(score, bool)
        ok = ok and abs(score) <= sys.float_info.max
        return ev.get("has_snapshot") is not False, score if ok else 0.0, ev["start_time"]

    with_id = [ev for ev in burst if isinstance(ev.get("id"), str)]
    return max(with_id, key=worth)["id"] if with_id else None


def _camera_items(
    events: list, tz: ZoneInfo, excluded: list[str], with_day: bool
) -> list[TimelineItem]:
    """Frigate events → lines: no false positives, no excluded cameras, bursts grouped."""
    barred = {c.lower() for c in excluded}
    evs: list[tuple[datetime, datetime, dict]] = []
    for ev in events or []:
        if not isinstance(ev, dict) or ev.get("false_positive") is True:
            continue
        cam, label = ev.get("camera"), ev.get("label")
        start = ev.get("start_time")
        if not isinstance(cam, str) or not isinstance(label, str) or cam.lower() in barred:
            continue
        if not isinstance(start, (int, float)):
            continue
        end = ev.get("end_time")
        end = end if isinstance(end, (int, float)) else start
        evs.append((datetime.fromtimestamp(start, tz), datetime.fromtimestamp(end, tz), ev))
    evs.sort(key=lambda e: e[0])
    groups: dict[tuple[str, str], list[list[tuple[datetime, datetime, dict]]]] = {}
    for s, e, ev in evs:
        key = (ev["camera"], ev["label"])
        gl = groups.setdefault(key, [])
        if gl and s - max(x[1] for x in gl[-1]) <= BURST_GAP:
            gl[-1].append((s, e, ev))
        else:
            gl.append([(s, e, ev)])
    out: list[TimelineItem] = []
    for (cam, label), gl in groups.items():
        pretty = cam.replace("_", " ")
        pretty = pretty[:1].upper() + pretty[1:]
        rank = 0 if label == "person" else 1
        for g in gl:
            first, last_end = g[0][0], max(x[1] for x in g)
            if len(g) == 1:
                ev = g[0][2]
                zones = [z for z in ev.get("zones") or [] if isinstance(z, str)]
                text = f"{pretty} camera: {label}"
                if zones:
                    text += f" ({', '.join(zones)})"
                sub = _event_sub_label(ev)
                if sub:
                    text += f" — {sub}"
                frigate_id = ev.get("id") if isinstance(ev.get("id"), str) else None
                out.append(
                    TimelineItem(
                        first, "camera", f"{cam}|{label}", text, rank, 1, last_end, frigate_id
                    )
                )
            else:
                text = f"{pretty}: {label} ×{len(g)}"
                out.append(
                    TimelineItem(
                        first,
                        "camera",
                        f"{cam}|{label}",
                        text,
                        rank,
                        len(g),
                        last_end,
                        _picture_id([x[2] for x in g]),
                    )
                )
    return out


# --- building, compacting, rendering ---------------------------------------------------


def build_items(
    *,
    logbook: list,
    history: list,
    events: list,
    index: dict[str, names.EntityRef],
    window: Window,
    excluded: list[str] = (),  # type: ignore[assignment]
    timers: bool = False,
) -> list[TimelineItem]:
    """Steps 1–4 of the compaction: normalise, drop, fold offline floods, collapse, group.

    ``timers`` keeps the runs of automations started by the clock (asked about by name).
    """
    excluded = list(excluded)
    tz = ZoneInfo(window.tz)
    with_day = (window.end_utc - window.start_utc) > timedelta(hours=24)
    lb = _logbook_rows(logbook, tz, excluded, index, timers)
    seen = {(r.entity_id, int(r.at.timestamp()), r.state) for r in lb if r.state is not None}
    hist = [
        r
        for r in history_rows(history, tz, window.start_utc.astimezone(tz), excluded, index)
        if (r.entity_id, int(r.at.timestamp()), r.state) not in seen
    ]
    rows = lb + hist
    rows, folded = _fold_offline(rows, index, with_day)
    rows, returned = _fold_returns(rows, index)
    rows, flaps = _collapse_flapping(rows, index, with_day)
    items = [
        TimelineItem(
            r.at,
            r.source,
            r.entity_id or r.name,
            _row_text(r, index),
            _row_rank(r, index),
            change=_row_change(r, index),
        )
        for r in rows
    ]
    items += folded + returned + flaps + _camera_items(events, tz, excluded, with_day)
    for it in items:
        it.text = _decorate_span(it, with_day)
    return items


def _decorate_span(it: TimelineItem, with_day: bool) -> str:
    """Prefix the time (and the span of a burst or an offline flood)."""
    text = clean(it.text)
    if it.source == "camera" and it.count > 1 and it.end_local:
        return f"{_hm(it.at_local, with_day)}–{_hm(it.end_local, with_day)} {text}"
    if it.key == "offline-flood" and it.end_local:
        return f"{_hm(it.at_local, with_day)}–{_hm(it.end_local, with_day)} {text}"
    return f"{_hm(it.at_local, with_day)} {text}"


def _footer(left: dict[int, int]) -> str:
    total = sum(left.values())
    parts = [f"{n} {_RANK_WORDS[r]}" for r, n in sorted(left.items()) if n]
    return (
        f"and {total} more: {', '.join(parts)}; ask about one camera, one thing or a shorter time"
    )


def render(result: TimelineResult) -> str:
    """The compact JSON a model reads (D8). The 1 000-token cap is measured on this string."""
    notes = list(result.notes)
    if result.at_least_events:
        notes.append("at least 200 camera events in this period")
    lines = [it.text for it in result.items]
    left = sum(result.left_out.values())
    if left:
        lines.append(_footer(result.left_out))
    body: dict = {
        "window": result.window.label,
        "time_zone": result.window.tz,
        "lines": lines,
        "left_out": left,
        "cameras": result.cameras,
    }
    if notes:
        body["note"] = ". ".join(n.rstrip(".") for n in notes) + "."
    if result.not_found:
        body["not_found"] = result.not_found
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def _screen(items: list[TimelineItem], notes: list[str]) -> list[TimelineItem]:
    """D25: drop each line the injection scanner flags; the rest of the answer survives."""
    import config

    if not config.is_tool_result_scanner_enabled():
        return items
    from services.tool_result_scanner import scan_tool_result

    kept = [it for it in items if not scan_tool_result(it.text)["flagged"]]
    if len(kept) != len(items):
        notes.append("part of this was withheld because it looked like instructions")
    return kept


def _fold_busy(items: list[TimelineItem], from_rank: int, with_day: bool) -> list[TimelineItem]:
    """One line for each busy thing: "Patio door: changed 40 times, 18:05–05:10, last: closed"."""
    groups: dict[str, list[TimelineItem]] = {}
    for it in items:
        if it.change is not None and it.rank >= from_rank:
            groups.setdefault(it.key, []).append(it)
    lines = {id(it): it for it in items}
    for key, group in groups.items():
        if len(group) < FOLD_FROM or len(group) == len(items):  # the only thing asked about
            continue
        first, last = group[0], max(group, key=lambda g: (g.end_local or g.at_local).timestamp())
        end = last.end_local or last.at_local
        count = sum(g.count for g in group)
        name, words = last.change
        text = f"{name}: changed {count} times, until {_hm(end, with_day)}, last: {words}"
        folded = TimelineItem(
            first.at_local, first.source, key, text, first.rank, count, end, change=last.change
        )
        folded.text = _decorate_span(folded, with_day)
        lines[id(first)] = folded  # in the place of the first one
        for g in group[1:]:
            del lines[id(g)]
    return list(lines.values())


def compact(
    items: list[TimelineItem],
    *,
    window: Window,
    cameras: CamerasState,
    notes: list[str] | None = None,
    at_least_events: bool = False,
    not_found: list[str] | None = None,
    cap_tokens: int = CAP_TOKENS,
) -> TimelineResult:
    """Sort, screen and cap the lines until the JSON fits.

    The many changes of one busy thing become one line, first for minor things and then, when
    that is not enough, for doors and locks too. What still doesn't fit is dropped, lowest rank
    first and evenly over the period, so that a busy evening never hides the night.
    """
    given = notes = list(notes or [])
    # By the instant: when the clocks go back, 02:10 comes twice.
    ordered = sorted(items, key=lambda it: (it.at_local.timestamp(), _SOURCE_ORDER[it.source]))
    with_day = (window.end_utc - window.start_utc) > timedelta(hours=24)

    def result(kept: list[TimelineItem], left: dict[int, int]) -> TimelineResult:
        return TimelineResult(
            window, kept, left, cameras, notes, at_least_events, list(not_found or [])
        )

    def capped(lines: list[TimelineItem]) -> TimelineResult:
        nonlocal notes
        notes = list(given)
        lines = _screen(lines, notes)
        whole = result(lines, {})
        if house_tokens(render(whole)) <= cap_tokens:
            return whole
        drop_order: list[int] = []
        for rank in sorted({it.rank for it in lines}, reverse=True):
            places = [i for i, it in enumerate(lines) if it.rank == rank]
            # A thing's last change goes last: "unlocked" must not end as an earlier "locked".
            # A message ("was opened by the keypad") is no change and takes no change's place.
            last = {lines[i].key: i for i in places if lines[i].change}
            final = list(last.values())
            earlier = sorted(set(places) - set(final))
            drop_order += [earlier[k] for k in reversed(_spread(len(earlier)))]
            drop_order += [final[k] for k in reversed(_spread(len(final)))]

        def with_dropped(k: int) -> TimelineResult:
            gone = set(drop_order[:k])
            left: dict[int, int] = {}
            for i in gone:
                left[lines[i].rank] = left.get(lines[i].rank, 0) + lines[i].count
            return result([it for i, it in enumerate(lines) if i not in gone], left)

        lo, hi = 1, len(lines)
        while lo < hi:  # the smallest k that fits; size shrinks as k grows
            mid = (lo + hi) // 2
            if house_tokens(render(with_dropped(mid))) <= cap_tokens:
                hi = mid
            else:
                lo = mid + 1
        return with_dropped(lo)

    out = capped(ordered)
    for from_rank in (1, 0):
        if not out.left_out:
            break
        if from_rank == 0 and not any(rank < 2 for rank in out.left_out):
            break  # only minor things are missing: keep the times of the doors
        out = capped(_fold_busy(ordered, from_rank, with_day))
    return out
