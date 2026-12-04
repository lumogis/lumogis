# LUM-900 live proof: upgrade from root, runtime writes, backup, captures (2026-11-10)

Live checks for the LUM-887 deployment hardening (ADR 246) and the LUM-892 capture/backup changes (ADR 248) that had no recorded output after `/verify-plan`. This was an unattended run (Claude Code, headless). The recipe is the live-proof section of the LUM-887 plan (steps 21–24).

## Setup

- **Isolation.** Each stack was a throwaway `git clone --shared` under `/var/tmp`, running as compose project **`lum900proof`** with its own `.env` copied from `.env.example`. Ports: orchestrator `18000`, Caddy `18080`/`18443`, Qdrant `16334`. `COMPOSE_PROFILES=` (no LibreChat), `OLLAMA_EXTRA_MODELS=` (no chat model). Only one proof stack ran at a time.
- **Dev stack untouched.** The 10 `lumogis-dev` containers had the same IDs and `StartedAt` before and after the run (`diff` empty). The dev stack was only read: `docker logs` and `docker inspect` of its orchestrator, plus a read-only `find` of its `ai-workspace`.
- **Host.** Docker Engine 29.9.2, Docker Compose v5.6.1. The checkout owner is uid/gid 1000.
- **Commits.**
  - **Before:** `3395a2d2`, the first parent of the LUM-887 merge `2ee96921`, so the last `dev` commit before LUM-887.
  - **After:** `655eacbb` (`dev` tip, includes LUM-887 and LUM-892).
- **Auth.** `AUTH_ENABLED` was left unset (false), so API calls go to `127.0.0.1:18000` as the synthetic admin `default`. The checks are about file ownership and paths, which auth does not change.

## Result table

| # | Assertion (LUM-900) | Result |
| --- | --- | --- |
| 1 | Step 21 "before" phase on the real pre-change image | **PASS**: ran on `3395a2d2` images |
| 2 | Root-owned fixtures handed over; user-owned file and `backups/snapshots/` untouched (re-run on real old-app data) | **PASS** |
| 3 | `make backup` writes a root-owned `backups/snapshots/` that the repair leaves alone | **PASS** |
| 4 | Admin backup status lists the newest snapshot after a real `make backup` | **PASS** |
| 5 | Reranker toggle in admin settings rewrites `.env` | **PASS** |
| 6 | A file dropped in the inbox is ingested | **PASS** |
| 7 | A user export lands in `ai-workspace/backups/users/` | **PASS** |
| 8 | Capture media upload works and lands in `ai-workspace/captures` | **PASS** |
| 9 | Captures survive `docker compose up` after an image change | **PASS** |
| 10 | BGE reranker loads from `/var/lib/lumogis/hf-cache` without downloading again | **PASS** (see note) |
| 11 | Ownership repair timing on the lumogis-dev `ai-workspace` | **PASS**: 0 s (steady state); the first-upgrade boot log is no longer available |
| 12 | `make update` end to end: rescues captures, rebuilds the backup image | **FAIL as shipped**: stops at `docker compose pull` (F1). **PASS** for the rest, with a pull shim |
| 13 | `rsync --version` works in the backup image | **PASS**: rsync 3.5.0 |
| 14 | Snapshot holds a root-owned, read-only, hard-linked `files/` store | **PASS** |
| 15 | `.env` placeholders are replaced on a fresh clone | **PASS** |
| 16 | `scripts/integration-public-rc.sh full-cycle` | **NOT RUN**: it would stop a `lumogis-dev` container (reason below) |
| — | Re-confirmed in passing: loopback publish, uid 1000, `getpass`, web uid 101 | PASS |
| — | Second LAN machine `curl :8000`; Docker Desktop (optional) | **For the maintainer** (below) |

## Evidence

### 1. Before phase (pre-change image `3395a2d2`)

