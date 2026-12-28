# ADR-377: Mail from a hidden sender is kept and searchable, but shown nowhere else (LUM-824)

**Status:** Accepted
**Created:** 2026-12-22
**Last updated:** 2026-12-22
**Decided by:** Thomas: hidden mail is kept out of sight rather than not kept, and stays hidden when its mailbox is removed unless the user says otherwise (LUM-824)
**Relates:** [ADR 191](191-email-unsubscribe.md) (which introduced hiding), [ADR 211](211-lum-819-email-search.md) (email search)

## Context

Hiding a sender stopped ingestion: no `signals` row was written. The mail could never be found by search, and clearing the rule could not bring it back because the poll cursor had moved past it. Nothing in the app said so. A shop hidden for its newsletters may also send receipts, and those silently could not be found.

## Decision

Hiding stops **surfacing**, not ingestion.

* A message from a hidden sender is stored with `signals.sender_hidden = TRUE`, with its text and attachment list. It is not sent to the local model, raises no alert and is not embedded; its category comes from the rules only.
* **Email search returns it**, labelled. Every surface that shows or acts on mail leaves it out: the lanes, needs-you count and brief, digest, weekly review, attachment review, mailbox organizing and the clean-up pass. It also does not make its sender a known contact for the first-contact check.
* **Clearing the rule brings the mail back**, with its original date, in the same transaction that removes the rule. A message being saved at that moment is included: saving it locks the rule.
* **Removing the mailbox keeps its hidden mail hidden.** The mail of a removed mailbox was already kept, and the user has not asked to see this part of it. The remove dialog asks what to do with it, with "Keep it hidden" selected; `DELETE /sources/{id}` keeps it hidden unless called with `show_hidden_mail=true`. A sync still running when the mailbox is removed stops at the next message, because the hide rules are gone; the message it is saving at that moment stays hidden.
* **It can still be brought back later.** The hide rules go with the mailbox, so nothing is left to clear. The email settings page lists removed mailboxes that still have hidden mail, each with **Show again** (`GET /api/v1/email/hidden-mail`, `POST /api/v1/email/hidden-mail/show`). With no mailbox left, the Email page still offers search.
* Marking one hidden message needs-you or snoozing it un-hides that message only. Otherwise the request would be swallowed without a word.
* The app says all this before a sender is hidden, on each hidden sender and when hiding stops.

## Alternatives considered

* **Keep not storing it, and only say so:** nothing the user asked not to see is stored, but receipts stay unfindable and hiding cannot be undone.
* **Show all hidden mail when its mailbox is removed:** nothing extra to build, but mail the user hid would flood the lists and the digest because of an unrelated action.
* **A read-time join on `email_sender_rule` instead of a stored mark:** no column, but hiding would also remove mail that arrived before the rule, and one message could not be shown on its own.

## Consequences

* Connecting the same mailbox again makes a new mailbox without the old hide rules; its senders have to be hidden again.
* Lumogis now stores mail the user asked not to see. It is in backups and in the user's export like other mail.
* **Any new query that surfaces rows from `signals` must add `NOT sender_hidden`.** `tests/test_hidden_sender_mail_live.py` asks each existing surface against a real database; add new ones there.
* Mail hidden before migration 110 was never stored and does not come back by itself.
* A shared copy of a hidden message is an ordinary shared message: sharing it was an explicit act.

## Amendments

* **2026-12-23:** Address suggestions in the composer leave hidden mail out too; the sender rules alone are not enough, because they go with a removed mailbox. A test now lists every read of `signals` that may see hidden mail, and fails for a new one without `NOT sender_hidden`.
* **2026-12-23:** In a full-messages mailbox the body of a hidden message is no longer put into document search (before, it was embedded and read by the entity model, against the decision above). Bringing the mail back does not add it to document search: email search, which this record promises, finds it throughout. Bodies indexed before the sender was hidden, or before this change, stay.
