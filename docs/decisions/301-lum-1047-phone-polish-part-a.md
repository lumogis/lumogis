# ADR-301: Phone and desktop polish part A — app shell on iPhone, rich Copy, on-device read aloud, per-member answer ratings
**Status:** Finalised
**Created:** 2026-12-01
**Last updated:** 2026-12-01 (finalised by verification)
**Decided by:** claude-opus-5-5 (exploration (LUM-1047)); revised in plan review (round 1) and R2; finalised by verification
**Linear:** LUM-1047
**Builds on:** ADR 279 (Lumogis Web design system, LUM-993), ADR 298 (chat tools, LUM-1014), ADR 181 (explicit feedback, deliberately not used)

## Context

LUM-1047 (part A of LUM-1035, Thomas 2026-11-29) makes Lumogis Web feel like an app on a phone and calms the chat screen. Four parts of the work need architectural choices beyond styling:

1. **iPhone Safari.** Lumogis zooms on 15 px text boxes, bounces as a whole page, and shifts the layout when the keyboard opens. iOS ignores `interactive-widget=resizes-content` (WebKit 259770) and only partly honours `overscroll-behavior` (WebKit 244232, 275947).
2. **Copy.** Copy must keep formatting (`text/html` + Markdown `text/plain`), but a rich clipboard can carry raw HTML from a model answer into the next email.
3. **Read aloud.** Read aloud must stay on the device, but `speechSynthesis` may pick a cloud voice (Chrome's Google voices, Edge "Online (Natural)", `localService: false`) when no voice is set.
4. **Thumbs.** Thumbs up/down must be saved per member, changeable and removable, and counted per model for admins. An explicit-feedback log already exists (`feedback_log`, `record_explicit`, ADR 181), but it is append-only, has no FK, and fires the relevance and graph hooks.

## Decision

1. **App shell:**
   - `.lumogis-shell` is `position: fixed; inset: 0`, and its height is `var(--lumogis-app-h, 100dvh)`.
   - `html, body` get `overscroll-behavior: none`, and scrolling areas get `overscroll-behavior-y: contain`.
   - Text boxes (`input, textarea, select`) use `font-size: max(16px, 1em)` under `(pointer: coarse), (max-width: 719px)`, never only on `:focus`.
   - `touch-action: manipulation` and a transparent tap highlight apply everywhere. `user-select: none` and `-webkit-touch-callout: none` apply to chrome only, never to message text.
   - A `useVisualViewportHeight` hook in `AppShell` runs only on coarse pointers with `visualViewport`, and not while pinch-zoomed. It sets `--lumogis-app-h` from `visualViewport.height` and `--lumogis-app-top` from `visualViewport.offsetTop` (the shell's `top`), and resets a non-zero window scroll, so the composer sits on the keyboard in iPhone Safari even when iOS pans the visual viewport.
   - The viewport meta keeps pinch-zoom: no `maximum-scale`, no `user-scalable=no`.
2. **Model chip:** the native `<select>` stays (LUM-993 Decision 9). A small visible "Local · Llama 3.2" label sits under a transparent 16 px select, so tapping it never zooms.
3. **Copy:** the `text/html` flavour is serialised from the answer's **React-rendered DOM** (`AnswerText`, which never creates HTML from text). Controls and attributes are stripped and paste-critical styles are inlined. `text/plain` is the stored Markdown. Both go into one `ClipboardItem` built synchronously in the click handler. The fallback is `writeText(markdown)`, and a failure is shown, never swallowed. No second Markdown→HTML renderer, and no DOMPurify.
4. **Read aloud:** `speechSynthesis` with `utterance.voice` **always pinned** to a voice whose `localService === true`. The button is hidden when no such voice exists. Text is split into sentence-sized chunks, and code blocks are not read.
5. **Ratings:** a per-member table `web_message_ratings(message_id → web_messages ON DELETE CASCADE, user_id, rating ±1, timestamps, PK(message_id, user_id))` (migration 095).
   - `PUT` and `DELETE /api/v1/conversations/{cid}/messages/{mid}/rating` set and remove a rating, behind the conversation routes' owner check (404 otherwise).
   - Admins get counts only, never text or members, from `GET /api/v1/admin/answer-ratings`, grouped by `web_messages.model`.
   - Ratings fire no events, so there is no relevance-learning or graph effect.
   - A fork starts unrated: `fork_conversation` copies messages under new ids and no ratings.
   - The admin card says plainly that counts are per model across every member, and that in a small household a model one person uses shows that person's ratings.
   - `feedback_log` is not used for chat answers.
6. **Message time:** `formatMessageTime` on `Intl.DateTimeFormat`, 24-hour: "18:03" today, "Tue 18:03" within six calendar days, "24 Nov, 18:03" older, and the year added for another year. Month and weekday names are `en-GB`, the house format of `formatDateTime` (LUM-993), which the other-year shape and the full `title` reuse. Names and model captions leave the message.

## Alternatives Considered

- **CSS only:** leaves the iPhone bounce and keyboard shift.
- **A scroll-lock library:** a new dependency that fights inner scrollers.
- **`user-scalable=no`:** breaks WCAG 1.4.4.
- **A custom model list:** reverses LUM-993 Decision 9; part B's sheet work can revisit it.
- **`marked.parse` + DOMPurify:** lets model-supplied raw HTML onto the clipboard and adds a dependency.
- **`renderToStaticMarkup`:** ships `react-dom/server` to the browser for a case that does not occur.
- **`execCommand`:** deprecated.
- **A server-side TTS sidecar:** a new Docker service and an outbound model pull.
- **The browser default voice:** may be a cloud voice.
- **Reusing `feedback_log`:** no undo, no cascade on purge, and it fires learning hooks.
- **Rating columns on `web_messages`:** assume rater = owner, which breaks if whole transcripts are shared (LUM-594).
- **Relative times:** Thomas wants clock times.

## Consequences

- **Easier:**
  - The phone shell is one fixed, measured box, and later pages (part B, LUM-1048) inherit it.
  - Copy, read aloud and ratings add no dependency, service or outbound contact.
  - Forgetting a chat removes its ratings through the FK.
  - LUM-878 ("Auto") can read ratings directly as an advisory hint.
- **Harder:**
  - Anything that relied on the document scrolling (`window.scrollY`, `scrollIntoView` on `body`) must use `#lumogis-main` or the chat's scroll region instead.
  - Portaled sheets must keep positioning against the viewport.
- **Must know:**
  - Icon buttons keep the existing accessible names (`Copy`, `Regenerate`, `Retry`, `Edit`, `Continue`, `Fork from here`, `Chats`, `Start a new chat`). Actions that move into "…" (Export into the top bar's "Chat options"; Fork and the model name into the answer's "More actions") need a deliberate spec edit that opens the menu first. Edit stays on the question's own row.
  - The admin counts card lives on Health and backups until LUM-1045's AI models page takes it over.
  - Real-phone feel, iOS voice locality and the iOS 26 viewport behaviour are manual proofs on Thomas's iPhone, not CI checks.
- **Export:** the new table is added to `user_export` (after `web_messages`) and `db_default_user_remap`.

## Revisit conditions

- WebKit ships `interactive-widget=resizes-content` (bug 259770 closed): drop the `visualViewport` hook and rely on the meta.
- WebKit makes `overscroll-behavior: none` stop the bounce on non-scrolling pages (bug 244232 fixed): consider dropping `position: fixed` on the shell.
- The iPhone check shows iOS reporting no `localService` voices: decide between hiding read aloud on iOS and a server-side TTS (Later in LUM-166).
- LUM-594 shares whole transcripts with other members: add a visibility check to the rating routes (the table already supports non-owner raters).
- A future answer renderer emits raw HTML or images: re-check the clipboard serialiser's stripping before shipping it.
- LUM-1045 builds the AI models page: move the per-model counts card there.

## Implementation notes (verified 2026-12-01)

- Migration **095** `web_message_ratings`; the rating service functions live in `services/conversations.py` beside `set_pinned` (they reuse `_lock_own_chat`, `_is_live_answer` and `_effective_status`, and the file is already on the `web_messages` reader allowlist); routes in `routes/api_v1/conversations.py`; admin counts in `routes/admin_answer_ratings.py`.
- The one-row phone composer applies to a composer **content box of 312–559 px**, not 340–559 px as planned. A 390 px phone's content box is about 340–347 px, so 340 px flipped the temporary chat to two rows; 312 px is the width at which all five controls fit with the text box at its 120 px floor (`ChatComposer.tsx` header). Below 312 px (a 320 px screen, page zoom) the composer keeps two rows.
- Answer headings render as bold paragraphs (`AnswerText`), so the rich Copy pastes them as `<p><strong>…</strong></p>`, exactly as they look on screen.
- Send and Stop keep the focus in the text box on press (`onMouseDown` → `preventDefault`). On a touch screen the tab bar hides while a text box has focus, so a press that moved focus to the button brought the bar back, moved the composer by 60 px and lost the tap (Chromium/Android).
- The per-user import sets `user_id` to the new member on every kept rating row, so an archive row without `user_id` cannot insert as `'default'` and break the owner invariant (verification fix).

## Status history
- 2026-12-01: Draft created in exploration (headless, claude-opus-5-5)
- 2026-12-01: Revised during plan review (round 1). Decision 1 now follows `visualViewport.offsetTop` as well as its height (critique D1-2). "Must know" is corrected: Edit was never on answers (D2-3). Added: a fork starts unrated (D2-2), and the admin card's wording on small households (D5-1). No decision was reversed.
- 2026-12-01: Revised during plan review (round 2). Decision 6 now pins month and weekday names to `en-GB`, the house format, instead of the browser locale (critique R2-11): the UI is English, and documents and admin already print "17 Nov 2026". Days are counted as calendar days. No other decision changed.
- 2026-12-01: Finalised by verification — implementation confirmed the decision (implementation notes above). Delivered in four passes; Pass 0 (iPhone probe) stays Thomas's manual closure check.
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-11: Amended by [ADR 334](334-lum-1035-mobile-chat-ux.md): on a phone the composer is one row at rest and two rows while open, the one-row range starts at a 264 px content box, and the model chip is no longer capped at 96 px.
- 2026-12-11: Amended by [ADR 335](335-lum-1047-follow-up-hold-and-model-picker.md): the model chip shows the model's name with a house or cloud icon (no "Local ·" / "· online"), and the picker lists only usable models, grouped.
