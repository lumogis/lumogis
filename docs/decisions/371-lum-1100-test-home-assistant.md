# ADR-371: A test Home Assistant and a recorded Frigate night in the test environment

**Status:** Finalised
**Created:** 2026-12-21
**Last updated:** 2026-12-21
**Decided by:** exploration (claude-opus-5-5, headless), revised in plan review
**Finalised by:** verification 2026-12-21 (claude-opus-5-5)
**Linear:** LUM-1100

## Context

The Home Assistant conversation agent and the "read the house" tools need a house to test against. Without one, nothing can be checked until the owner is at home. The rule that Lumogis never operates the lock, the alarm, the garage opener, or a script that reaches them has no automated proof either.

The fixture has to fit the existing test environment. Tier 2 runs throwaway services in a unique compose project, on an internal network with no route out and no host ports, on tmpfs, and removes them whatever the command's result. Three constraints shaped the options:

- Home Assistant has no supported API for writing history with past timestamps.
- A fresh Home Assistant has no credential until it is onboarded.
- Home Assistant expects to reach the network at start-up, and tier 2 has none.

## Decision

The test Home Assistant is a second compose file in the tier-2 project (`docker/test-env/compose.ha.yml`). It holds a pinned Home Assistant Core container (2026.12.3, by tag and digest) and a Frigate stub. It starts when a run asks for it (`scripts/test-env.sh run --with home-assistant`) or when the diff touches a path in `docker/test-env/ha-paths.txt`, never because the command's text mentions it, and it is torn down with the rest of the project. `make test-env-home-assistant` runs its smoke test.

- **Running offline:** Home Assistant starts with `--skip-pip`. Its configuration is copied from a read-only mount into tmpfs. It runs our own configuration, without `default_config`. The logbook depends on Home Assistant's frontend, so the frontend and its dependencies load too; on the pinned version that is 122 components, including `conversation` and `intent`. Assist exposure is not configured.
- **Devices:** template lights, a template front door lock, a `manual` alarm panel (test code `0000`), the garage opener as a template **switch** `switch.garage_door_opener`, and a script that locks the door and arms the alarm. All are backed by `input_boolean` helpers.
- **Tokens:** at start-up, a preparation step in the test runner onboards Home Assistant, creates a second, non-admin user, and creates a long-lived access token for each over the websocket API. Code under test uses the non-admin token, the credential shape the conversation agent uses in a real house; the owner's token is for setup and inspection. Both reach the test command only through the environment (by variable name, never on a command line), with the URLs and the time zone. They pass through mode-600 files in a mode-700 directory outside the worktree, which is removed at once, again at teardown, and by `gc` after a killed run.
- **Last night:** a test-only custom component replays it through Home Assistant's own state machine and event bus, with explicit timestamps computed relative to the run (`async_set(..., timestamp=)`, `async_fire(..., time_fired=)`). The night's window (18:00 to 06:00 local) is part of the fixture data, and the night only rolls over at the window's end, so the window is always wholly before the run and Home Assistant's own start-up rows never fall inside it. The default time zone is `Asia/Kolkata`: no daylight saving, a half-hour offset, and 02:14 local falls on the previous UTC date, so a UTC/local mix-up shows.
- **History floor:** Home Assistant's history API answers nothing for a window that ends before the recorder's oldest known state, and the recorder learns that time from the first state it writes, a start-up row. The component therefore lowers that floor to the oldest seeded step. This uses a private attribute of the pinned version; the preparation step reads the night's lock history back, so a version that breaks it fails preparation.
- **Off-limits call record:** the same component records every service call that could operate the lock, the alarm or the garage (by domain, by entity, or by an area, device, floor or label target), with the calling user, and exposes it as `sensor.lumogis_test_off_limits_calls` with a reset service. Most operations on these devices change no state (locking a locked door), so "state unchanged" is no proof that nothing was called; the record is. Entity ids are normalised (comma lists, any case), because the call event carries the data as sent. Only an admin may reset the record; a non-admin attempt is refused and itself recorded, so code holding the non-admin token cannot wipe the evidence.
- **Frigate:** a stdlib Python stub serves the same night from one JSON fixture, using the test-runner image. The preparation step checks that Home Assistant and the stub resolved the same night.
- **Tier:** a fixture needs tier 2. A named `--with home-assistant` together with `--tier 1` is refused before Docker starts; a fixture chosen only by the diff gives way to an explicit `--tier 1` and is dropped, with a log line.
- **Ports:** no host port is published.
- **Proof:** one smoke test module reads a device state, logbook entries, a history row, the script's configuration and Frigate events, checks the call record and the non-admin token, and fails when the fixture was requested but cannot be reached. The script's fixture selection, token hand-off and teardown also have Docker-free tests that run with every test run.