```text
$ docker run --rm --entrypoint sh lum900proof-orchestrator -c 'getent passwd 10001 || echo "no uid 10001"; grep -c setpriv /docker-entrypoint.sh'
no uid 10001 (pre-change image)
0
$ docker compose -p lum900proof up -d          # all services healthy
$ docker compose -p lum900proof exec -T orchestrator awk '/^Uid:/{print $2}' /proc/1/status
0
$ ... exec orchestrator sh -c 'echo HF_HOME=${HF_HOME:-unset}; du -sh /root/.cache/huggingface; stat -c "%u:%g %n" /root/.cache/huggingface'
HF_HOME=unset
1.1G    /root/.cache/huggingface        # RERANKER_BACKEND=bge: model downloaded on this first boot
0:0 /root/.cache/huggingface
```

The old app then wrote real data as root:

- **Capture.** `POST /api/v1/captures`, then `POST …/attachments` with an 8×8 PNG (75 bytes) → **201**. It was stored in the container's writable layer: `0:0 75 /opt/lumogis/data/captures/default/82f6d1a6-…/5dab7339-…/blob.png`.
- **User export.** `POST /api/v1/me/export` → **200**. It left `0:0 ai-workspace/backups/users/default/export_20261110_230258.zip`.
- **Backup.** `make backup` with the old backup image → `[backup] backup complete: 20261110-230259`. `backups/snapshots/` and its 11 entries are `0:0`.
- **Backup status.** The old `GET /api/v1/admin/diagnostics/backup-status` returned `last_snapshot_id: 20261110-230259`.
- **Volumes.** The `hf_cache` and `email_staging` volume roots were `0:0`, with 58 root-owned entries in `hf_cache`.

Then the plan's explicit fixtures were made with `docker run … alpine chown 0:0 …`. `mine.txt` is the checkout user's own file, with group `adm`:

```text
0:0 .env
0:0 config/librechat.yaml          # the old entrypoint seeded it as root
0:0 ai-workspace/root-left.txt
0:0 ai-workspace/backups/backup_0.zip
0:0 ai-workspace/backups/users
0:0 ai-workspace/backups/users/default/export_20261110_230258.zip
1000:4 ai-workspace/mine.txt
```

`INBOX_OWNER_USER_ID=default` was appended to the root-owned `.env` from a container, so `.env` stayed `0:0`.

### 2. Upgrade: `git checkout 655eacbb`, build, `make update`

`make update` does not build `build:`-only services. `docker compose pull` reports `orchestrator/lumogis-web/stack-control Skipped No image to be pulled`. So the new images were built first with `docker compose -p lum900proof build orchestrator lumogis-web stack-control`, and the old containers kept running. Then:

```text
$ LUMOGIS_ASSUME_YES=1 LUMOGIS_HEALTH_URL=http://127.0.0.1:18000/healthz make update
==> pulling latest images
 ... Skipped No image to be pulled (backup, orchestrator, stack-control, lumogis-web)
WARNING: Some service image(s) must be built from source by running: docker compose build qdrant
Error response from daemon: pull access denied for lumogis-qdrant, repository does not exist or may require 'docker login'
make: *** [Makefile:570: update] Error 1          # rc=2; the stack was left running on the old images
```

This is finding **F1**. To exercise the rest of `make update`, a test-only `docker` shim on `PATH` rewrote exactly `docker compose pull` to `docker compose pull --ignore-buildable` and passed everything else through. No product file was changed. The second run:

```text
==> pulling latest images
[lum900-shim] docker compose pull --ignore-buildable
==> rebuilding the backup image (its scripts are baked in; LUM-892)
 Image lum900proof-backup Built
==> rescuing capture media from the current orchestrator container (LUM-892)
==> stopping the orchestrator so no capture is written after the copy; the next 'docker compose up -d' starts it
==> rescued 1 capture files into …/ai-workspace/captures (0 already there)
==> restarting stack (entrypoint applies pending migrations on boot)
 Container lum900proof-orchestrator-1 Recreated   (also web, backup, stack-control, caddy)
==> waiting for health: http://127.0.0.1:18000/healthz
==> checking migration status
==> update complete — orchestrator healthy and migrations up to date      # rc=0, 43 s
```

