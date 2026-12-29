# Troubleshooting

Find what you see, try the most likely fix first. Commands run in the folder that holds `docker-compose.yml`. Each entry says what you see, what to check, and the fix. If it does not help, `docker compose logs <service> | tail -50` shows what a service last said, and the [help page](../help.md) lists where else to look.

---

## Lumogis did not start: a data folder does not look right

**Symptoms:** Lumogis Web does not open, says it cannot reach Lumogis, or says **Lumogis has not started yet**. `docker compose logs orchestrator | tail -20` shows a message like:

```
STARTUP FAILED: Lumogis will not start because these data folders do not look like the ones it was using:
- Uploaded documents (/workspace/uploads): its marker file .lumogis-folder is gone. Set by WORKSPACE_HOST_DIR.
```

**What it means:** Lumogis writes a small hidden file, `.lumogis-folder`, into each folder it keeps your data in (workspace, uploaded documents, capture photos and voice notes, backups, and the inbox when it is somewhere else) and remembers that it did so. If a folder it marked has lost that file, the folder is almost certainly not the one Lumogis was using: a disk or network share that is not mounted, a bind to the wrong path, or a restore that brought back only part of Lumogis. Starting anyway would show an empty library and report every file as missing. Nothing has been changed by the refused start.

**Backups wait too.** While a data folder is not in place, the nightly backup does not run either (`docker compose logs backup` says why), so it cannot replace your good backups with copies of an empty folder. After the fix the next backup runs as usual; until then Settings → Health and backups says the last backup is old.

**Fixes:**

- **A disk or folder is not mounted.** Mount it, check the variable named in the message (`WORKSPACE_HOST_DIR`, `BACKUP_HOST_DIR`, …) in `.env`, and run `docker compose up -d`. In a checkout of the Lumogis repository, `make doctor` also shows where each folder is expected and whether its marker is there.
- **"belongs to a different Lumogis database".** The folder holds data from another Lumogis. If you are restoring, finish the restore first (database and files together, see [Backup and restore](backup-restore.md)).
- **"the database lists N files here but none of the M checked exist".** The first start after an update checks up to 20 of the newest uploaded files. If none are there, the folder is not where Lumogis looks. If you removed those files yourself on purpose, use the override below.
- **"cannot read or write it".** Fix the folder's owner (the message names the user id Lumogis runs as). The override cannot fix this.
- **You are starting these folders fresh on purpose** (a new empty disk, a deliberate reset): add `LUMOGIS_MOUNT_CHECK_RESET=<ids>` (the folder ids from the message, or `all`) to `.env`, run `docker compose up -d` once, then **remove the line again**. It re-marks only the folders that would otherwise refuse, and Settings → Health and backups shows a warning while it is set.
- **A folder inside the container itself** (`CAPTURE_MEDIA_ROOT` or `LUMOGIS_UPLOADS_PATH` pointing somewhere that is not a mounted volume) is marked at the first start and refused after the container is recreated, because its files really are gone. Mount it.

---

## Lumogis Web doesn't open

**What you see:** the browser says it cannot connect, or the page never loads.

**Check:**

