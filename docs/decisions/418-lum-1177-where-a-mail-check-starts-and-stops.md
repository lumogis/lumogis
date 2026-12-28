# ADR-418: Where a mail check starts, and what makes it stop

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning (claude-opus-5-6), plan review by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1177
**Amends:** ADR-177 (which mail a check may pass over), ADR-183 (a mail that can't be moved does not hold up Empty spam)

## Context
A mail check remembers the number of the last mail it read. That number became wrong when the mail server numbered the mailbox afresh, was taken as "none" when the database could not be read, and moved past mail that had not been saved or whose text had not been read. One mail that could not be moved held up Empty spam for good, and a server that stopped answering held up a mailbox until a restart.

## Decision
**Start**
- **A position that no longer belongs to the mailbox is replaced by the newest mail,** for every mailbox: another `UIDVALIDITY`, or a stored number at or above `UIDNEXT`.
- **Unknown is not "none".** When the position or the state of the import can't be read, the check is skipped.
- **An import is by sender and subject, also in a mailbox set to full messages.** Only the first check, which sets the starting point, goes that way for new mail too. From the next check on, new mail is read as full messages, and each check also takes a part of the import.

**Stop**
- **A check stops before a mail that could not be saved** and tries it again. A mail that the database refuses for what is in it is logged and passed over.
- **A check stops before a mail whose text can't be read,** unless a later mail could be read and a second try failed too. Then the trouble is that mail, and it is saved without text. Text is read in groups of 50.
- **Every connection for reading mail has a limit of 120 seconds without an answer,** also on TLS.
- **Empty spam passes over what can't be moved** and counts it. A failed move gets three tries; three given-up mails in a row end the job.

## Alternatives considered
- **Reading the whole inbox again after a renumbering:** not chosen; every old mail would come back as new.
- **Fetching the mail since the last check by date after a renumbering:** not chosen as more than a rare case needs; a clean-up over a date range reads such mail.
- **A stored count of tries for mail whose text can't be read:** not chosen; a mail server that is down would use up the tries.
- **Importing the chosen period as full messages:** not chosen; it needs a second import.

## Consequences
**Easier:** no mail is lost without a trace because of a short fault.
**Harder:** a fault that stays now holds the mailbox and shows on it, where mail was silently skipped before.
**Future work must know:**
- Mail that came between the last check and a renumbering is not picked up by itself.
- Three mails in a row whose text can't be read hold a mailbox on full messages.
- A notification goes out before the mail is saved, so a mail that is tried again can notify again.
- Mail of the imported period has sender and subject only. Mail that arrives after the first check has its text, attachments and document search, also while the import runs.

## Revisit conditions
- A mailbox is held by mail that can't be read, on a real mail provider.
- A server renumbers often enough that the skipped mail matters.

## Tracker linkage
- LUM-1177. Before: LUM-644, LUM-1144, LUM-1161.

## Testing retrospective
- Both kinds of mail check run through the real mail adapter against a stand-in for the mail server, and on a real Postgres. The time limit was tried on real local connections with TLS.
- Existing tests had stubbed the read of the position, which hid that an error counted as "new mailbox".

## Status history
- 2026-12-25: Finalised by verification.
- 2026-12-25: Revised after a trial on a test server.
