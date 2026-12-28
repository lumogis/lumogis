# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Who may be identified at a speaker, and what still blocks speaking aloud (LUM-1111).

Two keys: an admin links a member to a Home Assistant person, phone and voiceprint; only the member
turns identification on. Two switches: the house has a trial mode, and each member has their own
trial behind it. In trial mode decisions are logged and nothing personal is spoken.

The blockers are checked once, when the member goes live. After that only a wrong recognition, a
changed link or a changed voiceprint ends it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from dataclasses import field
from datetime import datetime

from services.speaker import settings as speaker_settings

import config

TRIAL_DAYS = 14
MIN_REVIEWED = 20
LIVE_WINDOW_MIN = 15
RECORDING_WINDOW_MIN = 30
#: Tests the member ticks off themselves. O1 and O4 belong to a speaker (its "tested" mark).
MEMBER_TESTS = ("O2", "O3", "O5", "O6")
#: What O5 and O6 need first: they only mean something while answers are really spoken.
_BEFORE_LIVE_WINDOW = ("O2", "O3")


class Blocked(Exception):
    """The change is refused; ``blockers`` says why, as fixed codes."""

    def __init__(self, blockers: list[str]):
        super().__init__(", ".join(blockers))
        self.blockers = blockers


class Taken(Exception):
    """Another member already has this person, phone or voiceprint."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Household:
    voice_source: str = "none"
    trial_mode: bool = True
    last_tts_disk_cache: bool | None = None


@dataclass(frozen=True)
class MemberIdentity:
    user_id: str
    ha_person_entity: str | None = None
    presence_entity: str | None = None
    voiceprint_entity: str | None = None
    enabled: bool = False
    notify: bool = True
    confirmed_count: int | None = None
    confirmed_enrolment_at: datetime | None = None
    confirmed_at: datetime | None = None
    trial_started_at: datetime | None = None
    trial_failed_at: datetime | None = None
    live_since: datetime | None = None
    test_window: str | None = None  # only while it is open
    test_window_until: datetime | None = None
    owner_tests: dict[str, bool] = field(default_factory=dict)
    trial_days: float = 0.0  # since trial_started_at, by the database clock

    @property
    def linked(self) -> bool:
        return bool(self.ha_person_entity and self.presence_entity and self.voiceprint_entity)


_MEMBER_SQL = (
    "SELECT *, (test_window_until > now()) AS window_open, "
    "EXTRACT(EPOCH FROM now() - trial_started_at) / 86400 AS trial_days "
    "FROM speaker_member_identity WHERE "
)


def _member(row: dict) -> MemberIdentity:
    tests = row["owner_tests"]
    tests = json.loads(tests) if isinstance(tests, str) else (tests or {})
    is_open = bool(row["window_open"])
    return MemberIdentity(
        user_id=row["user_id"],
        ha_person_entity=row["ha_person_entity"],
        presence_entity=row["presence_entity"],
        voiceprint_entity=row["voiceprint_entity"],
        enabled=row["enabled"],
        notify=row["notify"],
        confirmed_count=row["confirmed_count"],
        confirmed_enrolment_at=row["confirmed_enrolment_at"],
        confirmed_at=row["confirmed_at"],
        trial_started_at=row["trial_started_at"],
        trial_failed_at=row["trial_failed_at"],
        live_since=row["live_since"],
        test_window=row["test_window"] if is_open else None,
        test_window_until=row["test_window_until"] if is_open else None,
        owner_tests={t: bool(tests.get(t)) for t in MEMBER_TESTS},
        trial_days=float(row["trial_days"] or 0),
    )


def household() -> Household:
    row = config.get_metadata_store().fetch_one(
        "SELECT voice_source, trial_mode, last_tts_disk_cache "
        "FROM speaker_identity_household WHERE id = 1"
    )
    return Household(**row) if row else Household()


def get_member(user_id: str) -> MemberIdentity:
    # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
    row = config.get_metadata_store().fetch_one(_MEMBER_SQL + "user_id = %s", (user_id,))
    return (
        _member(row)
        if row
        else MemberIdentity(user_id, owner_tests=dict.fromkeys(MEMBER_TESTS, False))
    )


def member_for_person(ha_person: str) -> MemberIdentity | None:
    row = config.get_metadata_store().fetch_one(_MEMBER_SQL + "ha_person_entity = %s", (ha_person,))
    return _member(row) if row else None


def linked_members() -> list[MemberIdentity]:
    """Every member with a link (the admin's own entry). Never shown with who turned it on."""
    rows = config.get_metadata_store().fetch_all(
        _MEMBER_SQL + "ha_person_entity IS NOT NULL ORDER BY user_id"
    )
    return [_member(r) for r in rows]


# -- what is still missing ----------------------------------------------------------------------


def _evidence(m: MemberIdentity) -> tuple[int, int]:
    """(turns the member confirmed as theirs, recognised turns nobody looked at), this trial."""
    # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
    row = config.get_metadata_store().fetch_one(
        "SELECT count(*) FILTER (WHERE review = 'me') AS mine, "
        "count(*) FILTER (WHERE review IS NULL AND decision = 'identified') AS open "
        "FROM speaker_identity_log WHERE user_id = %s AND NOT test_run AND created_at >= %s",
        (m.user_id, m.trial_started_at),
    )
    return int(row["mine"]), int(row["open"])


def _trial_blockers(m: MemberIdentity, tests: tuple[str, ...]) -> list[str]:
    """Conditions 1 to 3 and the ticked *tests*."""
    if not m.enabled or m.trial_started_at is None:
        return ["not_enabled"]
    out = []
    if m.trial_days < TRIAL_DAYS:
        out.append("trial_days")
    mine, unreviewed = _evidence(m)
    if mine < MIN_REVIEWED:
        out.append("reviewed_rows")
    if unreviewed:
        out.append("unreviewed_rows")
    if m.trial_failed_at is not None:
        out.append("trial_failed")
    return out + [f"test_{t}" for t in tests if not m.owner_tests.get(t)]


def member_blockers(m: MemberIdentity) -> list[str]:
    """What still stops this member from going live."""
    return _trial_blockers(m, MEMBER_TESTS)


def live_window_blockers(m: MemberIdentity) -> list[str]:
    """What stops a supervised live window: everything but O5 and O6, which it is for. Without a
    tested speaker or with speech files kept nothing would be spoken, and the tests prove nothing.
    """
    out = _trial_blockers(m, _BEFORE_LIVE_WINDOW)
    house = household()
    if house.trial_mode:
        out.append("house_trial")
    return out + [
        b for b in house_blockers(house) if b in ("no_tested_speaker", "speech_files_kept")
    ]


def house_blockers(h: Household | None = None) -> list[str]:
    """What stops the admin from ending the house's trial mode. Never says whose trial failed."""
    h = h or household()
    row = config.get_metadata_store().fetch_one(
        "SELECT EXISTS (SELECT 1 FROM house_speakers WHERE tested_at IS NOT NULL) AS tested, "
        "EXISTS (SELECT 1 FROM speaker_member_identity m JOIN users u ON u.id = m.user_id "
        "WHERE m.trial_failed_at IS NOT NULL AND m.enabled AND NOT u.disabled) AS failed"
    )
    out = []
    if h.voice_source == "none":
        out.append("no_voice_source")
    if not row["tested"]:
        out.append("no_tested_speaker")
    if h.last_tts_disk_cache is not False:
        out.append("speech_files_kept")
    if row["failed"]:
        out.append("wrong_person")
    return out


# -- the household's switches (admin) -----------------------------------------------------------


def put_household(*, voice_source: str, trial_mode: bool) -> Household:
    """Raises :class:`Blocked` when trial mode may not end yet. Another voice source starts
    every trial over: the evidence was about the old one."""
    ms = config.get_metadata_store()
    with ms.transaction():
        ms.execute("SELECT 1 FROM speaker_identity_household WHERE id = 1 FOR UPDATE")
        before = household()
        changed = voice_source != before.voice_source
        if not trial_mode and (before.trial_mode or changed):
            blockers = house_blockers(Household(voice_source, True, before.last_tts_disk_cache))
            if changed:
                blockers.append("voice_source_changed")
            if blockers:
                raise Blocked(blockers)
        ms.execute(
            "UPDATE speaker_identity_household SET voice_source = %s, trial_mode = %s, "
            "updated_at = now() WHERE id = 1",
            (voice_source, trial_mode),
        )
        if changed:
            ms.execute(f"UPDATE speaker_member_identity SET {_RESTART}")  # noqa: S608 - fixed text
    return Household(voice_source, trial_mode, before.last_tts_disk_cache)


_RESTART = (
    "trial_started_at = CASE WHEN enabled THEN now() END, trial_failed_at = NULL, "
    "live_since = NULL, test_window = NULL, test_window_until = NULL, "
    "owner_tests = '{}'::jsonb, updated_at = now()"
)


def link_member(
    user_id: str, *, ha_person: str | None, presence: str | None, voiceprint: str | None
) -> MemberIdentity:
    """Set or clear a member's link. Any change turns them off and starts their trial over."""
    ms = config.get_metadata_store()
    before = get_member(user_id)
    wanted = (ha_person, presence, voiceprint)
    if wanted == (before.ha_person_entity, before.presence_entity, before.voiceprint_entity):
        return before
    with ms.transaction():
        for column, value, code in (
            ("ha_person_entity", ha_person, "person_taken"),
            ("presence_entity", presence, "phone_taken"),
            ("voiceprint_entity", voiceprint, "voiceprint_taken"),
        ):
            if value and ms.fetch_one(
                f"SELECT 1 FROM speaker_member_identity WHERE {column} = %s AND user_id <> %s",  # noqa: S608 - fixed names
                (value, user_id),
            ):
                raise Taken(code)
        ms.execute(
            "INSERT INTO speaker_member_identity "
            "(user_id, ha_person_entity, presence_entity, voiceprint_entity) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (user_id) DO UPDATE SET "
            "ha_person_entity = EXCLUDED.ha_person_entity, "
            "presence_entity = EXCLUDED.presence_entity, "
            "voiceprint_entity = EXCLUDED.voiceprint_entity, enabled = FALSE, "
            "confirmed_count = NULL, confirmed_enrolment_at = NULL, confirmed_at = NULL, "
            "trial_started_at = NULL, trial_failed_at = NULL, live_since = NULL, "
            "test_window = NULL, test_window_until = NULL, owner_tests = '{}'::jsonb, "
            "updated_at = now()",
            (user_id, *wanted),
        )
        speaker_settings.forget_unlinked_voiceprints(ms)
    return get_member(user_id)


# -- the member's own choices -------------------------------------------------------------------


def reported_enrolment(voiceprint: str) -> datetime | None:
    row = config.get_metadata_store().fetch_one(
        "SELECT enrolment_last_on FROM speaker_identity_voiceprint WHERE voiceprint_entity = %s",
        (voiceprint,),
    )
    return row["enrolment_last_on"] if row else None


def confirm_voiceprint(user_id: str, *, count: int, enrolment_at: datetime) -> bool:
    """The member says "this voiceprint is my voice, as it is now". True when it had changed.

    A changed voiceprint ends live mode here and needs test O2 again: someone else's voice may
    have been added to it. The two trial weeks stand."""
    # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
    row = config.get_metadata_store().fetch_one(
        "WITH old AS (SELECT confirmed_count, confirmed_enrolment_at "
        "  FROM speaker_member_identity WHERE user_id = %(u)s FOR UPDATE), "
        "c AS (SELECT (confirmed_count, confirmed_enrolment_at) IS DISTINCT FROM "
        "  (%(n)s::integer, %(t)s::timestamptz) AS changed FROM old) "
        "UPDATE speaker_member_identity m SET confirmed_count = %(n)s, "
        "confirmed_enrolment_at = %(t)s, confirmed_at = now(), updated_at = now(), "
        "live_since = CASE WHEN c.changed THEN NULL ELSE m.live_since END, "
        # SCOPE-EXEMPT: still the member's own row.
        "test_window = CASE WHEN c.changed THEN NULL ELSE m.test_window END, "
        "test_window_until = CASE WHEN c.changed THEN NULL ELSE m.test_window_until END, "
        "owner_tests = CASE WHEN c.changed THEN m.owner_tests - 'O2' ELSE m.owner_tests END "
        "FROM c WHERE m.user_id = %(u)s RETURNING c.changed",
        {"u": user_id, "n": count, "t": enrolment_at},  # type: ignore[arg-type]
    )
    return bool(row and row["changed"])


def put_member(
    user_id: str, *, enabled: bool, notify: bool, owner_tests: dict[str, bool]
) -> MemberIdentity:
    """The member's switch. Turning it off stops everything at once but keeps the trial's start;
    turning it on needs a link and a confirmed voiceprint (:class:`Blocked`)."""
    m = get_member(user_id)
    missing = [
        code
        for code, bad in (("not_linked", not m.linked), ("not_confirmed", m.confirmed_at is None))
        if bad
    ]
    if enabled and missing:
        raise Blocked(missing)
    ticks = {t: bool(owner_tests.get(t, m.owner_tests.get(t))) for t in MEMBER_TESTS}
    config.get_metadata_store().execute(
        "INSERT INTO speaker_member_identity (user_id, notify) VALUES (%(u)s, %(notify)s) "
        "ON CONFLICT (user_id) DO UPDATE SET enabled = %(on)s, notify = %(notify)s, "
        "owner_tests = %(ticks)s::jsonb, updated_at = now(), "
        "trial_started_at = CASE WHEN %(on)s "
        "  THEN COALESCE(speaker_member_identity.trial_started_at, now()) "
        "  ELSE speaker_member_identity.trial_started_at END, "
        "live_since = CASE WHEN %(on)s THEN speaker_member_identity.live_since END, "
        "test_window = CASE WHEN %(on)s THEN speaker_member_identity.test_window END, "
        "test_window_until = CASE WHEN %(on)s THEN speaker_member_identity.test_window_until END",
        {"u": user_id, "on": enabled, "notify": notify, "ticks": json.dumps(ticks)},  # type: ignore[arg-type]
    )
    return get_member(user_id)


def restart_trial(user_id: str) -> MemberIdentity:
    # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
    config.get_metadata_store().execute(
        f"UPDATE speaker_member_identity SET {_RESTART} WHERE user_id = %s",  # noqa: S608 - fixed text
        (user_id,),
    )
    return get_member(user_id)


def go_live(user_id: str) -> MemberIdentity:
    """Start speaking this member's answers. Raises :class:`Blocked` with everything missing."""
    ms = config.get_metadata_store()
    with ms.transaction():
        # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
        ms.execute(
            "SELECT 1 FROM speaker_member_identity WHERE user_id = %s FOR UPDATE", (user_id,)
        )
        if blockers := member_blockers(get_member(user_id)):
            raise Blocked(blockers)
        # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
        ms.execute(
            "UPDATE speaker_member_identity SET live_since = COALESCE(live_since, now()), "
            "test_window = NULL, test_window_until = NULL, updated_at = now() WHERE user_id = %s",
            (user_id,),
        )
    return get_member(user_id)


def open_window(user_id: str, kind: str) -> MemberIdentity:
    m = get_member(user_id)
    blockers = live_window_blockers(m) if kind == "live" else _recording_blockers(m)
    if blockers:
        raise Blocked(blockers)
    minutes = LIVE_WINDOW_MIN if kind == "live" else RECORDING_WINDOW_MIN
    # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
    config.get_metadata_store().execute(
        "UPDATE speaker_member_identity SET test_window = %s, "
        "test_window_until = now() + make_interval(mins => %s), updated_at = now() "
        "WHERE user_id = %s",
        (kind, minutes, user_id),
    )
    return get_member(user_id)


def _recording_blockers(m: MemberIdentity) -> list[str]:
    return [] if m.enabled else ["not_enabled"]


# -- what a turn writes -------------------------------------------------------------------------


def record_report(
    enrolment: dict[str, datetime], tts_disk_cache: bool | None, *, ha_time: datetime
) -> None:
    """Keep what a corroborated claim reported: enrolment times of linked voiceprints and the
    speech-file setting. The latest report wins, so a wrong one cannot stay for good; a time after
    Home Assistant's own clock is no report."""
    ms = config.get_metadata_store()
    for voiceprint, last_on in enrolment.items():
        if last_on.tzinfo is None or last_on > ha_time:
            continue
        ms.execute(
            "INSERT INTO speaker_identity_voiceprint (voiceprint_entity, enrolment_last_on) "
            "SELECT %s, %s WHERE EXISTS "
            "(SELECT 1 FROM speaker_member_identity WHERE voiceprint_entity = %s) "
            "ON CONFLICT (voiceprint_entity) DO UPDATE SET "
            "enrolment_last_on = EXCLUDED.enrolment_last_on, reported_at = now()",
            (voiceprint, last_on, voiceprint),
        )
    ms.execute(
        "UPDATE speaker_identity_household SET last_tts_disk_cache = %s, updated_at = now() "
        "WHERE id = 1 AND last_tts_disk_cache IS DISTINCT FROM %s",
        (tts_disk_cache, tts_disk_cache),
    )


def wrong_person(user_id: str, *, live: bool) -> None:
    """The member says a recognised turn was not them: they stop being live and their trial has
    failed. When that turn was spoken aloud, the whole house goes back to trial mode at once."""
    ms = config.get_metadata_store()
    with ms.transaction():
        # SCOPE-EXEMPT: the member's own row, keyed by user_id only.
        ms.execute(
            "UPDATE speaker_member_identity SET trial_failed_at = now(), live_since = NULL, "
            "test_window = NULL, test_window_until = NULL, updated_at = now() WHERE user_id = %s",
            (user_id,),
        )
        if live:
            ms.execute(
                "UPDATE speaker_identity_household SET trial_mode = TRUE, updated_at = now() "
                "WHERE id = 1"
            )
