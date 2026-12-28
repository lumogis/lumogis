# ADR-355: In-app update from Settings — a detached updater container and a release update manifest

**Status:** Finalised
**Created:** 2026-12-16
**Last updated:** 2026-12-17
**Decided by:** exploration (claude-opus-5-5); revised in plan review (self-review, rounds 1 and 2)
**Finalised by:** verification 2026-12-17 (claude-opus-5-5)
**Linear:** LUM-1088

## Context

Admins of a Release install learn from Lumogis that an update is out (LUM-187, LUM-1080), then have to run shell commands. LUM-1088 adds **Update now** on Settings → Health and backups: release notes first, a backup first, pull + restart + health check, automatic rollback, progress that survives Core restarting, and a refusal with a reason when the update cannot run. Updates stay admin-started (LUM-187).

Two constraints shape the design. First, `docker compose up -d` after a pull recreates Core and stack-control, so neither can drive the whole sequence: a process inside a container that is being replaced is stopped mid-command. Second, the code that runs the update is the version being replaced, so anything a newer release needs at update time cannot be discovered by the old code; it has to be declared.

## Decision

stack-control gets `POST /update/start`. It launches a short-lived container (`docker run -d --rm --network none`) from stack-control's **own image**, outside the Compose project, with the Docker socket and the install folder. That container runs a fixed script baked into the image: tag the running images for rollback, pull (nothing running changes yet), check that the pulled Core is the confirmed version, take a backup through the backup service (a skipped or database-only backup is a failure, and the update stops with nothing restarted), `up -d`, wait for Docker's health status and the migration check, and on failure roll back — when migrations ran, first taking a safety snapshot of the current data and then restoring the pre-update snapshot with the newer backup image (if the safety snapshot cannot be taken it stops with the database untouched and the household is told how to go back by hand), then putting the previous images back under the names the compose file uses, so any later recreate also starts them. Only the names the pull moved are put back: a name pinned by digest (the Release file pins the speech-to-text image that way) cannot be moved by a pull and cannot be re-tagged, so it is left alone. It writes each phase to a status file in the install's state folder; Core reads that file directly (it already mounts the install folder, and stack-control is itself recreated during the update) and Lumogis Web polls Core, reconnecting while Core restarts. Core creates the run's id and records the run before the launch, so the pre-update snapshot always knows the run. Whether a release can be installed this way is decided by an `update-manifest.json` release asset (`compose_fingerprint`, `min_in_app_from`, `manual_steps`) written by the release workflow from a tracked file. Core refuses with a reason for a git checkout, sign-in switched off (`AUTH_ENABLED=false`: any client on the network would be admin for a path that can reset the database), a `LUMOGIS_VERSION` other than `release`, an `image:` override of a Lumogis service (by tag or digest), no reachable stack-control, a missing manifest, declared manual steps, a too-old current version, or a compose file whose fingerprint differs from the manifest. While the updater runs, every stack-control route that changes containers (restart, Caddy restart and reload, the graph switch) refuses, under one lock. Every long step of the updater has a time limit and runs so that a stop signal is handled at once: a stop after the download puts the previous image names back before it reports, and the safety snapshot and the restore are never interrupted (they run in their own labelled containers, which the sidecar treats as part of the update). A Core that crash-loops after the update is detected in under a minute. An update that did not finish (rollback failed, or the updater vanished after the download) blocks the next one until the household has followed the recovery steps and removed the unfinished-update marker, so a half-restored stack is never recorded as the way back. The manifest is published and attested with the Release but kept out of the install-file checksum list, which stays the household's two install files plus the image digests.

## Alternatives Considered

- **Core drives, one stack-control request per step:** a new Core that cannot start cannot resume the sequence, which is exactly when rollback is needed.
- **One long stack-control request that skips stack-control in `up`:** stack-control, which holds the Docker socket, could never update itself.
- **A host systemd unit or cron script:** adds an install step a two-file Release install does not have.
- **Watchtower, its forks, What's Up Docker, Diun:** archived or notify-only, no backup-first or migration-aware rollback, and auto-updating contradicts the admin-started rule.
- **Compose fingerprint only, read from the target release's compose file:** cannot express `.env` steps or a minimum version to update from.
- **Reading "manual step" from the release notes text:** prose is not a contract.


## Consequences