The rebuilt backup image carries the LUM-892 toolkit: `/scripts/backup/lib/files.sh` exists, and it is absent at `3395a2d2`. Running `docker compose run --rm --no-deps --entrypoint sh backup -c 'rsync --version | head -1'` prints `rsync  version 3.5.0  protocol version 32`.

### 3. After upgrade: privilege drop and ownership

```text
$ docker compose -p lum900proof ps        # backup, caddy, lumogis-web, ollama, orchestrator, postgres, qdrant, stack-control: Up (healthy)
$ ... exec -T orchestrator awk '/^Uid:/{print $2}' /proc/1/status
1000
$ ... exec -T orchestrator setpriv --reuid=1000 --regid=1000 --clear-groups -- python -c 'import getpass,pwd,os; print(getpass.getuser(), pwd.getpwuid(os.getuid()).pw_dir)'
lumogis-1000 /var/lib/lumogis/home
$ docker compose logs orchestrator | grep entrypoint
[entrypoint] ownership repair: 70 entries re-owned to 1000:1000 in 0s
[entrypoint] Dropping privileges to uid 1000 gid 1000
$ stat -c '%u:%g %n' …
1000:1000 .env
1000:1000 config/librechat.yaml
1000:1000 ai-workspace/root-left.txt
1000:1000 ai-workspace/backups/backup_0.zip
1000:1000 ai-workspace/backups/users
1000:1000 ai-workspace/backups/users/default/export_20261110_230258.zip   # written by the old root app
1000:4 ai-workspace/mine.txt                                               # unchanged, owner and group
$ find ai-workspace/backups/snapshots -exec stat -c '%u:%g %n' {} + | diff snapshots-before.txt -
(no output: all 11 entries still 0:0)
```

### 4. BGE reranker from the moved cache (assertion 10)

The `hf_cache` volume moved from `/root/.cache/huggingface` to `/var/lib/lumogis/hf-cache` (`HF_HOME`).

```text
$ ... exec orchestrator sh -c 'echo $HF_HOME; du -sh $HF_HOME; stat -c "%u:%g %n" $HF_HOME $HF_HOME/hub; find $HF_HOME ! -user 1000 | wc -l; ls $HF_HOME/xet/logs'
/var/lib/lumogis/hf-cache
1.1G
1000:1000 /var/lib/lumogis/hf-cache
1000:1000 /var/lib/lumogis/hf-cache/hub
0
xet_20261110T230141277+0000_1.log        # the only transfer log: the pre-upgrade download
```

Upgraded boot log:

```text
23:04:39.937 Loading reranker model: BAAI/bge-reranker-base (device=auto)
23:04:40.190 GET https://huggingface.co/api/models/BAAI/bge-reranker-base 200
23:04:40.421 HEAD …/modules.json 404
23:04:41.099 GET …/tree/main/additional_chat_templates 404
23:04:41.330 GET …/tree/main?recursive=true 200
23:04:43.473 GET https://huggingface.co/api/models/BAAI/bge-reranker-base 200
23:04:43.489 Reranker model loaded
23:04:43.716 Reranker warmup complete
```

Compared with the first boot, there is no `model.safetensors` request, no `xet-read-token`, and no new xet transfer log. The load took about 3.5 s, against about 28 s for the original download. *Note:* `huggingface_hub` still makes metadata calls to the Hub at load time. That is not a re-download, but it does need network unless `HF_HUB_OFFLINE` is set.

### 5. Runtime write paths as uid 1000

**Inbox (assertion 6).** A file was dropped into `ai-workspace/inbox/` from the host:

