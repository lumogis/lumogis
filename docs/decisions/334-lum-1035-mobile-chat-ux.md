# ADR-334: The chat typing box on a phone rests small and opens up while you type

**Status:** Finalised
**Created:** 2026-12-10
**Last updated:** 2026-12-11
**Decided by:** exploration (claude-opus-5-5) after the maintainer's iPhone check; revised in plan review (round 1)
**Finalised by:** verification 2026-12-11 (claude-opus-5-5)

**Amends:** [ADR 301](301-lum-1047-phone-polish-part-a.md) ("one row on a phone" becomes "one row at rest, two rows while open")

**Linear:** LUM-1047, LUM-1035

## Context

Lumogis Web's phone chat (LUM-1047, ADR 301) put the whole typing box in one row: "+", the text, the model chip, the microphone and Send. To fit a phone, the model chip was capped at 96 px, so "Local · Llama 3.2" always showed as "Local · …". The box looked the same whether or not you were typing. On the maintainer's iPhone check (2026-12-10), next to the Claude iOS app, three things stood out. The idle box shows more than it needs to. The model name can't be read while typing. And when the keyboard opens, the latest message slides under the typing box. The last one happens because the transcript re-pinned itself to the bottom only when its content grew, not when the visible area shrank. iPhone Safari does not resize the page for the keyboard (it ignores `interactive-widget=resizes-content`), so Lumogis resizes the app shell itself, and the transcript must follow that resize.

## Decision

On a phone, the typing box has two states. **At rest** it is one slim row: "+", the text field, and the microphone or Send. The model chip is visually hidden but stays reachable by keyboard and screen reader; reaching it opens the box. **While it is open** it has two rows: the text across the full width, and below it "+", the model chip with its full name, the microphone and Send. Focus on the text field or the model picker opens it; a tap on "+", the microphone or Send does not, so the button does not move under the finger. It stays open while focus is anywhere inside it, or while it holds text or attachments, and it closes 350 ms after focus leaves, together with the tab bar's return, so a tap elsewhere is not lost to the layout change. A model error keeps it open. A typing box with nothing for the second row (a document chat with one model) stays at rest. Desktop is unchanged.

The transcript stays pinned to its latest message whenever the reader was at the bottom and the transcript's visible height changes: when the keyboard opens, the tab bar steps aside, or the typing box grows. A finger scroll upward still detaches it, as before.

On a phone, an empty chat shows the typing box at the bottom, where it will be once the chat has messages, with the heading and suggestions above it; desktop keeps the empty chat centred. The empty and the busy chat share one typing box, so the first message keeps the focus (and the phone keyboard) in place. Smaller pieces: an empty library is one line with two links, "Jump to latest" is a round arrow button, and on touch screens the focused box shows a darker border instead of a glow (a text field counts as focus-visible even when tapped, so the input type is the only reliable signal).

## Alternatives Considered

- One row with the model as an icon: hides the model name, which should be readable while typing.
- The model in the top bar or a menu (as ChatGPT does): loses the local or online cue at the moment you send.
- A keyboard-only listener on the visual viewport: misses the tab bar and the typing box growing.
- Replacing the scroll hook with a library: too much change for one missing size check.
- `:focus-visible` for the touch focus indicator: a text field matches it on a tap too, so it cannot tell a tap from a Tab.
- A JavaScript media-query hook to reorder the empty chat on a phone: a resize-driven re-render of the composer for a visual change; CSS order keeps one DOM and one focus order.

## Consequences

- Easier: the idle chat is calmer. The model name is readable while typing, and the conversation stays in view on every browser, because the pinning follows the layout rather than keyboard events.
- Harder: the typing box has one more state to test at phone size, on top of the configurations ADR 301 lists (no voice, temporary chat, streaming, document chat, 320 px).
- Amends ADR 301 (LUM-1047): "one row on a phone" becomes "one row at rest, two rows while typing".
- Future work on the composer (an Auto model choice, more buttons) uses the second row, which has room.
- `form[data-state]` (`rest` / `open`) is a stable hook for later composer work. `showModelAtRest` is the only way to force the open state; a future control that must stay visible at rest uses it rather than a second mechanism.
- Anything that must sit next to the composer goes into one of `ChatHome`'s slots, never into a second tree beside it, or the first send remounts the composer again.
- A future "question to the top on send" must stop the transcript's re-pin for that turn: the pinning now reacts to the transcript's own size.

