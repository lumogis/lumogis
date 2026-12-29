# ADR-343: A weekly line on what went online, read from the route record

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-14
**Decided by:** exploration (claude-opus-5-5); revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)

**Builds on:** [ADR 338](338-lum-878-chat-router-slice-1.md) (chat router: the route saved on each answer and one content-free `chat_route` audit row per request), [ADR 077](077-lum-189-notification-architecture.md) (typed notifications), [ADR 309](309-lum-1061-settings-structure.md) (Settings in five groups), [ADR 016](016-per-user-backup-export.md) (per-member export).

**Linear:** LUM-1038

## Context

The "Private by default" theme promises that, once a week, each member sees in plain words what went online, and the admin sees counts for the household without anyone's questions. Chat routing already records two things for each request: the route on the saved answer (with its chat), and an audit row with no text and no chat id. The weekly line has to read those records without adding a third, and must not claim more than they prove. The records cover chat requests only. Mail sending, feed fetches, update checks and reads by connected AI apps are outside them.

## Decision

The weekly line is computed on request from records Core already keeps. Nothing new is stored: the Monday notification is sent once a week by its hour gate alone, with no stored marker.

1. **The count** of a member's questions that went to an online model in a week (Monday to Sunday) comes from their `chat_route` audit rows whose path is online (`cloud`, later `cleaned`). These rows cover both chat surfaces, temporary chats and chats deleted since. The row is written when Lumogis starts sending the question, so a question the online model then failed to answer still counts; the page says so.
   - **The week** is in the member's saved notification time zone. Without one, the page uses the browser's time zone and the Monday notification uses UTC, and the page says so. The notification opens the page in the weeks it counted, so the two show the same numbers.
   - **The record has a start.** Weeks that begin before route recording was installed say from which day questions are counted, and the Monday notification is not sent for such a week.
2. **"Which chat"** comes from the member's own saved answers whose route is online, grouped by chat and read owner-keyed. A forked chat's copied answers are counted once, in the chat created first. One line covers the rest: questions not in a chat listed there, from other apps, temporary chats, chats deleted since, or questions asked again after an error (asking again removes the empty failed answer, while its record stays). Chat ids never enter the audit row.
3. **The sentence is about chat questions sent to online AI models**, never "nothing left your home". For example: "Last week none of your chat questions went to an online AI model", or "Last week 3 of your questions went to Claude (online)". "Your documents stayed at home" is **never** claimed: an online model with tools can look things up in Lumogis while it answers, and those look-ups are not recorded. Instead the page says what was sent with the questions (from the record), which of the models used can look things up while answering, that a connected AI app used Lumogis that week, and that a background task may use an online model. When one of these checks fails, the page says it could not check, rather than leaving the line out.
4. **Where it shows:**
   - Settings → Privacy and data → **What went online**: the member's own list, and for the admin, online counts per member and per model only.
   - A once-a-week line on the first chat screen of the week, whether the chat is new or one reopened, never in a temporary chat. Once closed or followed, it stays hidden on that device until the week ends, without asking Core again.
   - A Monday notification by browser push, on by default and switched off in notification settings, never ntfy. It goes to every browser the member turned push on for: it carries counts only, so it is not tied to the separate opt-in for email pushes. Every other notification with a changing text stays behind that opt-in unless it is named as counts-only on purpose. It says nothing about chat titles, models or times.
   - The member's page says that the admin sees how many of their questions went online and to which models, and that an admin can download a member's data.
5. **No retention change.** The page shows this week and last week only, states its window and promises no history.
6. **Admin Activity** leaves out where another member's chat answers were made (their `chat_route` rows); the admin sees the online counts on the household page instead. This narrows what the admin browses. It is not a barrier: an admin can still download a member's data, which holds these records, and the page and guide say so.

## Alternatives Considered

- **Put the chat id in the audit row:** it reverses ADR 338. The admin's household Activity reads every member's audit rows, so ids would sit where the admin browses, and they dangle after a chat is deleted.
- **A new table of online calls:** a second record of the same event, and one more thing to erase with an account.
- **Count from saved answers only:** it misses temporary chats, deleted chats and other apps, so it under-reports.
- **"This week nothing left your home":** the records cannot prove it.
- **Deliver through the weekly review routine:** each member has to approve it, it writes a file, and nothing in Web shows it.
- **Send the notification through ntfy:** a public ntfy server's topics are public, and its delivery goes through a third party.
- **Prune old route rows now:** it deletes evidence members may export, and no one owns a retention policy for the audit log yet.
- **A stored "sent this week" marker:** per-member keys that account erasure would have to find. With one Core process, the hour gate sends once a week; a Monday missed while Core was down is not sent later.

## Consequences

- **Easier:** members get a weekly answer to "did anything go online?", backed by records the router already writes. The count cannot drop when a chat is deleted. The record is already in "Download my data", and it is erased with the account through the same table list once account erasure ships.
- **Harder:** the wording is bound to what the records prove. Any wider claim ("nothing left your home") first needs per-call records of other outbound traffic, and of what an online model looks up while it answers.
- **Notification channels can now exclude a type.** A per-type list in the notification taxonomy keeps the weekly type off ntfy; the emit gate, the preference matrix and the preference update all read it, so a stored preference cannot re-enable it.
- **The service worker keeps a query string on one link.** The weekly notification's link is the only notification link that keeps its query, and only `week` (0 or 1) and a zone name of letters, digits and `_+-/`.
- **Future work must know:**
  - Every new chat surface or online model call made on a member's behalf must write a `chat_route` row, or the weekly count misses it.
  - The `cleaned` path counts as online, worded as cleaned text.
  - The JSON of the audit row is read in one place (`services/online_activity.py`). A change to its keys or to the audit storage moves that reader with it.
  - A new notification type with a changing text stays behind the email push opt-in unless it is added to the counts-only list on purpose.

## Revisit conditions

- Core starts recording other outbound traffic per member (for example, per-call egress records), or the tool look-ups of an online model. Then widen the sentence.
- The audit log gets a retention policy shorter than two weeks. Then the weekly view needs its own record.
- A connected AI app reports which model it used through the MCP surface. Then the connected-app line can name the model.
- Members report that the remainder line (questions not in a listed chat) is confusing or often large.

## Status history
- 2026-12-14: Draft created in exploration
- 2026-12-14: Revised during plan review, round 1. The "documents stayed at home" sentence is never claimed, because look-ups by an online model while it answers are not recorded. The notification is browser push only (the in-app channel has no surface yet) and is not tied to the email push opt-in. No stored once-a-week marker. A count is a question Lumogis started sending, failed attempts included. Weeks fall back to the browser's time zone on the page. The admin's household view holds online counts only, and the member is told what the admin sees.
- 2026-12-14: Revised during plan review, round 2. The remainder line also names questions asked again after an error. The notification opens the page in the weeks it counted. Weeks before route recording began are not claimed. The email opt-in stays the default for every notification with a changing text; only the counts-only weekly notification skips it.
- 2026-12-14: Finalised by verification — implementation confirmed the decision. Added from the implementation: the notification link keeps its week and zone through the service worker, and a forked chat's answers are counted once.

## Amendments

* **2026-12-23:** The admin's household view also holds, per member, how many of the online questions went with names and numbers hidden, and the member is told so.
* **2026-12-26:** Without a saved time zone the Monday notification goes by the server's `TZ` when it names a zone, else UTC, like quiet hours and the morning message ([ADR 433](433-lum-950-morning-message.md)).
