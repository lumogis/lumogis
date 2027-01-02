# First-run quickstart

Install Lumogis from the published images in an empty folder, start it with Docker Compose, and confirm it is healthy. You need two downloaded files and no source code. Updating later is two commands: see [Upgrading](upgrading.md).

---

## Prerequisites

- **Operating system:** Linux (Docker Engine + Compose v2); macOS on Apple Silicon or Intel with Docker Desktop; Windows 10/11 with Docker Desktop on WSL 2, which should work, but the release checks test Linux only ([Windows: Docker Desktop or WSL problems](../guides/troubleshooting.md#windows-docker-desktop-or-wsl-problems)). Intel/AMD (x86-64) and ARM (arm64) both work.
- **Memory:** 32 GB recommended; Lumogis installs from 8 GB. With less than 32 GB, or without an NVIDIA graphics card (so on Macs too, which we have not tested), it has no local AI model: see [which model you get](#pull-the-default-ollama-model). Docker Desktop gives Lumogis only part of that: see [Docker Desktop memory](../guides/gpu-setup.md#docker-desktop-memory) for a Mac and for Windows. A computer with 8 GB in all is slow and has little to spare.
- **Graphics card:** an NVIDIA card with 12 GB is recommended, [switched on](../guides/gpu-setup.md) before the first start.
- **Disk:** at least **35 GB free** with Gemma 4 12B, or **30 GB** without it, plus room for your documents and backups.
- **First download:** about **14 GB** with Gemma 4 12B, worked out from the model sizes, not measured. Without it, about **7 GB** on Intel/AMD (about 6 GB on arm64), also worked out: the Lumogis images, Ollama, the speech engine and three models. The 7 GB take about 40 minutes at 25 Mbit/s or 10 minutes at 100 Mbit/s, plus a few minutes to unpack. (Images measured 2026-11-24 for 0.13.1 plus the speech engine; the model sizes are added to them. Later releases are about the same.) If it seems stuck, see [The first download seems stuck](../guides/troubleshooting.md#the-first-download-seems-stuck).
  <!-- Re-measure when a release changes the images or default models. Method (2026-11-24): `docker buildx imagetools inspect --raw <ref>` for every image in the release compose, then the amd64/arm64 manifest; sum `.layers[].size` with each layer digest counted once; add the models every install downloads (nomic-embed-text, faster-whisper-small.en, the Kokoro voice). On amd64: 5.78 GB images (2026-11-24) + 1.10 GB models (0.27 + 0.49 + 0.34, the last two 2026-12-27), about 7 GB. -->

Before you start, open a **new** terminal and check that Docker answers:

```bash
docker version
docker compose version
```

Both should print version information, and `docker version` should show a **Server** section (Docker is running). If it shows no **Server** section, Docker is not running: start Docker Desktop (or `sudo systemctl start docker` on Linux) and try again. On a Mac, if the shell says `command not found: docker` after installing Docker Desktop, start Docker Desktop once, then open a new terminal. If it is still not found, Docker Desktop installed its commands in your home folder: add them to your shell with `echo 'export PATH="$HOME/.docker/bin:$PATH"' >> ~/.zprofile` and open a new terminal, or choose **System** under Docker Desktop **Settings → Advanced**.

---

## Windows

### Windows: the Ubuntu way

**On Windows,** use an Ubuntu window: run `wsl --install` in PowerShell once, restart, switch on **Settings → Resources → WSL integration** for Ubuntu in Docker Desktop, open Ubuntu and use the commands in [Quick start](#quick-start-4-steps). Keep the folder inside Ubuntu, not on `C:\`.

---

## Quick start (4 steps)

1. **Make a folder for Lumogis and go into it**

   ```bash
   mkdir -p ~/lumogis && cd ~/lumogis
   ```

   Your documents, uploads and backups live in folders next to the two files (`lumogis-data/`, `ai-workspace/`), unless you point them elsewhere in `.env`.

2. **Download the two files from the latest release**

   ```bash
   curl -fsSL -o docker-compose.yml https://github.com/lumogis/lumogis/releases/latest/download/docker-compose.yml
   [ -f .env ] || curl -fsSL -o .env https://github.com/lumogis/lumogis/releases/latest/download/example.env
   ```

   (`wget -O docker-compose.yml …` works too, or download both from the [Releases page](https://github.com/lumogis/lumogis/releases/latest) and save `example.env` as `.env`, unless you already have one.)

   An existing `.env` is never downloaded over: it holds the key for your saved passwords.

   No edits are required. Sign-in is on, and Lumogis generates its secrets on the first start and saves them in `.env`. **Create the admin account straight after you start Lumogis (step 4).** Until you do, anyone who can reach this computer can create it. See [Sign-in](#sign-in).

3. **Start Lumogis**

   ```bash
   docker compose up -d
   ```

   Compose pulls the published images; nothing is built. First boot can take several minutes (image pull, database set-up, Ollama model downloads). Run Compose from this folder: it tells the restart service where the install lives.

4. **Open the UI**

   Open **http://localhost/** (Caddy → Lumogis Web) **now** and create the admin account: enter an email and a password (at least 12 characters) twice. You are signed in as the household admin, and an empty chat links to adding your first documents. If you see a sign-in page instead of **Create the admin account**, someone else created the admin first: see [If someone else created the admin account first](#if-someone-else-created-the-admin-account-first).

   Orchestrator API/Swagger is also available at **http://localhost:8000/docs** if you need it, on the host only: port 8000 is published on `127.0.0.1` and is not reachable from other machines. Use the Caddy URL (port 80) from other devices.

   **Runs as:** the orchestrator runs as the owner of the install folder, so files it writes in `.env` and `ai-workspace/` belong to you. Set `LUMOGIS_RUN_UID` / `LUMOGIS_RUN_GID` in `.env` to choose another user (`0` keeps root). Under rootless Docker, Podman or a user-namespace remap nothing changes. `docker compose exec orchestrator ...` still enters as root.

**Updating:** `docker compose pull && docker compose up -d`, from the same folder. Take a backup first and read the release notes: [Upgrading](upgrading.md). When they say `docker-compose.yml` changed, [download it again](upgrading.md#when-the-compose-file-changed) first.

**Staying on one version:** set `LUMOGIS_VERSION=0.19.0` (no leading `v`) in `.env`. The default, `release`, follows the latest release.

### For contributors: run from a git checkout

To change Lumogis, or to use LibreChat or the LiteLLM overlay (not in the release files yet), run from the source instead. The repository's `docker-compose.yml` **builds** the Lumogis images from your checkout; it needs Git and, for `make`, GNU Make.

```bash
git clone https://github.com/lumogis/lumogis
cd lumogis
[ -f .env ] || cp .env.example .env
docker compose up -d
```

Update a checkout with `git pull && make update`. To pull the published images while keeping the checkout, set **`COMPOSE_FILE=docker-compose.yml:docker-compose.ghcr.yml`** in `.env` (see the comments at the top of `.env.example`).

---

## Pull the default Ollama model

Lumogis downloads its AI models itself, after it starts, so `docker compose up -d` returns at once and Lumogis Web opens straight away:

- **`nomic-embed-text`**: the search model (`EMBEDDING_MODEL` in `.env`), about 0.3 GB, downloaded first so search and reading documents work early
- **Gemma 4 12B** (`gemma4:12b-it-qat`, 7.2 GB), the local chat model, only when Lumogis finds 32 GB of memory and an NVIDIA graphics card that is switched on ([GPU setup](../guides/gpu-setup.md)). No other computer gets a chat model.

Recommended: 32 GB of memory and an NVIDIA graphics card with 12 GB. Lumogis then uses Gemma 4 12B, its local AI model. A card with 8 GB should be enough; that is calculated, not tested. Lumogis also installs on smaller computers (from 8 GB of memory, no graphics card), but then has no local AI model: documents and search work, and chat needs an online AI.

With a graphics card, [switch it on](../guides/gpu-setup.md) before the first start, or at the latest before you create the admin account: on a computer with 32 GB of memory Lumogis then chooses Gemma 4 12B by itself. To choose the download list yourself, set `OLLAMA_EXTRA_MODELS` in `.env` (see `.env.example` on GitHub).

The first page shows what is downloading, how far it is and roughly how long until chat is ready; after you sign in, the same notice shows at the top of every page until it finishes. Documents you add meanwhile wait and are read once the models are there. Watch progress in the logs too:

```bash
docker compose logs -f orchestrator
```

(look for `event=ollama_model_install`). If the download fails, Lumogis tries again every few minutes. You can also pull the models by hand:

```bash
docker compose exec ollama ollama pull nomic-embed-text
```

For Gemma 4 12B, on a computer that can run it:

```bash
docker compose exec ollama ollama pull gemma4:12b-it-qat
```

Or use **Settings → AI models** → **Models on this computer** in Lumogis Web (admins).

### Without a local model

On a computer without Gemma 4 12B, chat needs one of these:

- **An online AI.** Add its key under **Settings → AI models**, and allow online AI under **Settings → Privacy**: Lumogis starts at **Local only**, and nothing goes online until you change that. **Auto** then answers online. Passages from your documents and your saved facts can go with a question; emails, photos and memories are not sent with it.
- **A local model you choose.** Add one under **Models on this computer** and make it the household's default under **New chats start with**. Its answers can be much worse than Gemma's; we have not tested it.

With neither, documents and search still work.

### Change to Gemma 4 12B later (optional)

An admin can change to Gemma 4 12B under **Settings → AI models**: press **Download**, then **Use as the standard model**. It works with speakers, and background jobs (summaries, entity extraction, email sorting) use it too. It needs 32 GB of memory and an NVIDIA graphics card with at least 8 GB; 12 GB is better. Lumogis lets you choose it on a smaller computer too, but answers can then be very slow or fail.

If this household chose its own default model for new chats, that model keeps deciding new chats, **Auto** and speakers. The page says so and has a button that moves the default too.

Other models can be added in the same place (Models on this computer; each shows whether it fits this computer) and picked in the chat's model picker.

---

<a id="turn-on-sign-in"></a>

## Sign-in

Lumogis always asks for sign-in, also when you are the only person using it. There is nothing to switch on and nothing to type into `.env`.

1. **The first admin.** The first person to open Lumogis in a browser sees **Create the admin account**. They enter an email (an ordinary address such as `name@example.com`; names ending in `.local` or `.test` are not accepted) and a password of at least 12 characters, twice, and are signed in as the household admin. This can be done only once. **Do it straight after `docker compose up -d`:** until the admin exists, anyone who can reach this computer can create it. Lumogis logs a reminder every five minutes while it waits (`docker compose logs orchestrator`).
2. **Invite the household.** Open **Settings → Members and invites** and create an invite link for each person. Open Lumogis at the computer's network address (for example `http://192.168.1.20`), not at `localhost`, so the links you copy work on other devices. Phones and laptops on your home network can sign in over plain HTTP at that address.
3. **`.env` holds generated secrets, so keep a copy.** On the first start Lumogis writes `AUTH_SECRET`, the refresh secret and `LUMOGIS_CREDENTIAL_KEY` into `.env`. The credential key decrypts the passwords you save in Lumogis (for example for email): if you lose it, saved passwords cannot be read and must be entered again. Keep a copy of `.env` with your backups (see [Backup and restore](../guides/backup-restore.md)), and keep the file readable only by you. Lumogis never replaces a secret that is already set.
4. **A lost admin password.** Another admin can reset it from **Settings → Members and invites**. If you are the only admin, run `python -m scripts.reset_password` from the `orchestrator/` directory inside the container (`docker compose exec orchestrator python -m scripts.reset_password`); see the script's docstring.
5. **Sign-in cannot be turned off.** `AUTH_ENABLED` in `.env` is ignored; the line is there only for older versions. If you used Lumogis without sign-in before, see [If you used Lumogis without sign-in](upgrading.md#if-you-used-lumogis-without-sign-in).
6. **A public name or a tunnel.** Lumogis accepts the address in the browser, so you do not need to set an address. To create the admin through a public name or a tunnel, set `LUMOGIS_PUBLIC_ORIGIN` in `.env` first, or create the admin at the computer's network address. Email password reset and emailed links also need `LUMOGIS_PUBLIC_ORIGIN`.

Scripted installs can still set `LUMOGIS_BOOTSTRAP_ADMIN_EMAIL` and `LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD` (or `LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD_FILE`) in `.env`: the admin is then created at start and the setup page never appears.

### If someone else created the admin account first

If you open Lumogis and see a sign-in page instead of **Create the admin account**, and you did not create the admin, someone else on your network got there first. Remove the install and start again:

1. Stop Lumogis and delete its data volumes: `docker compose down -v`.
2. Delete the install's `ai-workspace/` folder (and `lumogis-data/` if you let Lumogis create it), because files could have been uploaded.
3. Delete `.env` and copy it again (`cp .env.example .env` from a checkout, or download `example.env` as `.env` again), so new secrets are generated.
4. Run `docker compose up -d`, then open Lumogis straight away and create the admin account.

For reaching Lumogis safely from outside your network, see [Remote access](remote-access.md).

---

<a id="speech-to-text"></a>

## Speech-to-text

The **Dictate** button in chat and in the email composer turns speech into text. In an install from the Release files it is **on from the first start**: the files carry a small speech engine (Speaches, MIT-licensed, running on your computer) and `example.env` switches it on with `COMPOSE_PROFILES=stt`. Audio never leaves your computer.

**Where the microphone works.** Browsers give a page the microphone only over HTTPS or at `localhost`. On a new install that means **on the install computer, at `http://localhost`**. On phones and other computers, Dictate works once **Settings → Home address** is on ([Secure address at home](remote-access.md#secure-address-at-home)). Until then, on a plain `http://` address, the button is greyed out and says so.

**What it costs.**

- **Download:** the speech engine is about **0.85 GB** (0.55 GB on an arm64 computer such as an Apple Silicon Mac), the speech model about **0.5 GB** and the voice about **0.34 GB**. With the voice included, speech adds about **1.7 GB** to the first download (**1.4 GB** on arm64).
- **Disk:** about **3.9 GB** with the voice included, or **3.0 GB** on arm64 (the engine image takes about 3 GB once unpacked, 2.2 GB on arm64; the speech model about 0.5 GB, the voice model about 0.34 GB).
- **Memory:** about **0.9 GB** while it transcribes, about **1.3 GB** with the voice loaded too (measured on a home computer), less when idle.
- **Time:** a sentence takes about 1.5 seconds to turn into text on a home computer.
- **One more connection:** the speech engine fetches the speech model from `huggingface.co` once, the first time Lumogis installs it (and again if you reset it), and checks it for updates when it starts. Nothing else, and never your audio; see [TELEMETRY.md](../../TELEMETRY.md).

**First use.** Lumogis installs the speech model itself, a few minutes after the first start (longer on a slow connection). If you press Dictate before it is ready, Lumogis says *"The speech model is still downloading. Try again in a minute."* Admins can see the state in **Settings → Diagnostics** (`speech_to_text.model_state`: `ready` when done); turn on **Show developer tools** at the foot of the Settings menu first.

**English only by default.** The default model, `Systran/faster-whisper-small.en`, understands English. For other languages set `STT_MODEL=Systran/faster-whisper-small` in `.env` and run `docker compose up -d`; Lumogis installs the new model.

<a id="spoken-answers"></a>

**Spoken answers and Talk.** The **Talk** button next to Dictate in the chat has a conversation with Lumogis out loud: it listens, sends what you said as an ordinary chat question, speaks the answer sentence by sentence and listens again until you tap **End**. Tap the circle while Lumogis speaks to interrupt it (the answer so far is saved as stopped, like the Stop button). The conversation is saved as a normal chat. Read aloud speaks with the same voice on a device that has no voice of its own.

- The voice runs in the same speech engine (Kokoro 82M, Apache-2.0). Lumogis installs it **after** the speech model, so on a fresh install the first minutes use your device's own voice, or just show the answer. The download is about **0.34 GB** once, and the engine uses about **0.5 GB** more memory while it speaks (measured on a CPU-only computer: an answer's first sentence takes about half a second to a second and a half to make).
- **Keep the screen on** while you talk: a locked phone ends voice mode. Phones and other computers need the secure address, like Dictate.
- **On an iPhone or iPad** the microphone is closed while Lumogis thinks and speaks. Wait for **Listening…** before you talk: it can take up to about a second.
- Interrupting by speaking is on only on devices where it was checked; elsewhere you tap. Say **End** by tapping it.
- **English by default** (`af_heart`). For another language set `TTS_MODEL` and `TTS_VOICE` in `.env` to a voice of that model and run `docker compose up -d`.
- Nothing leaves your computer: no online voice is used. With the privacy level **Local only** the fallback is the browser's own on-device voice.
- **Turn it off:** set `TTS_BACKEND=none` in `.env` and run `docker compose up -d`. Existing installs that update keep their `.env`, so spoken answers stay off until you add the lines ([Upgrading](upgrading.md#spoken-answers)).

**Turn it off.** Take `stt` out of `COMPOSE_PROFILES` in `.env`, set `STT_BACKEND=none` and `TTS_BACKEND=none` (the voice lives in the same service), then run:

```bash
docker compose stop lumogis-stt && docker compose rm -f lumogis-stt
docker compose up -d
```

(`docker compose up -d` alone leaves the container running.) The microphone button then no longer shows in chat. To get the disk back, delete the model volume: `docker volume rm <project>_lumogis_stt_models` (the project is `lumogis` unless you changed `COMPOSE_PROJECT_NAME`) and `docker image prune`.

**If dictation keeps failing after the state says `ready`,** the speech model may be damaged (for example after a download that was cut off). Reset it; Lumogis installs it again:

```bash
docker compose stop lumogis-stt && docker compose rm -f lumogis-stt
docker volume rm lumogis_lumogis_stt_models      # <project>_lumogis_stt_models
docker compose up -d
```

**Source checkouts** keep speech-to-text opt-in: add `docker-compose.stt.yml` to `COMPOSE_FILE` and set the `STT_*` lines described in `.env.example`.

---

## Verify Postgres migrations ran

On a new, empty database the orchestrator creates the schema from **`postgres/init.sql`** (baked into its image), then applies every migration. Later schema changes are applied **automatically** on each orchestrator start by **`python3 /app/db_migrations.py`** (idempotent; tracks applied files in `schema_migrations`).

Confirm in logs:

```bash
docker compose logs orchestrator | grep -i migration
```

You should see `[entrypoint] Running Postgres migrations...` without a fatal error; a first start also logs `baseline_applied`. If a migration fails, the entrypoint logs a WARNING and the service may be degraded — fix the DB state and restart; no separate manual migration step is needed on a clean first install. If the schema cannot be created at all on an empty database, the orchestrator stops with `[entrypoint] FATAL: no database schema` instead of starting half-working.

---

## Smoke test

From the install folder:

```bash
docker compose ps
curl -fsS http://localhost:8000/healthz
```

All core services should show **healthy** (or **running** for short-lived helpers). **`curl`** should return HTTP 200. In a git checkout, `make health` does the same and pretty-prints the JSON.

---

## Common errors

| Symptom | What to do |
| --- | --- |
| **Port already in use** (`failed to bind host port … address already in use`) | The stack publishes **80** and **443** (Caddy), **8000** (orchestrator, `127.0.0.1` only) and **6334** (Qdrant, `127.0.0.1` only); Postgres and Ollama are not published, so other databases or an Ollama already on this machine do not clash. Find the owner with `sudo ss -ltnp | grep -E ':(80|443|8000|6334) '`, stop it, or move Lumogis in `.env`: `CADDY_HTTP_HOST_PORT`, `CADDY_HTTPS_HOST_PORT`, `ORCHESTRATOR_HOST_PORT`, `QDRANT_HOST_PORT`. Then `docker compose up -d` again. |
| **Insufficient RAM / Ollama OOM** | Lumogis needs at least 8 GB; Gemma 4 12B needs 32 GB and an NVIDIA graphics card. Reduce `OLLAMA_EXTRA_MODELS`, disable optional reranker (`RERANKER_BACKEND=none` is the default), add swap, or wait for first pulls to finish before load-testing chat. |
| **Docker isn't running** (`docker version` shows no **Server** section, or `Cannot connect to the Docker daemon`) | Start Docker Desktop (or `sudo systemctl start docker` on Linux), then `docker compose up -d`. See [Lumogis Web doesn't open](../guides/troubleshooting.md#lumogis-web-doesnt-open). |
| **The first download seems stuck** | It is about 14 GB with Gemma 4 12B, or 7 GB without it, and takes a while on a slow connection. See [The first download seems stuck](../guides/troubleshooting.md#the-first-download-seems-stuck). |
| **Ollama not running / model not pulled** | Check `docker compose ps ollama` and `docker compose logs ollama orchestrator`. Pull models manually (see **Pull the default Ollama model** above) or restart after Ollama is healthy. |

If Lumogis Web does not open, or says it cannot reach Lumogis, run `docker compose logs orchestrator | tail -20`. A message about **data folders** means a folder Lumogis keeps your data in is not mounted: see [Lumogis did not start](../guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right).

For more issues, see [Troubleshooting](../guides/troubleshooting.md) or the [help start page](../help.md).

---

## Turn on the knowledge graph

The knowledge graph is optional and off by default. Lumogis learns the people, places, organisations and projects in your documents and chats whether the graph is on or off, and search and chat work without it. The graph adds the links between them, so chat can use how people, projects and documents connect as context.

**What it needs.** Two more containers: FalkorDB (the graph database) and the Lumogis graph service. Together they need about 2 GB more memory. Lumogis itself needs about 8 GB, so plan on about 10 GB in total. If you use Docker Desktop, that is the memory Docker Desktop may use (on a Mac: **Settings → Resources**; on Windows with WSL 2: the file `.wslconfig`, see [Docker Desktop memory](../guides/gpu-setup.md#docker-desktop-memory)). Settings → Knowledge graph tells you what Lumogis reads on this machine.

### From the Release files

If you installed from the two Release files (`docker-compose.yml` and `example.env`), open **Settings → Knowledge graph** and choose **Turn on**. Lumogis writes the settings into `.env`, downloads the graph images (about 1 GB the first time, so check your free disk space), starts the two containers and restarts itself for a moment. The page says "The knowledge graph is on." once Lumogis can reach the graph service; allow up to five minutes. If the page says this machine is short of memory, you can still turn it on after you confirm that you understand; if Lumogis then becomes slow or the graph keeps stopping, memory is the first thing to check, and **Turn off** undoes it. **Turn off** stops the two containers and keeps the graph's data, so turning it on again picks up where it left off.

The button needs the `docker-compose.yml` of a Release that includes the knowledge graph. If the page says your file is older, download the `docker-compose.yml` of the release you run (keep your `.env`) and run `docker compose up -d`.

To do it by hand instead, remove the `#` from the knowledge graph lines at the end of your `.env` (they are in `example.env`), put a long random value in `GRAPH_WEBHOOK_SECRET` (`openssl rand -hex 32`), and run `docker compose pull lumogis-graph && docker compose up -d`. The first command fetches the current graph image, in case an older one is still on your disk; without internet, run only the second. To turn it off by hand, set `GRAPH_MODE=disabled`, take `graph` out of `COMPOSE_PROFILES` and the graph URL out of `CAPABILITY_SERVICE_URLS`, then run `docker compose stop falkordb lumogis-graph && docker compose rm -f falkordb lumogis-graph && docker compose up -d --force-recreate --no-deps backup orchestrator` (Lumogis and the backup job read these settings when they are created).

### From a source checkout

On a git checkout the graph image is built on your machine, so there is no button: use these steps.

1. **Set these in `.env`.** If `COMPOSE_FILE` already lists other files (for example `docker-compose.gpu.yml`), keep them and add the two graph files to the end. If `CAPABILITY_SERVICE_URLS` already has a value, add the URL after a comma.

   ```
   COMPOSE_FILE=docker-compose.yml:docker-compose.falkordb.yml:docker-compose.graph.yml
   GRAPH_MODE=service
   KG_SERVICE_URL=http://lumogis-graph:8001
   GRAPH_WEBHOOK_SECRET=<a long random value>
   CAPABILITY_SERVICE_URLS=http://lumogis-graph:8001
   ```

   Make the secret with `openssl rand -hex 32`.
2. **Start it.** Run `docker compose up -d` in the Lumogis folder. Do not use `make dev`: it ignores `COMPOSE_FILE`. The first start builds the graph service and takes a few minutes.
3. **Check it.** Open **Settings → Knowledge graph**. It says "The knowledge graph is on." once Lumogis can reach the graph service; allow up to five minutes after the start.

On a small test machine you can cap the graph service's memory with `KG_MEM_LIMIT=1g` in `.env`. Do this for testing only: a large graph needs the full 4 GB.

**Turn it off again.** Set `GRAPH_MODE=disabled`, take the two graph files out of `COMPOSE_FILE`, and run `docker compose up -d --remove-orphans`.

`GRAPH_MODE=service` is the only mode that works on the standard Lumogis image.

---

## Turn on web search

Web search is optional and off by default. It lets a member turn on **Search the web** in a chat: Lumogis writes a few search words on this computer from the message the member sends, and a search service that runs here (SearXNG) looks them up.

**What leaves the house.** Only those search words, from this home's internet address, to Brave and Mojeek. Documents, chats, answers and memory are never sent. The words are written by a model on this computer; a fixed check refuses words that look like an e-mail address, a run of six or more digits, an IBAN or a link with a password, but it does not catch names, street addresses, postcodes, number plates or dates written with `/`. Members can search only while their privacy level is **Local AI + online lookups** or **Online AI allowed**; at **Local only** the toggle is hidden and Lumogis refuses to search. See [TELEMETRY.md](../../TELEMETRY.md). With web search on, a member can also switch on [Deep research](../guides/deep-research.md) for a question; it sends search words to Wikipedia as well and opens some of the pages found.

**What it needs.** One more container (about half a gigabyte of memory) and about 100 MB of downloads.

### From the Release files

Open **Settings → Web search** and choose **Turn on**, then confirm. Lumogis writes the settings into `.env`, downloads the search service, starts it and restarts itself for a moment, so open chats pause. Members then see **Search the web** under the **+** in the chat box. To turn it off, choose **Turn off** on the same page.

The button needs the `docker-compose.yml` of a Release that includes web search. If the page says your file is older, download the `docker-compose.yml` of the release you run (keep your `.env`). To do it by hand instead, remove the `#` from the web search lines at the end of your `.env` (they are in `example.env`), put a long random value in `WEB_SEARCH_SEARXNG_SECRET` (`openssl rand -hex 32`), add `websearch` to `COMPOSE_PROFILES`, and run `docker compose up -d`.

### From a source checkout

There is no button on a git checkout. Add `docker-compose.searxng.yml` to `COMPOSE_FILE` (for example `COMPOSE_FILE=docker-compose.yml:docker-compose.searxng.yml`), set `WEB_SEARCH_SEARXNG_URL=http://searxng:8080` and `WEB_SEARCH_SEARXNG_SECRET=<a long random value>` in `.env`, and run `docker compose up -d`. To turn it off, take the file out of `COMPOSE_FILE`, remove the two lines and run `docker compose up -d --remove-orphans`.

Settings you can change in `.env`: `WEB_SEARCH_MAX_RESULTS` (default 6), `WEB_SEARCH_PER_MEMBER_PER_MINUTE` (default 10) and `WEB_SEARCH_MEM_LIMIT` (default `512m`).

---

## Turn on the text cleaner

The text cleaner is a service on this computer that finds names, numbers and addresses in a text. The privacy level **Online AI, cleaned** needs it: Lumogis then hides names and numbers before a question goes to an online AI, and shows you the text first. See [Online AI with names and numbers hidden](../guides/online-ai-cleaned.md).

**What leaves the house.** Nothing. The service has no internet access, keeps nothing and writes no text to its log.

**What it needs.** A computer with 14 GB of memory or more (it keeps about 4 GB in use), about 2.5 GB of downloads and about 6 GB of disk. Lumogis refuses to turn it on when the computer has less memory, or when it cannot read how much there is.

### From the Release files

Open **Settings → Text cleaner** and choose **Turn on**. Lumogis restarts for a moment, so open chats pause, and the page says **The text cleaner is on.** once the models have loaded, which takes a few minutes the first time. To turn it off, choose **Turn off** on the same page.

The button needs the `docker-compose.yml` of a Release that includes the text cleaner. If the page says your file is older, download the `docker-compose.yml` of the release you run (keep your `.env`).

### From a source checkout

There is no button on a git checkout. Add `docker-compose.cleaner.yml` to `COMPOSE_FILE` (for example `COMPOSE_FILE=docker-compose.yml:docker-compose.cleaner.yml`), set `TEXT_CLEANER_URL=http://lumogis-cleaner:8002` in `.env`, and run `docker compose up -d --build`. To turn it off, take the file out of `COMPOSE_FILE`, remove the line and run `docker compose up -d --remove-orphans`.

`TEXT_CLEANER_MEM_LIMIT` (default `5g`) is the most memory it may use.

If you set `LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS=false`, add `lumogis-cleaner` to `LUMOGIS_OUTBOUND_PRIVATE_HOST_ALLOWLIST` first, or Lumogis will not talk to it.

---

## Next steps

Lumogis backs itself up every night at 03:00 in the time zone set by `TZ` in `.env`, which is UTC unless you change it (for example `TZ=Australia/Brisbane`, then `docker compose up -d`): see [Backup and restore](../guides/backup-restore.md#the-nightly-backup).

For HTTPS on phones and laptops at home (**Settings → Home address**), and what to know about using Lumogis away from home, see **[Remote access](remote-access.md)**.