```text
Filesystem watcher started on /workspace/inbox (owner_user_id=default)
Watcher detected file: /workspace/inbox/after-upgrade-drop.txt (owner=default)
Ingested /workspace/inbox/after-upgrade-drop.txt: 1 chunks written (planned=1 blocked_high_skips=0)
```

**Reranker toggle (assertion 5).**

```text
before: RERANKER_BACKEND=bge owner 1000:1000
PUT /settings {"reranker_enabled": false} -> HTTP 200 ("restart_required": true)
after off: RERANKER_BACKEND=none owner 1000:1000 mtime 23:06:33.087
PUT /settings {"reranker_enabled": true} -> HTTP 200
after on: RERANKER_BACKEND=bge owner 1000:1000
log: Updated RERANKER_BACKEND in /project/.env to none … / … to bge
```

**User export (assertion 7).**

```text
POST /api/v1/me/export -> HTTP 200 size 11072
1000:1000 11072 ai-workspace/backups/users/default/export_20261110_230638.zip   # new, as uid 1000
1000:1000 10382 ai-workspace/backups/users/default/export_20261110_230258.zip   # old, handed over
```

**Capture upload and rescue (assertions 8, 12).**

```text
POST /api/v1/captures -> {"capture_id":"d7c6bcc2-…","status":"pending"}
POST /api/v1/captures/d7c6bcc2-…/attachments (76-byte PNG) -> HTTP 201 processing_status "stored"
1000:1000 76 ai-workspace/captures/default/d7c6bcc2-…/70f82dfa-…/blob.png    # new upload
1000:1000 75 ai-workspace/captures/default/82f6d1a6-…/5dab7339-…/blob.png    # rescued from the old container
cmp rescued blob.png before.png -> identical
GET /api/v1/captures/82f6d1a6-…/attachments/5dab7339-… -> HTTP 200, bytes identical to the original upload
```

### 6. `make backup` after the upgrade and backup status (assertions 3, 4, 14)

```text
$ make backup
[backup] backup complete: 20261110-230649 (2s)
$ ls -la ai-workspace/backups/snapshots/
drwxr-xr-x root root .tmp
drwxr-xr-x root root 20261110-230259       # old-image snapshot
drwxr-xr-x root root 20261110-230649       # new snapshot
$ find snapshots/20261110-230649 -exec stat -c '%u:%g %A' {} + | sort | uniq -c
     10 0:0 -r--r--r--      # files/ store (10 files)
      9 0:0 -rw-r--r--      # manifest.json, files.list, files.inodes, postgres.dump, 5 qdrant snapshots
     14 0:0 drwxr-xr-x
manifest: schema 2, stores.files = {"file_count": 10, "bytes": 301, "hard_links": true,
  "excludes": ["backups/", "mcp/"], "status": "ok", "ownership": "root_readonly"}
files/workspace/: captures (2 blobs), inbox (2 files), mine.txt, root-left.txt, .gitkeeps
old snapshot 20261110-230259: owners identical to before the upgrade
$ curl …/api/v1/admin/diagnostics/backup-status
last_snapshot_id= 20261110-230649
stores: postgres present, qdrant present, falkordb skipped (graph disabled), files present (10 files, 301 bytes)
coverage items: 10   last_verify_status: ok   warnings: []   files_missing: 0
```

### 7. Captures survive `docker compose up` after an image change (assertion 9)

A one-line derived image (`FROM lum900proof-orchestrator:latest` plus `LABEL lum900.image-change=1`) was tagged over the orchestrator image, then `docker compose -p lum900proof up -d` was run:

```text
image cc17cc204227 -> 3a7f96968e49; container 240fcd29dd25 -> ef1ff773c115   # recreated
health: healthy
GET before-upgrade attachment -> HTTP 200 bytes identical
GET after-upgrade attachment -> HTTP 200 bytes identical
[entrypoint] ownership repair: 5 entries re-owned to 1000:1000 in 1s
0:0 ai-workspace/backups/snapshots, …/20261110-230259, …/20261110-230649, …/.tmp   # still root
```

