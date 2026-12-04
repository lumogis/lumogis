# ADR-307: What an `.env` value and an indexed-folder path may contain
**Status:** Finalised
**Created:** 2026-12-03
**Last updated:** 2026-12-03
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1019); revised in /review-plan self-review and arbitration R1
**Finalised by:** /verify-plan --headless 2026-12-03 (claude-opus-5-5)
**Linear:** [LUM-1019](https://linear.app/lumogis/issue/LUM-1019/an-admin-can-write-extra-lines-into-the-host-env-through-an-indexed)
**Plan:** `.cursor/plans/LUM-1019-env-value-injection.plan.md`
**Exploration:** `.cursor/explorations/LUM-1019-env_value_injection.md`
**Draft mirror:** `.cursor/adrs/LUM-1019-env_value_injection.md`
**Builds on:** [ADR 271](271-lum-989-graph-release-one-click.md) (one `.env` writer in Core, LUM-989); [ADR 071](071-lum-397-tauri-overlay-auth-ingest.md) (indexed paths, LUM-397)

## Context

Core writes the install folder's `.env` through one module, `orchestrator/services/host_env.py` (LUM-989). One value written there comes straight from a web admin: the first indexed-folder path, written as `FILESYSTEM_ROOT` by `PUT /settings`. Several readers parse that file, and they disagree:

- Compose and the entrypoint split on `\n`, and the last assignment wins. Compose also interpolates `$` in unquoted values, including `env_file` values.
- Stack-control and Core's `services/stack_control.py` use `str.splitlines()`, which also breaks on `\x0b \x0c \x1c–\x1e \x85 U+2028 U+2029`, and the first assignment wins. They decode as UTF-8 (the images' locale); under Latin-1 an ordinary letter could decode to NEL.
- `host_env`'s own reader and `scripts/update/*.sh` are last-wins, like Compose.
- Two maintainer/test scripts shell-source the file (`scripts/doctor/run.sh` in fixture mode, `scripts/verify_lum_811.sh`); no household flow does.

LUM-1019 reported `\n` injection. The exploration reproduced two more ways in through the same field:

- A vertical tab gets past the existing `set_key` guard, and stack-control then runs with an injected `COMPOSE_FILE` on a Release install.
- A path such as `/data/${AUTH_SECRET}` is resolved by Compose and echoed back to the admin by GET /settings.

Plan self-review found a third: Compose reads a value that starts with `'` or `"` as quoted, and a quoted value may run across lines. The primary path `'FOO=bar` makes Compose read a new assignment, `FOO=bar"]`, from the next line the writer adds (checked with `docker compose config` v5.6.1). A leading `"` makes every Compose command fail. Compose skips blanks, NBSP included, before that quote. The quote and `$` behaviour was re-checked on Compose v5.7.2 inside the stack-control image, which runs a Release restart.

Plan arbitration (round 1) found two more Compose readings of the same field. The Windows drive-letter translation moves the folder name after `/host/` to the start of the written value, so a validator that checks only the untranslated path disagrees with the writer and the admin gets a silent 200. And Compose reads an index-0 value that is a bare name (`caddy_data`) as a named Docker volume, not a folder.

## Decision

Refuse structural characters at both ends.

- `host_env.value_problem` is the one structural predicate: NUL, every `str.splitlines()` boundary, and a value whose first non-blank character is a quote mark. `rewrite_key` and `set_key` raise `ValueError` on it.
- `config.validate_ingest_path_entry` rejects, for every index, characters of Unicode category `Cc`, `Cs`, `Zl` or `Zp`, and `$`. It applies `host_env.value_problem` to the path and to the value the writer will actually receive (`compose_ingest_binds.env_root_value`, under both host-OS translations), so the validator and the writer cannot disagree. For the primary path (index 0) it also rejects a bare name Compose would mount as a named volume. Messages are plain language. `PUT /settings` turns these into a 400 before anything is stored or written.

Values are refused, never quoted, escaped or stripped. The other `.env` readers stay as they are.

## Alternatives Considered

