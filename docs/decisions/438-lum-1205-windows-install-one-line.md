# ADR-438: Windows installs start from one pasted PowerShell line

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-26
**Decided by:** the owner chose the way (one line to paste, 25 December 2026); design by planning (claude-opus-5-6), with two critiques by claude-sonnet-5-6
**Finalised by:** verification 2026-12-26 (claude-opus-5-6)
**Linear:** LUM-1205
**Related:** [ADR 262](262-lum-980-install-from-published-images.md) (install from the release files), [ADR 435](435-lum-1085-standard-local-model.md) (the standard model and its memory)

## Context

An install from the two release files did not start from an ordinary Windows folder. The release compose file mounts the install folder into stack-control under its own host path (`${PWD}:${PWD}`), so that Restart, Update now and the feature switches can run Compose with the right host paths. A Linux container cannot have a Windows path. Households had to install Ubuntu in WSL and work there.

## Decision

1. One line pasted into PowerShell downloads and runs `install.ps1` from the latest release. It sets up WSL 2 and Docker Desktop when they are missing, downloads the release files into `Lumogis` in the person's user folder, starts Lumogis and opens the browser.
2. The release compose file takes the install folder's path from `LUMOGIS_HOST_DIR` when it is set, else from `${PWD}` as before. On Windows the setup writes the path that the folder has inside Docker Desktop's Linux machine, after trying it with the real stack-control container.
3. The household accepts Docker's terms itself, in Docker Desktop's own window.
4. Pasting the line again carries on an unfinished setup. A finished install is only started (`docker compose start`): it is never replaced and never updated, because an update needs a backup first.
5. The setup does not start beside older Lumogis data whose `.env` it does not have. A new key could not read the passwords saved there.
6. The setup asks for Docker's WSL 2 engine and stops when Docker Desktop uses another one.
7. WSL gives Docker half of the computer's memory. The setup asks before it raises that: to 30 GB for the standard model, or up to 8 GB on a computer with less than 16 GB.

## Alternatives considered

- **A setup program to double-click:** needs a signing certificate, and Windows still warns about a new program at first. The same script can be wrapped later.
- **Only repairing the path and writing a guide:** five manual steps remain, and a computer with 32 GB would get the small model because of the halved memory.
- **Our own Linux image for WSL:** we would have to maintain a Linux system, keep it from being stopped when idle, and open it to the home network by hand.
- **Microsoft's WSL containers:** available since September 2026, but without Compose.
- **A native Windows app without Docker:** by far the most work.
- **Carrying on by itself after the restart:** an entry that starts downloaded code at sign-in looks like malware to Windows. Pasting again is short.

## Consequences

- Linux and macOS installs resolve to the same mounts as before. The compose file changed, so Update now lists that once as a step to do by hand.
- Docker Desktop starts when someone signs in to Windows, so after a restart Lumogis is away until then.
- The path inside Docker Desktop's machine is not a documented contract. The setup therefore tests it on every new install and stops with an explanation when no known path works.
- Files on a Windows drive send no change events into containers, so the family folder is checked every minute instead.
- Each release has one more file to publish, with its own checksum.
- **Not proven when this was written:** a run on a real Windows computer. The tests replace Windows, WSL and Docker. The guides may lead a public release's readers to the line only after it has run on a real Windows computer.

## Revisit conditions

- WSL containers gain Compose support.
- Docker makes its own engine (Docker VMM) the default and it shares folders and graphics cards.
- Docker Desktop changes how Windows drives appear inside its machine.
- Many households ask for a program to double-click.

## Status history

- 2026-12-25: Draft created with the plan; revised in plan review (pasting again never updates; the WSL 2 engine is asked for).
- 2026-12-26: Finalised by verification. Added while building and reviewing: the stop beside a database another folder started, and the memory question for small computers.