### 8. Ownership repair timing (assertion 11)

| Where | Repair log line |
| --- | --- |
| Proof stack, first boot after the upgrade from root | `70 entries re-owned to 1000:1000 in 0s` |
| Proof stack, after the image change | `5 entries re-owned … in 1s` |
| Fresh clone, first boot | `7 entries re-owned … in 0s` |
| **lumogis-dev**, current orchestrator boot (`docker logs`, read-only) | `6 entries re-owned to 1000:1000 in 0s` |

The lumogis-dev `ai-workspace` is small. A read-only `find -P` excluding `backups/snapshots` counts 85 entries (1 root-owned, 316 KB) and walks in 7 ms. The dev stack's *first* post-upgrade boot ran in an earlier container whose log is gone, so that figure cannot be recovered. All figures are far below the plan's 30 s flag.

### 9. Fresh clone `.env` placeholders (assertion 15)

This used a new clone at `655eacbb` with `cp .env.example .env`. Only the isolation keys were changed; `JWT_SECRET`, `JWT_REFRESH_SECRET` and `RESTART_SECRET` kept their shipped placeholders. Then `docker compose -p lum900proof up -d --wait`:

```text
[entrypoint] Seeded librechat.yaml from librechat.coldstart.yaml
[entrypoint] Generated JWT_SECRET
[entrypoint] Generated JWT_REFRESH_SECRET
[entrypoint] Generated RESTART_SECRET
[entrypoint] Secrets saved to .env — active on next restart.
[entrypoint] ownership repair: 7 entries re-owned to 1000:1000 in 0s
[entrypoint] Dropping privileges to uid 1000 gid 1000
1000:1000 664 .env
1000:1000 644 config/librechat.yaml
JWT_SECRET / JWT_REFRESH_SECRET / RESTART_SECRET: replaced (64 chars each); placeholder-valued keys left: 0
after `docker compose restart orchestrator`: healthy; "Generated JWT_SECRET" logged once in total (no second rotation)
```

### 10. Re-confirmed in passing (already proven in LUM-887)

`docker compose port orchestrator 8000` → `127.0.0.1:18000`. `curl -m 3 http://<host LAN IP>:18000/healthz` → `Failed to connect … rc=7`. Loopback → `200`. `lumogis-web` `id -u` → `101`, and Caddy `/` → `200`.

### 11. `scripts/integration-public-rc.sh full-cycle`: not run

The script cannot target an isolated project without touching the dev stack:

- `_rc_preflight_host_ports` checks host ports `6333 6334 8000 <qdrant port>`. For any port held by a container outside the RC project, it runs `docker stop` on that container. On this host `127.0.0.1:6334` belongs to `lumogis-dev-qdrant-1`, so the script would stop the dev stack's Qdrant.
- The seed, model-pull and recreate steps only run when the project is `lumogis-test`.
- The pytest phase targets `http://127.0.0.1` (port 80) and `http://127.0.0.1:8000`, and neither can be changed.

Renaming the project or changing ports would mean editing the script, and the result would no longer prove the script itself. It is left for the maintainer (below).

## Findings

### F1: `make update` stops at `docker compose pull` on a default install (product bug, pre-existing)

- **What happens.** `scripts/update/update.sh` runs a bare `docker compose pull`. In `docker-compose.yml`, `qdrant` has both `build: ./docker/qdrant` and `image: lumogis-qdrant:v1.14.1`, a local-only tag. Docker Compose v5.6.1 tries to pull that tag, gets `pull access denied for lumogis-qdrant`, and exits non-zero.
- **Effect.** Under `set -euo pipefail`, `make update` dies before it rebuilds the backup image, rescues captures or restarts. The stack keeps running on the old images and nothing is lost. But the LUM-892 update path (rescue + backup rebuild) never runs through `make update` on a default compose install.
- **Workaround that worked.** `docker compose pull --ignore-buildable`. The second run completed with exit 0.
- **Not caused by LUM-887 or LUM-892.** The `build:` + local `image:` pair predates them (`5cabb455`).
- **Where to look.** `scripts/update/update.sh`, the `docker compose pull` line. `--ignore-buildable` (or `--ignore-pull-failures`) is the likely fix, plus a test.
- **Older Compose.** Not checked whether older Compose v2 releases only warned here.

