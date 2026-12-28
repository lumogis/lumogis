# ADR-417: Lumogis sends a mail to the addresses the person saw, and to each only once

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning (claude-opus-5-6), plan review by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1177
**Amends:** ADR-202 (the draft of a partly sent mail goes only to those who did not get it)

## Context
Replies went to the sender's address even when the mail named another one for replies. When a mail server refused one of several addresses, Retry sent the mail again to everybody. Going back from the send card deleted the attached files.

## Decision
- **A reply goes to `Reply-To` when there is one.** It is read when the mail arrives and stored in `signals.reply_to` (migration 125). The composer says so when it differs from the sender. Reply, Reply all, the saved draft and the "not emailed before" notice use the same address.
- **An address must read as exactly one address, the same one, in a finished header.** Encoded words, separators and brackets are refused. The check runs when an address comes in and again on the finished message. A `Reply-To` that fails counts as none.
- **Partly refused is a result of its own** (`partly_refused`). There is nothing to retry: the card offers only Close, and Save to Drafts on the Approvals page addresses those who did not get the mail. A missing Bcc address stays in Bcc. When the log of sent mails has no entry, the draft goes only to the refused addresses the error names, and Lumogis does not say who got the mail.
- **A mail the server took is never reported as failed.** When its log entry can't be written, the send still counts, so nobody is offered a Retry that would send it again.
- **No answer is not a failure.** This holds for both ways an answer can be lost: between the browser and Lumogis, and between Lumogis and the mail server (the line drops or times out while the message is being sent, `no_answer`). The card says that the mail may have been sent. A mail server that gave no answer reads "Couldn't confirm" under Approvals. A line that drops before the text was sent is taken the same way, which is too careful but harmless.
- **Cancelling an unsent mail releases its files.** The same files can be sent with the next try; the hourly clean-up takes them after 24 hours.
- **In a batch of unsubscribe requests a refused address or a request without an answer is passed over,** and its sender stays listed. Any other error still ends the batch.

## Alternatives considered
- **Reading `Reply-To` from the mailbox at reply time:** not chosen; it fails for a mail that was filed, and the page could not show the address beforehand.
- **Correcting a refused address inside the composer:** not chosen; more states for a rare case that the draft covers.
- **Asking the server what became of a send whose answer was lost:** not chosen for now; the hint is enough for a rare case.

## Consequences
**Easier:** what the confirm card names is what gets the mail.
**Harder:** an address with a comma, a quote or a bracket in its first part, allowed by the mail standard and hardly ever used, can't be written to.
**Future work must know:**
- Whoever needs the address for an answer uses `_reply_addresses` (server) or `replyAddress` (web), never `from_addr`. `from_addr` stays the sender for rules, labels and hiding.
- Mail that arrived before migration 125 is answered to its sender.
- A draft for the missing addresses of a reply is a new mail and loses the thread.
- The log of sent mails can be missing for a sent mail. That address then counts as not emailed before, and a bounce is not tied to the mail. A send that was cut off midway, or that the mail server did not answer, and has no entry reads "Couldn't confirm", not "Not sent".
- The error text is cut at 1,000 characters. With very many refused addresses and no log entry, the draft could miss the last ones.

## Revisit conditions
- People report that Retry after a lost answer sent a mail twice.

## Tracker linkage
- LUM-1177. Before: LUM-793, LUM-705, LUM-695.

## Testing retrospective
- Handler, route and web tests, and the draft and the files also on a real Postgres. The header check was tried with hand-made and random addresses.
- Not tried against a real mail provider.

## Status history
- 2026-12-25: Finalised by verification.
- 2026-12-25: Revised after a second code review: a missing log entry no longer fails a sent mail.
- 2026-12-25: Revised: a mail server that gives no answer is not a failed send.