- **Docker is not running.** `docker version` shows a **Client** section but no **Server** section, or an error. Start Docker Desktop (or `sudo systemctl start docker` on Linux), then `docker compose up -d`.
- **Lumogis is still starting.** `docker compose ps` shows services as `starting` or `unhealthy`. The first start takes several minutes while models download (see [The first download seems stuck](#the-first-download-seems-stuck)).
- **Port 80 is in use** by something else on this computer. `docker compose ps` shows `caddy` not running, or `docker compose up` printed `address already in use`. See **Port already in use** in the [quickstart's Common errors](../deployment/quickstart.md#common-errors).
- **Core refused to start.** `docker compose logs orchestrator | tail -20` mentions **data folders**: see [Lumogis did not start](#lumogis-did-not-start-a-data-folder-does-not-look-right) above. The page that says **Lumogis has not started yet** appears after two and a half minutes of no answer, whatever the reason; the log names it.

**Fix:** start Docker, wait for `docker compose ps` to show **healthy**, then open `http://localhost` on the computer that runs Lumogis.

**Still stuck?** `docker compose logs caddy orchestrator | tail -50`.

---

## The first download seems stuck

**What you see:** Lumogis opens but the AI does not answer yet, or the first page says it is downloading its AI models.

**Check:**

- **The size.** With Gemma 4 12B the first download is about **14 GB** (worked out from the model sizes, not measured). Without it, about **7 GB** on Intel/AMD and about **6 GB** on ARM (worked out from images measured 2026-11-24 and the model sizes): the Lumogis images, Ollama, the speech engine and three models. The 7 GB take about 40 minutes at 25 Mbit/s, 10 minutes at 100 Mbit/s and 2 minutes at 500 Mbit/s, plus a few minutes to unpack.
- **Progress.** Lumogis Web opens straight away and shows the model download on its first page (and, once you are signed in, in a notice at the top of every page). `docker compose up -d` no longer waits for the models. `docker compose logs -f ollama orchestrator` shows each model as it downloads (`event=ollama_model_install` in the orchestrator log).
- **Disk space.** You need at least 35 GB free with Gemma 4 12B, or 30 GB without it; "not enough free disk space" on the first page means the AI model does not fit. `df -h` shows it; in Docker Desktop, check the disk limit in its **Settings → Resources**.
- **Documents you added meanwhile** wait and are read once the models are there. If the download keeps failing, they wait for up to two hours, then Lumogis reads them without the chat model, which means no names are picked out of them. Once the model is present, read such a document again from **Library** (re-ingest).
- **The network.** Your computer must reach `registry.ollama.ai`, `ghcr.io` and `huggingface.co` over HTTPS. A work network, VPN or proxy that blocks one of them stops that part of the download.

**Fix:** free disk space or fix the network. Lumogis tries again every few minutes and downloads resume where they stopped; `docker compose up -d` also restarts it. To pull the models by hand:

```bash
docker compose exec ollama ollama pull nomic-embed-text
```

On a computer that runs Gemma 4 12B, also `docker compose exec ollama ollama pull gemma4:12b-it-qat`.

**Still stuck?** `docker compose logs ollama | tail -50`.

---

## The AI isn't answering

**What you see:** chat spins, shows an error, or search says the embedding model is not ready.

**Check:**

- **No AI model.** "No AI model can answer yet" means this home has no local AI model and no online AI it may use. See [Without a local model](../deployment/quickstart.md#without-a-local-model).
- **A model is still downloading.** `docker compose logs orchestrator | grep ollama_model_install`, and **Settings → AI models** → **Models on this computer** shows which models are present.
- **Not enough memory.** Lumogis needs 8 GB. The local AI model, Gemma 4 12B, needs 32 GB and an NVIDIA graphics card (see [GPU setup](gpu-setup.md)). With Docker Desktop, Docker needs at least 8 GB: on a Mac set it in **Settings → Resources**; on Windows with WSL 2 the file `.wslconfig` decides ([Docker Desktop memory](gpu-setup.md#docker-desktop-memory)). A model you add yourself may need more: see [Change to Gemma 4 12B later](../deployment/quickstart.md#change-to-gemma-4-12b-later-optional).
- **A cloud model is switched off by your privacy choice.** **Settings → Privacy** shows the privacy level, which decides whether online models are allowed.
- **"Embedding model not ready".** Search and adding documents answer with an error until `nomic-embed-text` is on the computer.

**Fix:** for the embedding model, pull it, then restart Lumogis's core service:

```bash
docker compose exec ollama ollama pull nomic-embed-text
docker compose restart orchestrator
```

An admin can also add it on **Settings → AI models** (Models on this computer).

**Still stuck?** `docker compose logs orchestrator | tail -50`.

---

## It's slow

**What you see:** answers take a long time, or the computer struggles while Lumogis works.

**Check:**

- **Memory and model size.** A model that is too big for the computer swaps to disk and slows down. **Models on this computer** shows whether a model fits.
- **No graphics card.** Lumogis runs on the CPU. An NVIDIA card makes answers much faster and decides which model a new install uses: see [GPU setup](gpu-setup.md).
- **First indexing.** Many documents take time the first time. Search works on what is already indexed while the rest finishes.

**Fix:** close other heavy programs, delete or stop using a model that is too big, and give indexing time. If a GPU is installed but not used, see [GPU not detected by Docker](#gpu-not-detected-by-docker).

**Still stuck?** `docker compose logs orchestrator | tail -50`.

---

## My phone can't reach Lumogis

**What you see:** Lumogis opens on the computer but not on a phone or another computer, or the microphone and "install app" do not work.

**Check:**

- **Use the computer's network address, not `localhost`.** `localhost` always means the device you are typing on. Use the computer's name or its IP address on your network.
- **Same Wi-Fi.** The phone must be on the same network as the computer.
- **The computer's firewall** must allow port 80 (and 443 if you use a secure address).
- **Microphone, installing the app and notifications** need a secure (HTTPS) address, which browsers require. An admin turns it on in **Settings → Home address**: see [Secure address at home](../deployment/remote-access.md#secure-address-at-home).

**Fix:** open the network address on the phone. For the microphone or the installed app, set up the secure address.

**Still stuck?** `docker compose logs caddy | tail -50`, and [Remote access](../deployment/remote-access.md).

---

## A mailbox doesn't sync

**What you see:** a mailbox shows an error, or no new mail arrives.

**Check:** the mailbox's health line in **Settings → Email** (Mailboxes) says what failed. Most often it is a wrong password (use an app password where your provider needs one) or a sign-in that has expired. For Outlook and Gmail sign-in, see [OAuth email setup](../operators/oauth-email-setup.md).

**Fix:** correct the password or sign in again in **Settings → Email** (Mailboxes).

### The form said it won't sync until an admin restarts Lumogis

A default install never shows this. It appears when the household has tightened which outside addresses Lumogis may contact. Two cases:

- **"restricts outbound connections at start-up".** The outbound ceiling (`LUMOGIS_FF_EGRESS_GUARD_CEILING`) fixes its list of allowed addresses when Lumogis starts. After the member finishes adding the mailbox, an admin runs `docker compose restart orchestrator`.
- **"automatic updates to the outbound connection rules are switched off".** `LUMOGIS_EGRESS_ALLOW_WATCH=0` is set for the outbound proxy, so it does not notice new mailboxes. An admin runs `docker compose restart egress-proxy`, or better removes that `=0` setting so the proxy picks up new mailboxes by itself.

**Still stuck?** `docker compose logs orchestrator | tail -50`.

---

## Windows: Docker Desktop or WSL problems

**What you see:** Docker Desktop will not start, says WSL is missing, or Lumogis is very slow on Windows.

Windows 10 and 11 with Docker Desktop on WSL 2 **should work, but the release checks do not test Windows**, so expect to do some of the setup yourself.

**Check:**

- **WSL 2 is installed and Docker Desktop uses it.** In a PowerShell window, `wsl --status` shows the default version; Docker Desktop's **Settings → General** has **Use the WSL 2 based engine**.
- **Virtualisation is on** in the computer's firmware (BIOS/UEFI). Without it, WSL 2 and Docker Desktop cannot start.
- **Memory.** Lumogis needs about 8 GB for Docker. With WSL 2, Docker Desktop has no memory slider: the file `.wslconfig` in your user folder decides ([Docker Desktop memory](gpu-setup.md#docker-desktop-memory)).
- **`invalid volume specification` when you start Lumogis:** you ran the commands in PowerShell, from a Windows folder, which Lumogis can't start from. Use an Ubuntu window and keep the folder inside Ubuntu ([quickstart](../deployment/quickstart.md#windows-the-ubuntu-way)).
- **Where the install folder lives.** Keep the folder with `docker-compose.yml` inside the WSL file system (for example under your Linux home folder), not on `C:\`. It is much faster.

**Fix:** install or update WSL (`wsl --install`), restart Windows, start Docker Desktop, then `docker compose up -d`.

**Still stuck?** Docker Desktop's own troubleshooting pages cover its start-up problems.

---

## Advanced

### Qdrant or Postgres unreachable at start-up

**What you see:** the orchestrator exits at once with `STARTUP FAILED: <backend> is unreachable`.

Qdrant and Postgres are required: Lumogis will not start without them. On a clean start Compose waits for both to be healthy, so this usually means one of them is unhealthy.

- `docker compose ps` shows which service is not healthy.
- `docker compose logs <service> | tail -50` shows why.
- `docker compose up -d` restarts the stack. Services restart automatically (`restart: unless-stopped`).

### Qdrant vector dimension mismatch

**What you see:** Qdrant returns `{"status": "error", "result": null}` on search or save after you changed the embedding model.

The search index is built for one vector size. When the same model behaves differently (a newer Ollama, another model of the same size), Lumogis renews the index by itself; **Settings → Health and backups** shows how far it is. It can't convert the index to a model with another size, and says so there, so choose such a model before you add content. **Don't delete the search index** (the `qdrant_data` volume): chats, notes, memories, uploads and mail would not come back into search.

1. In `.env`, set `EMBEDDING_MODEL` back to what it was. If `.env` never named one, use `nomic-embed-text`. (The repair in `make doctor` could write `BAAI/bge-small-en-v1.5` there in earlier versions.)
2. Run `docker compose up -d`. A plain restart does not read `.env` again.

Everything indexed before the change is found again. What you added while the other model was set may be missing from search:

- A library file whose reading failed is read again by an admin **Rescan**.
- One of your own documents: open it in **Library** and choose **Read again**.
- Chats, notes, memories and mail can't be read again yet.

**If you deleted the search index already,** put the old model back (steps 1 and 2), then restore the last snapshot taken **before** you deleted it. A later snapshot holds an empty index. This also takes the database back to that moment: **everything saved since is gone from Lumogis**, so weigh that up first. Follow [Upgrading § Going back](../deployment/upgrading.md#going-back), steps 1, 3 and 4, then `docker compose up -d`. Step 1 backs up what you have now, and restoring that snapshot undoes the restore.

### GPU not detected by Docker

**What you see:** the computer has an NVIDIA GPU, but containers cannot use it.

- `nvidia-container-toolkit` must be installed and the Docker service restarted afterwards. See the [NVIDIA Container Toolkit install guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/install-guide.html).
- Check with `docker run --rm --gpus all nvidia/cuda:12.0-base nvidia-smi`.
- `nvidia-smi` on the computer shows the driver version, which must support the CUDA version in the image.

A GPU is optional: see [GPU setup](gpu-setup.md).

### Turning the knowledge graph on, or a restart, fails (stack-control and the Docker socket)

**What you see:** `permission denied while trying to connect to the docker API at unix:///var/run/docker.sock` in `docker compose logs stack-control`, or an error from the button that turns the knowledge graph on or restarts a service.

The `stack-control` service must mount the computer's Docker socket. Its start-up script reads the socket's group and adds its user to it, so restarts work on Linux and Docker Desktop without setting `DOCKER_GID` in `.env`.

- Confirm `docker-compose.yml` still has `- /var/run/docker.sock:/var/run/docker.sock` for `stack-control`.
- Recreate the service after an update: `docker compose up -d --force-recreate stack-control`. (In a source checkout, `docker compose build stack-control` first.)
- With a custom socket path, mount it at `/var/run/docker.sock` inside the container.
