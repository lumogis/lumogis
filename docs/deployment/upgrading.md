# Upgrading Lumogis

This page is for an install made from the two release files (`docker-compose.yml` and `example.env`, see the [quickstart](quickstart.md)). A git checkout updates differently: see [From a git checkout](#from-a-git-checkout).

Run every command below from the install folder, the one that holds `docker-compose.yml` and `.env`.

---

## Updating

1. **Back up first** (see [Backup and restore](#backup-and-restore)):

   ```bash
   docker compose run --rm backup /scripts/backup/backup.sh run
   ```

2. **Read the release notes** on the [Releases page](https://github.com/lumogis/lumogis/releases). Each one says whether `docker-compose.yml` or `example.env` changed (see [When the compose file changed](#when-the-compose-file-changed)).

3. **Pull the new images and restart:**

   ```bash
   docker compose pull && docker compose up -d
   ```

   The `&&` matters: `up` runs only when every image was pulled, so a failed download leaves the running version alone. Database migrations run on the orchestrator's first start, then Lumogis is back.

4. **Check it is healthy:**

   ```bash
   docker compose ps
   curl -fsS http://localhost:8000/health
   ```

If Lumogis Web does not open afterwards, run `docker compose logs orchestrator | tail -20`. A message about **data folders** means a folder is not mounted: see [Lumogis did not start](../guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right).

Updating stops Lumogis for a minute or two. Avoid the backup hour (03:00 by default): recreating the backup container stops a backup that is running.

---

## The first start after this update marks your data folders

Lumogis now writes a hidden `.lumogis-folder` file into each folder it keeps your data in (workspace, uploaded documents, capture photos and voice notes, backups) and refuses to start when a folder it marked has lost it, instead of starting empty. The first start after this update does the marking. Before it marks a folder that already holds indexed files, it checks up to 20 of the newest uploaded files in that folder. If none of them exist, Core refuses and says so: the folder really is not where Core looks (`make doctor` shows the folders Docker mounts). A refused start changes nothing. See [Lumogis did not start](../guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right) for the messages and fixes.

---

## Documents you added before this update

This update changes how Lumogis reads documents: Word tables and headings are kept, PDFs are read page by page (scanned pages are scanned one at a time), and every piece of text remembers its page. Documents you added earlier keep the old reading until they are read again. Nothing is re-read automatically, so the first start after the update does not spend an hour re-reading your library.

- **One document:** open it in **Library**, then choose **Read again**.
- **A library folder:** an admin can run a Rescan (`POST /ingest`). It reads once again every file the old version indexed and skips the rest. The start-up scan does not do this.
- **Time:** a large library is read again in slices of about five minutes that queue themselves, so an upload you make meanwhile waits a few minutes at most. On the test computer (6 CPU cores, Ollama on the same machine) Lumogis read about 600 documents an hour at most, because it paces itself to 10 files a minute; scanning a page took about half a second and the embedding model about 150 passages a second. A slower computer reads fewer.
- **A file in a library folder that cannot be read** now stays where it is (it is no longer moved to the quarantine folder) and the next Rescan tries it again.
- **Paperless documents and email attachments** are read again when they next change.

---

## A model that is missing after an update

Lumogis downloads its AI models itself, after it starts. If a model is missing when it starts (you added one to `OLLAMA_EXTRA_MODELS`, or deleted a default one), it is downloaded then, everyone sees the progress notice at the top of the page, and documents you add meanwhile wait until it finishes.

## When the compose file changed

`docker compose pull` refreshes the images, not `docker-compose.yml`, which you downloaded once. When a release note says the compose file changed:

1. Download the new one over the old (your `.env` stays as it is):

   ```bash
   curl -fsSL -o docker-compose.yml https://github.com/lumogis/lumogis/releases/latest/download/docker-compose.yml
   ```

2. Compare the new `example.env` with your `.env` and copy over any new settings you want; the defaults work without them:

   ```bash
   curl -fsSL https://github.com/lumogis/lumogis/releases/latest/download/example.env | diff .env - | less
   ```

3. Then `docker compose pull && docker compose up -d` as above.

If you forget, **Settings → Diagnostics** (turn on **Show developer tools** at the foot of the Settings menu first) shows the warning `compose_file_stale` (the file does not match the images you run), and the orchestrator log says the same at start-up.

**Never edit `docker-compose.yml`:** the next download would undo it. Put local changes in **`docker-compose.override.yml`** next to it, which Compose merges automatically. Lumogis writes the mounts for extra library folders (`INGEST_PATHS`) there itself.

---

## Turn on speech-to-text after an update

New installs from the Release files have speech-to-text on; **an update does not switch it on** for an install you already have (it is a download of about 1.1 GB and about 3.3 GB of disk, see [Speech-to-text](quickstart.md#speech-to-text)). To turn it on, download the `docker-compose.yml` of the release you run (it carries the speech engine), keep your `.env`, and add these lines to `.env`. Add `stt` to an existing `COMPOSE_PROFILES` line (for example `COMPOSE_PROFILES=stt,graph`) rather than writing a second line, which would replace the first:

```
COMPOSE_PROFILES=stt
STT_BACKEND=whisper_sidecar
STT_SIDECAR_URL=http://lumogis-stt:8000
STT_MODEL=Systran/faster-whisper-base.en
```

Then run `docker compose up -d`. Lumogis installs the speech model itself. Phones and other computers need **Settings → Home address** before the microphone works there. To turn it off again: remove `stt` from `COMPOSE_PROFILES`, set `STT_BACKEND=none`, and run `docker compose stop lumogis-stt && docker compose rm -f lumogis-stt && docker compose up -d`.

## Choosing the version

`LUMOGIS_VERSION` in `.env` decides which images Compose pulls:

| `LUMOGIS_VERSION` | You get |
| --- | --- |
| `release` (default) | The latest release; `docker compose pull` moves you to the next one |
| `0.13` | The newest `0.13.x` release |
| `0.13.0` | Exactly that release (no leading `v`) |

For a fixed build that can never change, pin each image by digest in `docker-compose.override.yml`. Each release lists its digests in `image-digests.txt`, next to the two files:

```yaml
services:
  orchestrator:
    image: ghcr.io/lumogis/lumogis-orchestrator@sha256:…
```

Every image is signed with build provenance by the public repository's workflow. To check one: `gh attestation verify oci://ghcr.io/lumogis/lumogis-orchestrator@sha256:… --repo lumogis/lumogis`.

---

## Going back

Database migrations only go forward, so going back to an older release means restoring the backup taken before you updated. Do these steps in this order: the restore runs with the release you are leaving, which knows how to empty the newer database safely.

1. Back up what you have now: `docker compose run --rm backup /scripts/backup/backup.sh run`. If anything goes wrong, or you want to come back, this snapshot holds everything up to this moment. It ends with `backup complete:` and the new snapshot's name. If it says `skipping` instead, a backup is already running (or backups are off, `BACKUP_ENABLED=false`): wait for it to finish, or switch backups on, and run this step again. If it ends with `backup saved databases only`, the snapshot still holds your databases and you can go on. If it fails in any other way, fix that before you go on (see Backup and restore below): without this snapshot, a restore that fails half way cannot be undone.
2. Find the snapshot taken **before** the update. This lists every snapshot with the release that took it:

   ```bash
   grep -H '"lumogis_version"' ai-workspace/backups/snapshots/*/manifest.json
   ```

   Names are dates (`YYYYMMDD-HHMMSS`). Pick the last one taken by the release you are going back to, not the one step 1 just made.
3. Stop Lumogis: `docker compose stop orchestrator lumogis-web falkordb lumogis-graph`.
4. Restore it, while `.env` still names the newer version:

   ```bash
   docker compose run --rm --no-deps -it backup /scripts/backup/restore.sh <YYYYMMDD-HHMMSS> --reset-schema --yes
   ```

   `--reset-schema` empties the database just before restoring, because the newer release added tables that would stop the older backup from loading. It does that only after it has found the snapshot, checked its manifest and that the database dump is the one the backup wrote, and seen that Lumogis is stopped and no backup is running. Its first line names the snapshot and the release that took it. If the restore stops before the line `emptying the database`, nothing has changed. After that line, the database restore can take several minutes and prints nothing: do not interrupt it. If it answers `Usage: restore.sh <snapshot-dir> [--yes]`, the backup image you ran does not know `--reset-schema`, and nothing has changed. Either `.env` already names the older version (put the newer one back and run this step again), or the release you are leaving is older than this procedure: then follow § Going back in that release's own `docs/deployment/upgrading.md` (`https://github.com/lumogis/lumogis/blob/v<version>/docs/deployment/upgrading.md`), and before its `psql` step check the snapshot with `docker compose run --rm --no-deps backup /scripts/backup/verify.sh /backups/snapshots/<YYYYMMDD-HHMMSS> && echo snapshot ok`, which must end with `snapshot ok`. If it fails after it emptied the database, restore the snapshot from step 1 the same way, and you are back where you started. `restore finished with damaged files` is not such a failure: the database is back, and the lines above it list the files the snapshot could not bring back.
5. Set the previous version in `.env`, for example `LUMOGIS_VERSION=0.12.0`, and download that release's `docker-compose.yml` (`https://github.com/lumogis/lumogis/releases/download/v0.12.0/docker-compose.yml`) if the compose file changed in between. When you want updates again, set it back to `LUMOGIS_VERSION=release`.
6. `docker compose pull && docker compose up -d`.

Going back without a restore is not supported: an older orchestrator may not understand a database a newer one migrated.

---

## Backup and restore

The `backup` service runs a snapshot every night (03:00, `TZ` in `.env`) into `BACKUP_HOST_DIR` (default `./ai-workspace/backups`) and keeps a week of daily and a month of weekly snapshots. What is and is not covered, and how the files are stored: [Backup and restore](../guides/backup-restore.md).

| What | Command |
| --- | --- |
| Back up now | `docker compose run --rm backup /scripts/backup/backup.sh run` |
| List snapshots | `ls ai-workspace/backups/snapshots/` |
| Restore one | `docker compose stop orchestrator lumogis-web falkordb` then `docker compose run --rm --no-deps -it backup /scripts/backup/restore.sh <YYYYMMDD-HHMMSS> --yes`, then `docker compose up -d`. Stop FalkorDB first even when the graph is off (the command then skips it): a running FalkorDB would save its graph over the restored one, and `--no-deps` keeps `run` from starting it again. |

Keep a copy of `.env` somewhere safe as well: the backup does not include it, and it holds the key that decrypts saved passwords.

---

## Running Compose from somewhere else

The release `docker-compose.yml` tells the restart service where the install lives through `${PWD}`, the folder Compose runs in. Always run it from the install folder. If you start Lumogis from elsewhere (`docker compose -f /path/to/docker-compose.yml`, Portainer, a systemd unit), set the working directory or `PWD` to the install folder, or restarts from **Settings** cannot find it. Files Lumogis writes stay owned by your user: it runs as the owner of the install folder.

---

## From a git checkout

A checkout's `docker-compose.yml` builds the Lumogis images from the source:

```bash
git pull && make update
```

`make update` records the running images for `make rollback`, pulls the images it does not build, rebuilds the Lumogis images, copies capture media and the stop-entities list out of the old container, restarts and checks health. `make backup` and `make restore SNAPSHOT=<YYYYMMDD-HHMMSS>` run the commands above.

`make update` keeps the images it replaces (tagged `lumogis-rollback/…`) until the next successful update, so `make rollback` works offline. They take about as much disk as the current Lumogis images; `docker image prune -a` deletes them. The `lumogis-rollback/<project>/<service>:<time>` names are made by `make update` on purpose; leave them while you may still need `make rollback`.

- If an update fails its health check and you run `make update` again while the stack is still unhealthy, the rollback still goes back to the version from before the first attempt, and the update says so on its last line. If the stack became healthy in the meantime (a slow first start), the next update records the images running then.
- After a rollback past the chat-tools update (migration 094), a chat with more than one version of a message shows all its versions in order of writing until you update again; no data is lost, and new messages are still attached correctly.
- Rollback also returns Postgres and Qdrant to their previous images. If the update changed their version, restore the backup after the rollback (`make restore`).
- A `docker compose build` without `up` leaves the running containers on images that no longer exist. `make update` then stops and tells you to run `make build` first.

**The graph overlay was renamed.** `docker-compose.premium.yml` is now `docker-compose.graph.yml`. If your `.env` lists it in `COMPOSE_FILE`, `make update` changes the name for you and keeps a copy of the old file as `.env.bak-<time>`. If you update another way, change it in `COMPOSE_FILE` yourself; until then Compose stops with a "no such file" error. If you check out an older version again, change the name back first.

### Moving a git checkout to the two release files

The release files cover the default stack. Installs that use LibreChat (`COMPOSE_PROFILES=librechat`) or the GPU or LiteLLM overlays stay on a checkout for now.

0. Bring the checkout to the current release first: `git pull && make update`. This copies capture media and the stop-entities list out of the old orchestrator container, which `docker compose down` would delete.
1. Back up: `make backup`.
2. In a **new** folder, download the two files ([quickstart](quickstart.md), step 2), but do not start yet.
3. Copy your old `.env` over the downloaded one. Keep `COMPOSE_PROJECT_NAME` (default `lumogis`), so the new install reuses the same database and index volumes. Remove `COMPOSE_FILE`, unless it names only files you carry over.
4. Point `WORKSPACE_HOST_DIR`, `FILESYSTEM_ROOT` and `BACKUP_HOST_DIR` at the old folders, for example `WORKSPACE_HOST_DIR=/home/me/lumogis/ai-workspace`, or move those folders into the new one.
5. Copy `docker-compose.override.yml` if you have one.
6. In the old folder run `docker compose down`, then in the new folder `docker compose up -d`.