## Alternatives Considered

- **Adding Home Assistant to the database compose file:** every tier-2 run would pay for its boot and memory.
- **A separate Home Assistant project and network:** double the cleanup paths for about ten seconds saved.
- **A Testcontainers wrapper:** it needs the Docker socket inside the test runner, which breaks the tier-2 isolation model.
- **The built-in `demo` integration as the device set:** its entities change between releases, and its garage is a cover, not a switch.
- **Pre-written auth storage with an offline-signed token:** close to committing a credential, and tied to a private storage format.
- **The trusted-networks auth provider:** REST still needs a bearer token.
- **REST-only seeding:** records only "now".
- **A committed recorder database:** binary, schema-locked, and frozen to a past date.
- **Writing the recorder database before start-up with Home Assistant's own schema classes:** kept as the fallback; not needed, because the state machine and event bus keywords work on the pinned version.
- **Faking the clock:** fragile, and needs a custom image.
- **A real Frigate container:** heavy, and has the same backdating problem.
- **Frigate through Home Assistant's integration:** contradicts the owner's decision that Frigate is its own connection.
- **Choosing the fixture from the command's text:** every mock-only unit test whose name mentions Home Assistant would pull a 1 GB image and boot it.

## Consequences

**Easier:**

- The conversation-agent and read-the-house work can be tested end to end by agents, against fixed entity ids on real `lock`, `alarm_control_panel` and `switch` domains, including an indirect actuator.
- "What happened overnight?" has a consistent night across Home Assistant and Frigate.
- Fixtures for other services now have a pattern: a compose file in the tier-2 project, chosen by a flag or by changed path.

**Harder:**

- Every Home Assistant version bump must pass the smoke test, because the seed relies on internal keywords and on the recorder's private history floor.
- The first pull of the image is large (about 1 GB). With the image present, a fixture run adds about ten seconds; Home Assistant uses about 250 MiB.
- While a run lasts, both tokens are readable by anyone with Docker access on the host (`docker inspect` of the runner). They are worth nothing after the run.

**Future work must know:**

- The fixture proves the devices exist and makes calls to them observable; the off-limits rule is proven by the conversation agent's own tests against them, under the non-admin token, by showing the call record stays empty. The record also lists the template entities' inner `input_boolean` calls, so match it by subset.
- Consumers add their own live test modules to `docker/test-env/ha-paths.txt`, or a branch that changes only their code runs them skipped.
- The fixture's files ship in the public export, so they must stay free of personal names and tracker links.

## Revisit conditions

- Home Assistant adds a supported API for importing past states or logbook entries. The seed component would then be replaced by it.
- The pinned version drops the `timestamp` keyword of the state machine, the `time_fired` keyword of the event bus, or the recorder's history floor attribute. The pre-start recorder seed becomes the default.
- Tier 3 (the app built from a branch) lands. Its stack then needs to reach the fixture on the same network.
- Fixture runs become frequent enough that starting the databases alongside Home Assistant matters. A separate Home Assistant-only project would then be revisited.
- Frigate's event response shape changes in a way the stub no longer matches.

## Status history

- 2026-12-21: Draft created in exploration.
- 2026-12-21: Revised in plan review, round 1: added the non-admin user and its token, the off-limits call record, and the night window as fixture data (rolling over at the window's end); auto-selection by changed path only, not by command text; the frontend loads with the logbook; the recorder fallback is spiked before it is relied on. Additions; no earlier decision reversed.
- 2026-12-21: Finalised by verification. Implementation confirmed the decision, with these additions found while building it: the history floor had to be lowered for the history API to return the night; 122 components load, not about 25; only an admin can reset the call record; a diff-chosen fixture gives way to an explicit `--tier 1`.
