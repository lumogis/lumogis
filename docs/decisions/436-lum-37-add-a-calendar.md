# ADR-436: Members add calendars in the app, by private link or by login

**Status:** Finalised
**Created:** 2026-12-26
**Last updated:** 2026-12-26
**Decided by:** the owner approved adding a calendar in the app (25 December 2026); design by planning (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Finalised by:** verification 2026-12-26 (claude-opus-5-6)
**Linear:** LUM-37
**Related:** [ADR 382](382-lum-1132-calendar-events.md) (calendar events; this record changes what removing a calendar does), [ADR 021](021-caldav-connector-credentials.md) (the older single login)

## Context

Lumogis could read CalDAV calendars, but a calendar could only be added with an SQL statement. Nothing about a member's day could therefore name their appointments. Google, where many families keep their calendar, refuses a login with a password for calendars.

## Decision

**A private link or a login.** Google, Proton and Outlook offer a private link to the whole calendar as a file. iCloud, Nextcloud, Fastmail and others take a CalDAV login. Settings, Calendar offers both. Lumogis only reads.

**One source per calendar, with its own encrypted credential.** The connector `calendar` has one row per calendar. There is no household or system login for it: a member's page must not show the calendar of another login. Rows added by SQL keep the older single `caldav` login until the member changes them.

**The link is treated as a password.** Whoever has it reads the calendar. It is not in `sources`, in logs or in any answer. `sources.url` holds the host and a short hash.

**Nothing is saved before a check has worked.** The check shows the next appointments. Adding reads the calendar again on the server.

**A new link or password goes on the same calendar.** "Change link or login" keeps the row, its past appointments and what is shared from it. Removing and adding again would lose them, because only the coming day is read anew.

**Removing a calendar removes its appointments,** with their shared copies. ADR 382 kept them, when the app had no way to add a calendar. A calendar added by mistake must be able to go completely.

**An appointment belongs to the calendar that brought it first.** The same invitation in two calendars is stored once and read by the model once. Another calendar takes it over when the first is gone, paused or broken for good.

**A calendar file is text from strangers.** Anyone can send an invitation. Time zone definitions are bounded and must change yearly, expanding repeats gets 20 seconds in one read, a file 10 MB, all requests of one login 60 seconds. An event is removed only after a complete, readable file or the calendar server says that it is gone.

## Alternatives considered

- **Signing in with Google:** every household would have to register its own app with Google.
- **Only logins:** no Google calendar.
- **Only through Home Assistant:** needs a Home Assistant, and its calendars belong to the household, not to one member.
- **An edit form that shows the stored login:** a stored secret is never shown again; a new one replaces it.
- **One table column for ownership:** the source is already on the stored signal.

## Consequences

- Services update a private link at their own pace, some only every few hours.
- Events that share an identifier in a link file get identifiers of their own. When such a group changes between one event and several, an appointment is stored anew and has to be shared again.
- `X-WR-TIMEZONE` is not used: times without a zone are read in the member's zone.
- An appointment cancelled at the moment a calendar changes from a link to a login can stay for a day.
- A login server that only sends compressed answers can't be read.
- Installs that enforce the outbound ceiling have to allow the calendar's host.

## Revisit conditions

- A provider that members use offers neither a private link nor a CalDAV login.
- Members want to write to their calendar, or one calendar for the whole household.

## Testing retrospective

Both readers ran against real servers on localhost, and the ownership rules against a real Postgres. Reviews with invented hostile files found four ways to keep Core busy for minutes with a small file; each is now a test with a time limit. No real Google, iCloud, Proton, Outlook, Nextcloud or Fastmail calendar was tried here. That is a test at home.

## Status history

- 2026-12-26: Written and finalised by verification
- 2026-12-26: Amended after ChatGPT's review of the plan. On removal, coming appointments that another calendar of the member holds too go to that calendar with their shared copies; it is asked for at most 20 seconds. The check says when a calendar on the internet is read over plain http; it is not refused.