### Observations (no assertion failed)

- **O1: `make update` builds nothing except the backup image.** On a source checkout, `docker compose pull` skips `orchestrator`, `lumogis-web` and `stack-control` (`Skipped No image to be pulled`). After `git pull`, `make update` therefore restarts on the old orchestrator image. Source installs need `make build`, which runs the same rescue, or a build before `make update`, as done here.
- **O2: rollback pins on a source install.** `capture_rollback_state` records the running container's image by tag. For local builds the tag has no repo digest, so it resolves to whatever the tag points at *now*. In this run the new images were built before `make update`, so `.lumogis-state/previous-images.txt` pinned the **new** orchestrator image (`cc17cc20…`), not the old one the container was running (`408afa84…`). `make rollback` would not have restored the old image. This follows from O1 and is pre-existing.
- **O3: inbox files dropped while the watcher is off are not picked up.** `before-upgrade-note.txt` was dropped while `INBOX_OWNER_USER_ID` was unset. It was not ingested after the watcher started, because event mode has no start-up scan. It is still in the backup `files/` store.
- **O4: unidentified entries in the second-boot repair.** The 5 entries re-owned on the second boot were not identified individually; they were outside `backups/snapshots/`, which stayed `0:0`. `backups/.backup.lock`, created by the root backup run, stays `0:0`, which matches ADR 246 (only `backups/` itself, `backup_*.zip` and `users/` are handed over there).

## Left for the maintainer

1. **Second LAN machine** (required for LUM-900 "Done"). Upgrade the daily stack first. Then, from another machine on the LAN:

   ```bash
   curl -m 3 http://<lumogis-host>:8000/healthz      # must fail to connect (refused or timeout)
   curl -m 3 -o /dev/null -w '%{http_code}\n' http://<lumogis-host>/   # Caddy still answers (expect 200)
   ```

   On the host, `docker compose port orchestrator 8000` should print `127.0.0.1:8000`. The lumogis-dev stack publishes its orchestrator on `8001`, so use `:8001` there.
2. **Docker Desktop (optional).** On a macOS or Windows Docker Desktop host, run a fresh clone, `cp .env.example .env`, then `docker compose up -d`, and check:

   ```bash
   docker compose logs orchestrator | grep -E 'ownership repair|Dropping privileges|WARNING'
   docker compose exec orchestrator awk '/^Uid:/{print $2}' /proc/1/status
   docker compose exec lumogis-web id -u                   # 101
   ls -ln .env ai-workspace                                # no error; owners as Desktop presents them
   ```

   The orchestrator must be healthy and must not log a FATAL.
3. **`scripts/integration-public-rc.sh full-cycle`.** Run it with the `lumogis-dev` stack stopped, or on another host, because the preflight stops containers holding 6333/6334/8000:

   ```bash
   docker compose -p lumogis-dev stop        # only if you accept the downtime
   scripts/integration-public-rc.sh full-cycle
   docker compose -p lumogis-dev start
   ```

4. **Decide on F1.** Decide on the `make update` pull failure before LUM-887/LUM-892 reach private `main`: fix it, or fold it into an existing issue.

## Teardown

- Both proof stacks were removed with `docker compose -p lum900proof down -v --remove-orphans`, and the clones were deleted, including the root-owned files, through an `alpine` container.
- The four `lum900proof-*` image tags were removed.
- Afterwards: 0 containers, 0 volumes, 0 networks and 0 images named `lum900proof`.
- `lumogis-dev`: same 10 container IDs and start times as before the run.