- Easier: one-click updates for Release installs with the same safety as `make update` / `make rollback`; the rollback helpers become shared between checkouts and Release installs; the first in-app update needs no compose-file change, because the updater is not a Compose service.
- Harder: each release that needs a hand step must say so in the manifest source file, and the release gate must check it; a release without a manifest cannot be installed from the app.
- The updater always runs the *current* version's logic. A release that needs new update-time behaviour must either ship it one release earlier or raise `min_in_app_from`.
- Rollback after a migration restores the snapshot taken just before the restart; data written between that snapshot and the rollback (the backup itself, the restart and the health wait, while Core was mostly stopped or starting) is not in the restored database. The backup runs after the download so that this window does not include the download, and the safety snapshot taken before the restore still holds those writes.
- Data changes a release makes at start-up must be migrations: the rollback decides whether to restore from the migration count alone.
- A rollback restores a snapshot the older backup image wrote with the newer backup image, so a release may add a backup snapshot schema but must never stop reading an older one.
- Every step is time-limited on its own, so the worst case is bounded but long: about 8.6 hours if every step ran to its limit, most of it in the steps that grow with the household's data (backup, safety snapshot, restore).
- New privilege path: whoever holds the restart token can start a root container with the Docker socket, the install folder (read-only) and its state folder (read-write). The socket already gave that holder root on the host through stack-control, so the boundary does not widen.
- Households with sign-in off cannot update from the app.
- Git checkouts keep `git pull && make update`.

## As built (verification 2026-12-17)

The implementation matches the decision. Points the build made concrete:

- When the new Core crash-loops, `docker compose up -d` usually fails by itself (Caddy waits for a healthy Core), so the rollback runs with the code `up_failed`; the health gate's crash-loop check (three restarts, or an exited container) is the second line. Both paths run the same rollback. Proven on an isolated stack: a release with one migration and a Core that exits at start-up was rolled back with the data restored in about two minutes.
- If stopping the services at the start of a rollback fails, the update ends as `rollback_failed` with the code `rollback_up_failed`, and nothing is restored.
- The state files the capture step writes as root (`previous-images.txt`, the unfinished-update marker) are handed to the install folder's owner, so the household can follow the recovery steps without root.
- The updater is tested against a strict fake `docker` (any unexpected call fails the test) with a default Release install's services, including the speech-to-text image pinned by digest; the steps that depend on a real Docker daemon (the health probe, the read-only install mount, the stop signal) were proven on an isolated stack with a local registry.

## Revisit conditions

- If `docker compose up -d` (or `--remove-orphans`) starts removing or stopping containers outside the project, the updater needs a different isolation (for example a separate project name).
- If stack-control stops having its own image (merged into another image, or replaced by a socket proxy), the updater image must be chosen another way.
- If optional overlays ship as release assets (LUM-1057), the manifest fingerprint must cover them.
- If households ask for unattended updates, revisit LUM-187's rule before adding a schedule; the driver stays the same.
- If a rollback after a migration is ever reported to lose data the household cared about, move to "stop and ask" before restoring.

## Status history
- 2026-12-16: Draft created in exploration
- 2026-12-16: Revised during plan review (self-review) — status read by Core from the state folder instead of a stack-control status route; backup moved after the pull; rollback re-tags the previous images to the compose names instead of a pinned override; health read from Docker's health status; run id created by Core before the launch
- 2026-12-16: Revised during plan review, round 1 — safety snapshot before the automatic restore (stop with the data untouched when it fails); sign-in off is refused; image overrides of Lumogis services refused instead of digest pins only (the release file itself pins one image by digest); one lock over every container-changing sidecar route; time limits, prompt signal handling and crash-loop detection in the updater; manifest kept out of the checksum list; data changes at start-up must be migrations
- 2026-12-16: Revised during plan review, round 2 — only image names the pull moved are put back (digest-pinned names skipped); a stop after the download puts the names back first; the safety snapshot and the restore are never interrupted; an unfinished update blocks the next one; worst-case duration and the backup snapshot schema rule stated
- 2026-12-17: Finalised in verification — implementation confirmed the decision; as-built points recorded
- 2026-12-25: Amended (LUM-1175), the decision stands. (1) FalkorDB runs for the safety snapshot and is stopped only for the restore; before, it was stopped first, the snapshot failed, and with the graph on no update that had migrated could go back. (2) The writers (Core, Web, the graph service) are stopped by name, whatever their state: a crash-looping container is not listed as running, and a new Core runs its migrations at every start, also in the middle of a restore. (3) An update is refused before the download when a recorded image name is no longer one of the compose files' names (`.env` changed since the last start), because it could not be put back. The updater that runs is the old version's, so each point protects updates from the release that carries it.