## Revisit conditions

- If iPhone Safari starts honouring `interactive-widget=resizes-content` (WebKit bug 259770), review whether the app-shell resize hook is still needed. The pinning rule stays.
- If the maintainer's iPhone check shows the native model picker collapsing the box (focus leaving the form), switch the expanded state from focus to an explicit open state.
- If phones show lost taps or a misplaced caret when the box opens or closes, revisit the one-frame open and 350 ms close delays together with the tab bar's delay.
- If a native wrapper is adopted (LUM-280), revisit the keyboard accessory bar and the two-state layout together.
- If the shell's 720 px phone boundary changes, change `ChatHome`'s `max-[720px]:` classes with it.

## Implementation notes (verified 2026-12-11)

- `ChatComposer` (`src/components/ChatComposer.tsx`): the form carries `data-state="rest" | "open"`. The open rule is `hasSecondRow && (focusOpen || hasContent || showModelAtRest)`, where `hasSecondRow` means there is a "+" or a model chip. Focus on the textarea or the `<select>` opens it one animation frame later, and only if focus is still on one of them; focus on a button never opens it. A blur that leaves the form schedules the close after `REST_DELAY_MS = 350`; any focus inside the form cancels it, and the deferred `document.activeElement` check covers iOS, where `relatedTarget` is often null when the picker takes focus. One pending timer at a time, cancelled on unmount; becoming `disabled` resets the focus state.
- The rest row needs a **264 px** composer content box (three 44 px controls, the 120 px text floor and three 3.75 px gaps), down from ADR 301's 312 px, so a 320 px screen gets the one-row rest state too. Below 264 px the rest state is two rows. At 560 px and up the composer is always two rows with the chip shown.
- At rest the chip cell is `sr-only` (not removed), so it stays in the tab order and the accessibility tree; an absolutely positioned child is not a grid item, so its area name creates no track. The 96 px chip cap (from ADR 301) is gone, and `ModelChip` shows its error sentence and "Loading models…" as visible text, since the chip is only shown when there is room.
- The focus glow is `pointer-fine:focus-within:ring-3`; the darker `focus-within:border-ring` border is the focus indicator on every pointer.
- `useStickToBottom` observes the scroll element as well as its content. A shrink only moves `scrollTop` towards the end, so it re-pins while attached and never detaches.
- `ChatHome` renders in both states with fixed slots (`empty`, `above`, `composer`, `after`, `footer`, `below`); `data-testid="chat-home"` is present only while empty. The phone layout is `max-[720px]:` (`@media (width < 720px)`), the complement of the shell's `@container shell (min-width: 720px)`; the shell is fixed to the viewport, so both agree. The composer block is `sticky` at the bottom of the empty column, so it stays on screen when a short viewport scrolls.
- The empty-library line reads "No documents yet." with **Upload a file** and **Add a feed** (shortened from "Add a feed or web page" to fit one row at 390 px), at every width.
- Verification fix: the shell's secure-address notice let its long `https` link overflow a 390 px screen by about 69 px; the link now breaks anywhere (`overflow-wrap: anywhere`).
- Real iOS behaviour (the keyboard, the native picker's focus, VoiceOver reaching the hidden chip) is a manual proof on the maintainer's iPhone; the browser tests prove Chromium layout facts only.

## Status history
- 2026-12-10: Draft created in exploration
- 2026-12-10: Revised during plan review (round 1). The Decision now records what opens and closes the box (text field or model picker opens it, buttons do not; it closes 350 ms after focus leaves), that the chip stays reachable at rest, that a box with no second-row control stays at rest, the shared typing box for the empty and busy chat, and the smaller changes (library line, round Jump to latest, border instead of glow on touch). No earlier decision was reversed.
- 2026-12-11: Finalised by verification — implementation confirmed the decision (implementation notes above).
- 2026-12-11: Amended by [ADR 335](335-lum-1047-follow-up-hold-and-model-picker.md): a touch detaches the transcript only on a 10 px one-finger drag toward older messages, and an upward scroll with no mouse, pen or key input re-pins (a clamp, not the reader).