- **Only `\n`/`\r`, as the issue proposed:** leaves the vertical-tab bypass through stack-control and the `$` read-back.
- **Quoting or escaping values:** stack-control's and Core's readers do not strip quotes, and it breaks `rewrite_key`'s byte-compatibility.
- **Making the readers parse like Compose:** does not stop `\n` or `$`, and changes the separate stack-control image. Kept as an in-code note.
- **python-dotenv:** a new dependency that quotes values and does no validation.
- **A character allowlist for paths:** rejects ordinary non-ASCII household folder names.

Full detail: `.cursor/explorations/LUM-1019-env_value_injection.md`.

## Consequences

- **Easier:** any future `.env` writer is safe from line and quote injection by default; interpolation (`$`) stays the caller's job. The reader differential becomes harmless because no written value can create a line for any reader.
- **Harder:** a folder whose name contains `$`, a control character or a Unicode line separator, or a primary path that starts with a quote mark, cannot be indexed and must be renamed; an install whose current path has such a name cannot save settings from the dashboard until it is changed. A primary path must be written as a path (`./name`, not `name`). A quote inside a name stays allowed. This matches the existing "no spaces" rule.
- **Not remediation:** a pre-fix `.env` that already holds an injected line or a `$` path keeps it until a valid save (for the paths) or a hand edit (for extra lines). The restart route's check guards only a row that was stored but never written.
- **Future work must know:** a writer that needs a multi-line or interpolated value has to change `host_env` on purpose. `.env` must never be shell-sourced in a household flow: shell syntax is not refused. The guard in `_write_ingest_paths_env` is defence in depth only, because that function swallows writer errors; the validator is the user-facing gate.

## Implementation notes (verify-plan 2026-12-03)

- The writer rule is `host_env.value_problem` (`orchestrator/services/host_env.py`); `rewrite_key` and `set_key` both call it first through `_refuse_unsafe_value`, so accepted values are written byte for byte as before.
- The user-facing rule is `config.ingest_path_env_problem` (pure, no filesystem access), called by `config.validate_ingest_path_entry` before the "no spaces" check. Its quote rule is `host_env.value_problem` applied to the path and to `compose_ingest_binds.env_root_value(path, host_os=…)` for both `windows` and `linux`. `env_root_value` replaced `routes/admin.py` `_host_path_for_env` and shares `_windows_drive_path` with `browse_path_to_bind_source`.
- **The restart path is an application of the first revisit condition.** `POST /settings/restart` writes the stored paths into `.env` again, without the PUT validator. It now applies `ingest_path_env_problem` to the stored row and, when it fails, skips both the `.env` write and `pending_prune`; the restart itself still runs. `_write_ingest_paths_env` applies the same check itself as defence in depth. Neither remediates a pre-fix `.env` (Consequences).
- The knowledge-graph toggle maps the writer's `ValueError` (reachable only with a hand-edited unclosed quote in `COMPOSE_PROFILES` or `CAPABILITY_SERVICE_URLS`) to the existing `Blocked("env_unwritable")`.
- The two scripts that shell-source `.env` (`scripts/doctor/run.sh`, `scripts/verify_lum_811.sh`) carry a comment; their behaviour is unchanged.

## Revisit conditions

- A new admin- or member-supplied value reaches `.env` without going through `validate_ingest_path_entry`. It then needs its own validator, or the `$` rule has to move into the writer.
- Compose changes its `.env` syntax: a new line separator, a new quoting form, or interpolation in another form. Evidence so far: Compose v5.6.1 and v5.7.2.
- Any `.env` reader changes (parser, line splitting, decoding, or a new shell-sourcing reader). If stack-control and Core move to a shared Compose-compatible parser, the writer's separator set could shrink to `\n`/`\r`/NUL.
- A household reports a real folder name the rule refuses that cannot reasonably be renamed.

## Status history
- 2026-12-03: Draft created by /explore
- 2026-12-03: Revised during /review-plan --self — added the leading-quote rule to writer and validator (Compose quoted values span lines; reproduced injection)
- 2026-12-03: Revised during /review-plan --arbitrate R1 — one predicate (`host_env.value_problem`) applied by the validator to the translated value (the hand-written `/host/` quote case let NBSP through to a silent 200); `Cs` refused; index-0 named volumes refused; Consequences no longer overclaim (`$` is the caller's job; restart check is not remediation); reader list and revisit conditions widened; Compose v5.7.2 evidence added
- 2026-12-03: Finalised by /verify-plan — implementation confirmed decision (restart-path check recorded under Implementation notes)
