# ADR-382: A calendar poll keeps stored events the same as the calendar (LUM-1132)

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** plan, its independent review, and the code and security reviews (LUM-1132)
**Relates:** [ADR 021](021-caldav-connector-credentials.md) (CalDAV credentials; this record closes its "v1 known limitation"), [ADR 013](013-per-user-file-index-and-ingest-attribution.md) (signal ids per member), [ADR 195](195-lum-633-poll-health-connect-phase.md) (poll health)

## Context

The calendar adapter read events through `event.vobject_instance`. `caldav` 2.0 stopped installing `vobject`, so on every image each event failed, was logged, and was skipped. Tests did not notice, because they passed a made-up event object to the adapter.

Behind that were more faults. All dates of a repeating event shared one id, and a stored signal is never written again, so only the first date was kept and a moved event kept its old time. Titles contained the library's debug text. A deleted event stayed. A failed connection looked healthy. Every poll ran the language model again for every event.

## Decision

* **Read with `icalendar`, expand with `recurring-ical-events`,** both named in `requirements-core.txt` with a floor. Repeating events are expanded one event at a time, so one bad date does not fail the calendar.
* **One `signals` row per occurrence.** The id is made from the member, the event's UID and, in a repeating event, the slot of the occurrence. The start time is not part of it, so a moved event, or a moved date of a repeating one, keeps its row. When a whole series is moved, its slots change and its rows are made anew.
* **A side table, `calendar_events`,** holds what `signals` has no column for (end, whole day, place, description) and what the next poll needs (a fingerprint and the object's address). It goes with the signal (`ON DELETE CASCADE`) and is part of a member's export.
* **Only a new or changed event runs the pipeline.** The fingerprint decides. A changed event is read by the model again, may notify again, and also refreshes a copy shared with the household.
* **An event is deleted only after a direct question.** An event missing from the list is asked for by its own address, and a changed date kept as a separate object at that one too. Only "not found", a cancelled date, or a series that no longer has the date removes it, together with its shared copy and vectors. Any other answer keeps it. The login is sent only to the server the calendars are on.
* **Repeat rules that could hang Core are refused.** The library steps through every date since the start, so one invitation with `FREQ=SECONDLY` or `INTERVAL=0` stopped a test run for good or used all its memory. Rules by the hour, minute or second, more than 24 times a day, a start before 1900 and repeated events longer than a year are counted as unreadable. Calendar apps do not make them.
* **Dates without a time, and times without a zone, are in the member's time zone.** That is the zone saved for the member, else the server's `TZ` when it names a zone other than UTC, else UTC (amended 2026-12-23).
* **Health is recorded** as for other sources, with one new code, `events_unreadable`. A calendar source is listed under Settings, Feeds and web pages, without **Remove**, because nothing in the app can add one yet.
* **Tests run the real `caldav` library** against a small server on localhost.

## Alternatives considered

* **Add `vobject` back:** rejected. It fixes only the first fault.
* **Let the server or `search(expand=True)` expand repeats:** rejected. One unreadable date fails the whole calendar.
* **Delete whatever is not in the list:** rejected in review. The library drops an object it cannot parse without saying so, and that event would be deleted.
* **Put the start time in the id:** rejected. A moved event would become a second event.

## Consequences

* The advice in ADR 021 to poll a calendar no more often than every 1,800 seconds is no longer needed for the model's sake.
* An object that is not iCalendar at all is not counted as unreadable, because the library hides it. Its stored event is kept.
* At most 100 occurrences are read per poll. A window longer than the default 24 hours in a very full calendar reads the soonest ones.
* Moving a whole series drops the copies of its dates that were shared with the household. They have to be shared again.
* An event that repeats every few hours is not stored; health says that some events could not be read.
* Events that are over stay as they were.
* Removing a source leaves its events, as for every other source.
* The dependency list for a packaged build has to be generated again before that build.

## Amendments

* **Changed by 436:** removing a calendar removes its events.
* **2026-12-23:** the only thing that saved a member's zone was the quiet-hours setting, so most members had none and their whole days were stored as UTC days. Now Lumogis Web saves the browser's zone when a signed-in member has none. It never replaces a saved zone, and saves nothing for a browser that reports UTC or for a member who has quiet hours set without a zone (those run in UTC, and a zone would move them). Without a saved zone the server falls back to `TZ` (see Decision). Events already stored as UTC days are corrected at the first poll after the zone is known; a corrected event counts as changed, so the model reads it again and it may notify again. The saved zone also sets the hour of the morning brief and of the Monday "what went online" notification, which therefore move from UTC to the member's local time.
* **2026-12-25 (LUM-1167):** events are summarised by their own background task, `calendar_enrichment`, on the local model only. Before, they went through `signal_enrichment`, which an admin may point at an online model for feeds and pages. If the default model `llama` itself is not on the household's machines, the event is stored without a summary and its importance counts as 0.
