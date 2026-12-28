# ADR-335: Hold a suggested follow-up to edit it; the chat picker lists only usable models

**Status:** Finalised
**Created:** 2026-12-11
**Last updated:** 2026-12-11
**Decided by:** planning (claude-opus-5-5) after the maintainer's second iPhone check; revised in plan review (rounds 1 and 2)
**Finalised by:** verification 2026-12-11 (claude-opus-5-5)

**Amends:** [ADR 301](301-lum-1047-phone-polish-part-a.md) (the model chip's text), [ADR 227](227-lum-881-privacy-question-where-blocked.md) (reasons leave the picker; the hint stays), [ADR 303](303-lum-1041-chat-followups.md) (a hold edits, a tap still sends), [ADR 334](334-lum-1035-mobile-chat-ux.md) (what detaches the transcript from its latest message)

**Linear:** LUM-1047

## Context

On the maintainer's second iPhone check (2026-12-11) four things stood out:

- A tapped suggested follow-up sometimes went out of view behind the typing box.
- "Jump to latest" sat over the suggestions while the reader was already at the bottom.
- The model chip and picker read like a settings page. Names were "Local · Llama 3.2" or "Claude (subscription) · online", and switched-off models were listed with their reasons.
- The resting placeholder sat about 9 pt below the Send button after a few sends.

The maintainer kept "a tap sends" (ADR 303). He asked instead for a way to put a suggestion in the box to change it first.

## Decision

**Follow-ups.** A tap on a suggestion still sends it. Press and hold works with a touch, a pen or the primary mouse button: at 500 ms the suggestion *arms*, looks pressed and shows a pencil. Letting go puts its text in the typing box and sends nothing. If the box already has a draft, the text goes on a new line after it. The suggestions then go.

The release commits while the button is still on screen:
- A touch commits on its own release, with the browser's follow-up click suppressed, so nothing that slides under the finger is clicked.
- A mouse, or a pen that sends no touch events, commits on the click after its release.
- Keyboard activation always sends.

Focus moves to the box only after a mouse hold. On a phone, focusing the box would hide the tab bar, and iOS opens no keyboard without a tap of its own.

**Staying on the latest message.** The transcript stays pinned to its end while the reader is at the bottom. A touch detaches it only when one finger moves down at least 10 px from where it started, which means reading older messages. A tap's jitter, a resting finger, a finger moving toward the end, or a pinch never detaches it.

An upward scroll also detaches it, but only while a mouse or pen button is down on the transcript (a scrollbar drag), or within one second of that button's release or of a key pressed there. Any other upward move while pinned is the browser clamping the scroll position: the content shrank for a frame when the streamed answer was swapped for its saved copy. That move re-pins. ADR 334's "a finger scroll upward detaches" becomes these rules.

**The model picker.** The chat picker (a native select, kept) lists only models the member can use now. They are grouped as **On this computer**, **Subscription** and **Online**, with group headings only when two or more groups have models, and named by their label alone.

The chip shows the chosen model's name with a house (this computer) or cloud icon. Screen readers hear "Runs on this computer" or "Online".

With no usable model, the chip is a **No model available** link to Settings → AI models. Why a model is off is explained there, and in the privacy-mode hint under the typing box (ADR 227), which is unchanged.

A cloud model is in **Subscription** when its `config/models.yaml` entry says `subscription: true`. Core passes this to Lumogis Web as `ModelDescriptor.subscription`, which is display only: it never affects availability, privacy mode or routing. A local model stays in **On this computer** whatever the key says.

**The typing box.** The placeholder reads "Ask Lumogis"; its label and accessible name stay "Message". The text box's height is measured again whenever its padding can change without new text: when it goes between rest and open, and when its width changes (a phone turned sideways and back). At rest it is centred on the row of 44 px buttons.

## Alternatives Considered

- **Hide the suggestions while a draft exists** (the maintainer's first idea): replaced by the hold, which keeps both the quick tap and a way to edit.
- **An explicit reveal of the new question after a tap:** it lands no lower than the existing pin in the same frame, so it would be dead code. Whether the question still hides on WebKit is left to the iPhone check.
- **A shorter touch threshold, or detaching on any touch move** (the old rule): a resting finger detached the view and the suggestions arrived out of sight.
- **Re-pinning only within a time window of the last pin:** a real phone swaps the saved row after a network round trip, which can fall outside any short window.
- **Keeping disabled models in the picker with their reasons** (ADR 227's original choice): it made the picker a status page. Settings → AI models and the privacy hint explain them instead.
- **Guessing "Subscription" from a label such as "(subscription)":** it would build one household's naming habit into the product.
- **A keyboard or screen-reader path for hold-to-edit:** those members can type the text; a second binding on a button is undiscoverable.

## Consequences

- Easier: a suggestion can be changed before it is sent, and the picker reads as a choice rather than a list of problems. The chat stays on its latest message while suggestions arrive.
- Harder: the follow-up button has a small state machine (arm, cue, commit), and the pin has two kinds of input to tell apart.
- Known limits:
  - A scroll with no pointer, key, wheel or touch (assistive-technology scrolling, an extension) re-pins while the transcript is at the bottom, instead of detaching.
  - Sliding a finger off an armed suggestion does not cancel it.
  - iOS may list the hidden fallback option as a greyed row for a moment.
- ADR 227's privacy hint is now the only in-chat explanation of a blocked model; ADR 147's enforcement is unchanged.
- An "Auto" model choice goes above the groups as an ungrouped option and does not count toward the "two or more groups" heading rule.

## Revisit conditions

- If the iPhone check shows a tapped question still hidden behind the box, measure it on the device with Safari Web Inspector before changing the pin.
- If iOS Safari cancels a long press on the suggestion (its callout or text selection), revisit the 500 ms hold on iOS.
- If assistive-technology users report being pulled back to the end while reading, revisit the clamp rule in favour of a direct shrink signal.
- When Settings → AI models or task slots need the same groups, move the grouping rule out of the chat picker.

## Implementation notes (verified 2026-12-11)

- `FollowUps.tsx`: one `FollowUpItem` per suggestion with `useLongPress(…, { mouse: true })`. `useLongPress` arms a mouse only for `button === 0`.
  - `pointerdown` resets the hold.
  - `touchend` while held calls `preventDefault()` and commits once.
  - The click after a held mouse or desktop pen commits unless a touch already did; any other click while held is swallowed.
  - `pointercancel` clears the cue but keeps the hold, because iOS may cancel a long press and an edit sends nothing.
  - `contextmenu` is suppressed only after a touch or pen.
- `ChatPage.tsx`: `setComposerText` is the one composer-text setter (cancels an in-flight follow-up request, persists the draft). `onFollowUpEdit` appends after the trimmed draft with one newline, clears the suggestions, and focuses (caret at the end, next frame) only for a mouse.
- `useStickToBottom.ts`:
  - `TOUCH_DETACH_PX = 10`. `touchstart` records one finger's `clientY`; `touchend` and `touchcancel` clear it.
  - The scroll backstop detaches only while a non-touch `pointerdown` on the region is held, or within `HAND_INPUT_MS = 1000` of its release (`pointerup` or `pointercancel` on the window) or of a `keydown`. Otherwise it scrolls back to the end.
  - Verification traced the clamp. Content went from 1346 px to 1267 px for one frame, then to 1418 px, and the scroll event arrived 79 px up. Jump to latest appeared in 5 of 12 runs before the change and 0 of 12 after.
- `ModelChip.tsx`: `modelSection()` and `modelSections()` give the groups (enabled models only, server order within a group). The chat page's existing move-off effect still switches a chat off a model that became unusable; until it runs, the chip shows "Choose a model".
- `GET /api/v1/models`: `subscription = (yaml value is True) and not is_local`. A quoted `"true"` is false.
- `ChatComposer.tsx`: the height is measured in a layout effect on the text and the rest/open state, and by a `ResizeObserver` on the form, which acts on width changes only so the box's own growth cannot loop. At rest the box is 41 px against 44 px buttons (15 px root font), so it is `self-center` in its row.
- Browser tests cover what Chromium can show. On iOS, the hold, the callout, a tapped question on WebKit and the picker groups are checked on the maintainer's iPhone.

## Status history
- 2026-12-11: Decided in planning, revised in plan review rounds 1 and 2: the explicit reveal of a tapped question was dropped, the hold arms with a visible cue and commits on release, and touch commits on `touchend`.
- 2026-12-11: Finalised by verification. The implementation confirmed the decision and added two rules found by the browser tests, both recorded above: an upward move with no mouse, pen or key input re-pins, and the box is centred in its row at rest.
