# ADR-330: The notes grid waits for this device's notes; the audit tools need Python 3.11

**Status:** Finalised
**Created:** 2026-12-09
**Last updated:** 2026-12-09
**Decided by:** exploration (claude-opus-5-5), confirmed by planning, plan review and implementation
**Finalised by:** verification 2026-12-09 (claude-opus-5-5)

**Linear:** LUM-1076

## Context

CI on `dev` was red for two reasons.

The audit tools' own hashed lock pinned `filelock` 4.2.10, which has 30 published advisories. It was compiled for Python 3.10 and later. No `filelock` release that installs on Python 3.10 is free of advisories: 4.1.0 has 44, and every fixed release needs Python 3.11. The compile command in the lock's header also keeps existing pins, so running it again changed nothing.

A notes page test failed at random. The notes grid draws from two loads: the server's list, and the notes kept on this device (unsent words, held in the browser's local database). It showed server cards as soon as the server's page arrived. When the device read was slower, the grid briefly showed the server's text where the member had an unsent edit. That contradicts the rule that the device copy of unsent words wins ([ADR 326](326-lum-977-notes-page-device-first-editor.md)). The test asserted on that first paint.

## Decision

The notes grid shows no note cards until this device's notes have been read, whether the read succeeds or fails. It then draws server and device notes merged, so a note with an unsent edit never shows the server's text first. The tools behind the dependency audit and bandit are locked for Python 3.11 and later, the oldest Python with an advisory-free `filelock`. Their installers refuse older Python with a clear message. Single packages in that lock are moved with `--upgrade-package`, because a plain recompile keeps existing pins.

## Alternatives Considered

- **Keep Python 3.10 in the lock and upgrade `filelock` only for 3.11+:** CI turns green, but the local audit stays red on 3.10 hosts with no possible fix.
- **Lock for Python 3.12, the project's own floor:** it gains nothing for this lock and drops Python 3.11 hosts from the optional doctor security check.
- **Refresh every package in the lock:** this belongs to the quarterly review, not a CI fix.
- **Change only the test to wait for the merged card:** the test turns green, but the flash of the server's text stays in the product.
- **Retry the flaky test:** it hides both the race and the flash.

## Consequences

- Notes cards appear one local database read later than the server list alone would allow, normally a few milliseconds. A failed device read never holds the grid back.
- A unit test with a deliberately slow device read guards the first paint.
- The audit tools and the doctor security check no longer install on Python 3.10. They say so instead of failing inside pip.
- Future lock bumps must name the packages they move (`-P <package>`) or use `--upgrade` deliberately.

## Implementation notes

- `NotesGrid` takes a required `deviceLoaded` prop. While it is false the grid draws no card, no **Load more** button and no empty state; it shows the empty "still loading" grid. The notes page passes `useDeviceNotes().loaded` to the list grid and the search grid. A failed server list shows its error page only once the device read has landed, so the page does not flash an error before this device's unsent notes appear. Any other surface that merges server notes with device rows must wait on the same flag.
- `scripts/ensure_audit_venv.sh` is the one installer of the audit tools' venv, used by `scripts/audit_local.sh` (`.venv-audit`, only when `pip-audit` is not on `PATH`), `make bandit-check` and the doctor's security check (both `.venv-bandit-check`). It reuses a venv only when both tools are present and a stamp holds the lock's sha256; otherwise it checks the interpreter (`PYTHON`, default `python3`) and rebuilds. Exit code 3 means the Python is too old or missing; the doctor turns it into a `bandit` warn row (an error with `LUMOGIS_DOCTOR_SECURITY_STRICT=1`).
- The lock was recompiled with `--python-version 3.11 -P filelock`: `filelock` 4.4.1, and `platformdirs` 4.14.5 and `stevedore` 5.9.1 lost their Python 3.10 branches. Nothing else moved, and a second compile without `-P` changes nothing.
- The ChatPage test "no request after a Continue turn" now waits for the **Continue** button, which can appear one render after the cut-off badge.
- The note editor's `online` unsubscribe skips `removeEventListener` when `window` is gone. An unmount close can settle after a test's jsdom is torn down, and the resulting error made a fully green Vitest run exit non-zero.

## Revisit conditions

- If a `filelock` release supporting Python 3.10 is published free of advisories, or the audit tools stop depending on `filelock`, the 3.11 floor can be relaxed.
- If the project's Python floor or the CI audit job's Python moves above 3.11, raise the lock's target to match.
- If the device listing moves to a store that is already filled before the notes page mounts, the wait becomes a no-op and can be removed.

## Status history

- 2026-12-09: Draft created in exploration
- 2026-12-09: Finalised by verification — implementation confirmed decision
