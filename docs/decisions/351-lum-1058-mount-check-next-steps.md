# ADR-351: Mount check next steps — say why Core did not start, stop backups on a lost workspace, export the Data check
**Status:** Finalised
**Created:** 2026-12-16
**Last updated:** 2026-12-16
**Decided by:** exploration (claude-opus-5-5); revised in plan review (round 1)
**Finalised by:** verification 2026-12-16 (claude-opus-5-5)
**Linear:** LUM-1058
**Amends:** [ADR 285](285-lum-970-mount-check-integrity-report.md) (refuse to boot on a lost data folder; Data check)

## Context

ADR 285 made Core refuse to start when a data folder is not the one it was using, and recorded that the refusal is visible only in the logs and `make doctor`. A refused Core serves nothing by design; a degraded boot was rejected. Two facts shape what follows. First, after a host reboot the Docker daemon starts every container without honouring `depends_on`, so Caddy and Lumogis Web run while Core refuses, and Lumogis Web tells the household "Lumogis is still starting. This page will continue on its own" for ever. That is the likely case of a household refusal: a disk not yet mounted after a reboot. Second, the backup container does not depend on Core and does not read the folder markers. While Core refuses, the nightly backup copies the empty folder Docker created in place of the workspace and keeps it as a good snapshot; count-based retention then rotates the real snapshots out within one to five weeks.

## Decision

- **Lumogis Web stops promising.** When Core has been unreachable for 150 s, the starting page says Lumogis has not started, says the log gives the reason, names the common causes (a data folder not in place first, then a setting, then a slow start after an update or a restart), links the troubleshooting section for the data-folder refusal and gives the one log command. When the device itself is offline it says that instead. It keeps checking and continues when Core answers. Core, Caddy and compose do not change. 150 s is thirty times a measured normal start (5 s) and above any single dependency wait in Core's entrypoint (120 s); the healthcheck's 300 s start period is a tolerance, not a bound, and waiting that long would keep a household waiting five minutes in the case this is for.
- **The backup applies the marker rule.** Before a backup run dumps or copies anything, and before a prune deletes anything, the backup reads `data_folder_marks` and applies Core's rule to every data folder it can see: the workspace and the backups folder always, uploads and captures when they lie inside the workspace, never the inbox (Core lists an inbox only outside the workspace, which this backup does not copy). It follows Core's adopt and re-mark rules for the backups folder and refuses on a marker with no mark row (the database was lost or replaced). A refusal writes nothing: no lock, no snapshot, no prune. The check is default-deny: any failure inside it (Postgres not answering, an unexpected answer, a tool missing) stops the backup too. With no marks and no markers (Core has never booted with the mount check) it backs up as before. This extends ADR 285's rule that nothing writes into a data folder before the mount check to the one writer that runs outside Core. The rule has one definition, Core's; the backup's shell copy is held to it by one table of cases that both run.
- **Data check findings download as CSV** for admins, with the page's filters, formula-escaped cells (OWASP CSV injection), and one audit row written before the file is sent. The file holds at most 10,000 findings, newest first, starts with a UTF-8 byte-order mark, and says in a response header and in its file name when it was cut.
- **The Help start page lists the data-folder section** first under "When something doesn't work", and the docs test asserts that heading without a condition.
- **Dropped:** Compose long-form binds with `create_host_path: false` (they make every new two-file install fail its first start until the household creates the folder, and only catch a missing path, which the marker check already refuses); a ratio rule for the first-mark sample (ADR 285's revisit condition has not triggered).

## Alternatives Considered

- **Degraded boot that serves a status page:** rejected again for the reasons in ADR 285; a Core that passes its health check lets every dependant start.
- **A boot-status file that Core writes and Caddy serves:** gives the exact folder in the browser, but adds an unauthenticated route, a volume in every install and a writer in the boot path, and does not help the first `docker compose up`, where Caddy waits for a healthy Core. Kept as the revisit path.
- **A status route through stack-control:** puts a browser-reachable route in front of the service that holds the Docker socket.
- **A Caddy error page for 502:** the app already handles 502 from its API calls; a static page adds nothing.
- **Making the backup service depend on a healthy Core:** ignored after a reboot, the very case that matters, and stops backups whenever Core is unhealthy for any other reason.
- **Building the CSV in the browser:** pages through every finding client-side, duplicates the escaping and cannot write the audit row first.


## Consequences

- **Easier:** a household that reboots with a disk unplugged is sent to the right troubleshooting section instead of waiting; a week of unnoticed refusal no longer costs good backups; an admin can keep or share a Data check run.
- **Harder:** a backup now stops while a data folder is not in place. A stopped run leaves no record, so once Core is back the Health page says the last backup is old (after `BACKUP_STALE_HOURS`); the restore and troubleshooting guides say so. The check cannot see a database and a data folder lost together (that looks like a fresh install to Core too), so count-based retention can still rotate good snapshots out in that case.
- **Found while deciding:** before this change, a nightly backup into a lost backups folder wrote a snapshot there, and Core's next start then re-marked that folder as the real one, undoing its own refusal. A refused backup writes nothing, which closes this. The starting page can say "has not started" during an unusually slow start (a long upgrade migration); its text says it keeps trying.
- **Future chunks must know:**
  - Any writer that runs outside Core and writes into, or copies from, a Lumogis-owned data folder (another scheduler or sync job) applies the same marker rule first.
  - The CSV export is the first CSV in Core; any later CSV export reuses its escaping helper.
  - The Help start page lists every troubleshooting H2, and the docs test holds it to that.

## Revisit conditions

- If a household reports that the starting page's general text did not lead them to the cause, build the boot-status file served by Caddy, covering every boot refusal (data folders, sign-in secrets, worker count, migrations), with folder ids only.
- If Caddy's dependency on a healthy Core is ever relaxed, the boot-status file also covers the first `docker compose up`, which lowers its cost; revisit then.
- If the install ever creates its data folders itself (an installer, or a compose init step), revisit `create_host_path: false`.
- If the first-mark sample refuses a healthy upgraded install in the field, or misses a reported lost mount, switch to a ratio rule (ADR 285 condition, unchanged).
- If the slowest measured Core start grows past the starting page's threshold, raise the threshold.

## Status history
- 2026-12-16: Draft created in exploration
- 2026-12-16: Revised during plan review, round 1 — threshold 150 s with its measured reason (was "120 s"); the backup check's folders, default-deny behaviour and prune guard; a stopped backup shows as an old backup, not a failed run; the limit when the database is lost too; the re-mark finding; CSV cap, byte-order mark and truncated file name; offline text on the starting page; future-writers wording
- 2026-12-16: Finalised by verification — implementation confirmed the decision. The starting page's timer lives in the page itself, so moving between pages keeps counting and a reload starts a new count. The same verification also fixed `make doctor`, which reported a backups folder holding another folder's marker as fine where Core refuses it.
