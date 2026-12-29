# Upgrading Lumogis

This page is for an install made from the two release files (`docker-compose.yml` and `example.env`, see the [quickstart](quickstart.md)). A git checkout updates differently: see [From a git checkout](#from-a-git-checkout).

Run every command below from the install folder, the one that holds `docker-compose.yml` and `.env`.

On Windows, run them in the Ubuntu window you installed Lumogis from, not in PowerShell ([how to set it up](quickstart.md#windows-the-ubuntu-way)). Keep the folder inside Ubuntu, not on `C:\`.

---

## With the Windows setup script

The setup script for Windows has not been run on a real Windows computer yet and is not offered as a way to install. This section and the three below are only for an install made with it. **Update now** ([Update from Settings](#update-from-settings)) is the easy way. To update by hand, paste these lines into PowerShell together. Windows PowerShell does not know `&&`, so do not join commands that way:

```powershell
cd $env:USERPROFILE\Lumogis
docker compose run --rm backup /scripts/backup/backup.sh run
if ($LASTEXITCODE -eq 0) {
  docker compose pull
  if ($LASTEXITCODE -eq 0) { docker compose up -d }
}
```

The two `if` lines matter: nothing is downloaded when the backup failed, and `up` runs only when every image was downloaded. To download a new compose file when a release note says it changed ([When the compose file changed](#when-the-compose-file-changed)):

```powershell
curl.exe -fsSL -o docker-compose.yml https://github.com/lumogis/lumogis/releases/latest/download/docker-compose.yml
```

Running the setup again does not update: it only starts what is there.

### A moved or copied folder on Windows

Lumogis remembers where its folder is, in the line `LUMOGIS_HOST_DIR` in `.env`. If you moved or renamed the folder, the setup stops and changes nothing. Move the folder back, or, to keep the new place: open `.env` in Notepad, change the end of the `LUMOGIS_HOST_DIR` path to the new folder (keep its beginning, up to the drive letter; write the drive letter in lower case and use `/`), save, then run `docker compose up -d` in the new folder. A copy of the folder is not a second Lumogis: both would use the same data.

If the line is missing, Lumogis was installed another way (by hand or through Ubuntu). Keep updating it the way you installed it.

### After Docker was reset, or on a new computer (Windows)

First install Docker Desktop from [docker.com](https://www.docker.com/products/docker-desktop/) and start it. The folder is still there, but Docker has no Lumogis containers. The databases are kept inside Docker, not in the folder, so bring them back from a backup: follow [On a new machine](../guides/backup-restore.md#on-a-new-machine) in PowerShell, in your Lumogis folder. Where it joins two commands with `&&`, run them one after the other. Check the `LUMOGIS_HOST_DIR` line in `.env` if the folder is in another place than before. If you have no backup and want to start empty, move the old folder away, then run the setup again.

### Lumogis data from an earlier install on Windows

The setup stops when Docker already holds Lumogis data and the folder has no `.env` for it, or when another folder started that data. A new `.env` could not read the passwords saved there. The setup has not touched that data.

- **You want to keep it:** go on using that install, in the folder or the Ubuntu window it runs from.
- **You are sure you no longer need it:** this deletes everything in it, for good. In PowerShell run `docker compose -p lumogis down`, then `docker volume ls --filter label=com.docker.compose.project=lumogis` and remove each listed volume with `docker volume rm <name>`. Then run the setup again.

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
   curl -fsS http://localhost:8000/healthz
   ```

If Lumogis Web does not open afterwards, run `docker compose logs orchestrator | tail -20`. A message about **data folders** means a folder is not mounted: see [Lumogis did not start](../guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right).

Updating stops Lumogis for a minute or two. Avoid the backup hour (03:00 by default): recreating the backup container stops a backup that is running.

---

<a id="no-small-model"></a>

## The small model is gone

Lumogis now has one local AI model, Gemma 4 12B, or none. It no longer uses or downloads `llama3.2:3b`. A home on Gemma 4 12B needs to do nothing.

**If your home used the small model** (`llama3.2:3b`), chat and the background jobs no longer use it after the update. Do one of these:

- **Gemma 4 12B:** on a computer with 32 GB of memory and an NVIDIA graphics card with 12 GB (8 GB is calculated, not tested), [switch the card on](../guides/gpu-setup.md), then an admin opens **Settings → AI models**, presses **Download** (7.2 GB) and **Use as the standard model**.
- **An online AI:** add its key under **Settings → AI models** and allow online AI under **Settings → Privacy**. **Auto** then answers online. Passages from your documents and your saved facts can go with a question; emails, photos and memories are not sent with it.
- **A local model you choose:** download one under **Models on this computer** and make it the household's default under **New chats start with**. Background jobs that only read use it too.

Your chats and documents stay. Documents added while there was no model have no names picked out of them; read one again from **Library** (re-ingest) if you want them.

- **The downloaded `llama3.2:3b` stays on the disk.** It is an ordinary downloaded model now: you can pick it in a chat, but new chats, **Auto** and background jobs don't take it unless you make it the household's default. To delete it, open **Settings → AI models** → **Models on this computer**.
- **If your `.env` names it** in `OLLAMA_EXTRA_MODELS`, it keeps being downloaded. Remove it from that line.
- **If `OLLAMA_URL` points to a computer outside your home** and you allow online AI, **Auto** can now answer online, because that address does not count as a model at home.
- Apps that ask for the model `llama` by name must ask for another one; the answer is `invalid_model:llama`. The same goes for `gemma-standard` on a home where it is not the standard model.

---

<a id="standard-model"></a>

## Gemma 4 12B is the new standard model

**An update downloads and switches nothing.** A home that has Gemma 4 12B as its model keeps it. For a home that used the small model, see [The small model is gone](#no-small-model).

**To change,** an admin opens **Settings → AI models**, presses **Download** (7.2 GB), then **Use as the standard model**. Gemma 4 12B needs 32 GB of memory and an NVIDIA graphics card with at least 8 GB; 12 GB is better. We tested 12 GB, 8 GB is calculated. Switch the card on first ([GPU setup](../guides/gpu-setup.md)). Background jobs use the new model from then on. If this household chose its own default model for new chats, new chats, **Auto** and speakers keep using it until you press the button that moves the default too.

**If you already downloaded `gemma4:12b-it-qat` yourself,** it now appears as **Gemma 4 12B**, and it can use tools and speakers. If you also downloaded another `gemma4` model that runs on this computer, and the 12B one was the newer download, the name `gemma4` now means the other one. An online `gemma4` model (such as `gemma4:31b-cloud`) no longer takes the name `gemma4` when a `gemma4` model is on this computer: it is listed as `gemma4-31b-cloud`. If you downloaded several `gemma4` models, an older name such as `gemma4-e2b` may be gone; saved chats that used it then move to another model on this computer, not to an online one, and if it was the default model, new chats start with **Auto**. Check your choice under **Settings → AI models**.

**If you use the graphics card file,** these now apply to every model: 1,536 MB of graphics memory stays free (`OLLAMA_CARD_RESERVE_MB`), Ollama keeps what a model has read more compactly (`OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`), and a model stays loaded for 30 minutes (`OLLAMA_KEEP_ALIVE`). See [the settings](../guides/gpu-setup.md#settings-of-the-graphics-card-file).

- **An install from the release files** now finds `docker-compose.gpu.yml` on the release. Download it again when a release note says it changed.
- **A card file you wrote yourself** needs this too, or Lumogis does not know there is a card:

  ```yaml
  services:
    orchestrator:
      environment:
        LUMOGIS_GRAPHICS_CARD: nvidia
  ```

---

## If you used Lumogis without sign-in

Skip this if you already sign in. From this version on Lumogis always asks for sign-in, also when only one person uses it; `AUTH_ENABLED=false` in `.env` is ignored. (`AUTH_ENABLED=true` can stay: only older versions read it.) Your documents, chats, notes and settings are kept and move to your account.

1. **Before the update,** back up as usual (step 1 above). If other people use your network, you can also name the admin now: add `LUMOGIS_BOOTSTRAP_ADMIN_EMAIL=<your address>` and `LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD=<at least 12 characters>` to `.env`. Lumogis then creates that account when it starts, unless an account exists already, and nobody else can claim it. Sign in with it instead of step 2, then delete both lines.
2. **Straight after the update, open Lumogis and create the admin account.** Use the computer's own address, for example `http://localhost` or `http://192.168.1.20`, or a name such as `lumogis.local`; a public name or a tunnel is refused for this step unless `LUMOGIS_PUBLIC_ORIGIN` names it. Until the account exists, anyone who can reach this computer can create it. Everything saved so far moves to the new account within moments; reload the page if a list still looks empty.
   - **You see a sign-in page instead:** an account already exists on this install. Sign in with it, and restart once with `docker compose restart orchestrator` if your documents are missing. If you cannot sign in, or **Settings** shows no **Members and invites** (the account is not an admin), list the accounts:

     ```bash
     docker compose exec postgres psql -U lumogis -c 'select id, email, role, disabled from users'
     ```

     Then set a new password for the one you want to use. This signs out everyone who uses it and cancels the invites it made:

     ```bash
     docker compose exec orchestrator python -m scripts.reset_password --email <address>
     ```

     Add `--make-admin` if the account is not an admin or was switched off. If somebody else made it, add `--new-email <your address>` too, so that it is yours alone. Then run `docker compose restart orchestrator`, so your earlier data moves to it.
   - **You used that account and the open Lumogis side by side:** a feed, web page, mailbox or Paperless connection that both have shows twice. The older one ends in "(from before sign-in)", is paused, and still holds the messages and documents it brought in. Remove it when you no longer need those. A file that both have shows once and stays shared if it was shared. Of a setting that both have, such as personal instructions or a saved password, the account keeps its own and the other one is deleted, so copy old personal instructions before the update if you want them.
   - **The list shows two or more accounts:** unless one of them was made on the setup page or is named in `LUMOGIS_BOOTSTRAP_ADMIN_EMAIL`, Lumogis does not guess whose data it is. If your documents and chats are missing after signing in, put `INBOX_OWNER_USER_ID=<id>` with the id of your account from the list into `.env` and run `docker compose up -d`.
3. **Restart once if `.env` sets `INBOX_OWNER_USER_ID=default` or `INGEST_PATHS_OWNER_USER_ID=default`:** `docker compose restart orchestrator`. It now stands for the admin, and new files wait until then.
4. **With the knowledge graph on,** run `docker compose up -d` once more after the first start, so the graph service gets the secrets Lumogis has just written to `.env`. The connections between your entries follow to your account within the hour.
5. **Look through what was set up while nobody had to sign in,** because anyone on your network could have added something. Remove what you do not recognise in **Settings**:
   - **Members and invites:** accounts and open invites that are not yours. These people can sign in.
   - **Connected services** (all tabs), **Connected AI apps** and **Email Lumogis sends from**. A mail server somebody else set there would see the password reset links Lumogis sends.
   - **What Lumogis may do** and **How Lumogis answers you**, and **Feeds and web pages**.
   - Outside Settings, your **routines**.

**What you set up again:**

- **AI tools connected over MCP** (Cursor, Claude Desktop and others). Tokens made without sign-in are revoked, and the shared `MCP_AUTH_TOKEN` no longer works. Connected AI apps are now off unless you turn them on (see [Connected AI apps are switched off](#connected-ai-apps)). Turn them on, then create a token for each tool in **Settings → Connected AI apps**.
- **Mail, calendar, ntfy and Paperless settings in `.env`** (`EMAIL_IMAP_…`, `CALENDAR_…`, `NTFY_TOPIC`, `NTFY_TOKEN`, `PAPERLESS_…`) and **AI provider keys in `.env`** are no longer read. Enter them once in **Settings**. The orchestrator log names the ones it found.
- **LibreChat** (the optional `librechat` profile) cannot sign in to Lumogis, so chatting through it stops working. Use Lumogis Web. The same goes for the old dashboard at `/dashboard`.

**If Lumogis does not start,** `docker compose logs orchestrator | tail -20` says why and what to change. After this update that can be:

- `.env` cannot be written, so the sign-in secrets cannot be saved.
- `LUMOGIS_JWT_REFRESH_SECRET` or `JWT_REFRESH_SECRET` is the same as `AUTH_SECRET`, or is still a placeholder.
- Only part of the `LUMOGIS_BOOTSTRAP_ADMIN_…` settings is filled in, or the password there is shorter than 12 characters.
- A background task in `config/models.yaml` uses an online model that needs a personal key.

---

<a id="connected-ai-apps"></a>

## Connected AI apps are switched off

Skip this if no AI app such as Claude Desktop or Cursor uses your Lumogis. From this version on, the connection for these apps is off unless you turn it on. While it is off:

- `/mcp/` answers 404, so an app that used it can no longer read or write anything.
- Nobody can create a key for an AI app, and **Settings** no longer lists **Connected AI apps**.
- Keys made earlier are not deleted or revoked. They don't work while the connection is off. To remove one, open `/settings/connected-apps` at your Lumogis address.

Phone keys and speakers are not affected.

To keep using your apps, add this line to `.env` and run `docker compose up -d`:

```
LUMOGIS_MCP_ENABLED=true
```

Keys made earlier then work again. A key for an AI app can read your Lumogis, including chat summaries, notes, and the people and things Lumogis knows, and your privacy level does not limit this. A key that may write can also add to it and change it. Remove keys you no longer use.

---

<a id="spoken-answers"></a>

## Spoken answers on an install you already have

A new install turns the **Talk** button's voice on (`TTS_BACKEND=speaches` in `example.env`). An update keeps your own `.env`, so it does not download a voice or use more memory without you saying so: until you add the lines, Talk speaks with your device's own voice. To turn the household voice on, add these three lines to `.env` and run `docker compose up -d`:

```
TTS_BACKEND=speaches
TTS_MODEL=speaches-ai/Kokoro-82M-v1.0-ONNX
TTS_VOICE=af_heart
```

Lumogis downloads the voice (about 330 MB, once) after the speech model. See [Speech-to-text and spoken answers](quickstart.md#spoken-answers).

---

## The first start after this update builds a chat search index

Searching your chats needs an index over the text of your saved chats. The first start after this update builds it while Core waits to serve: about 0.1 second per 1,000 saved messages, so a household with tens of thousands of messages waits seconds. On a very large install, `docker compose up -d` can report the orchestrator unhealthy while the index builds; wait for the orchestrator log line about applied migrations and run `docker compose up -d` again.

The index uses the PostgreSQL `btree_gin` extension, which the bundled database creates by itself. If your own database role may not create extensions, the update stops at that step with a message and the one command to run as a database administrator (`CREATE EXTENSION btree_gin;`), and later database updates wait until it is run. A restore from a backup rebuilds the index the same way.

---

## The first start after this update marks your data folders

Lumogis now writes a hidden `.lumogis-folder` file into each folder it keeps your data in (workspace, uploaded documents, capture photos and voice notes, backups) and refuses to start when a folder it marked has lost it, instead of starting empty. The first start after this update does the marking. Before it marks a folder that already holds indexed files, it checks up to 20 of the newest uploaded files in that folder. If none of them exist, Core refuses and says so: the folder really is not where Core looks (`make doctor` shows the folders Docker mounts). A refused start changes nothing. See [Lumogis did not start](../guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right) for the messages and fixes.

---

<a id="search-index-renewal"></a>

## The first start after this update renews the search index

This release ships a newer Ollama, which finds words with capital letters and umlauts much better. Its search values can't be compared with the old ones, so Lumogis renews the search index once, in the background, from the text it already holds: documents, chats, notes, saved pages, voice memos, entries, signals and memories. No file or mailbox is read again.

- **Take the new `docker-compose.yml` first** on an install made from the release files. An old one keeps the old Ollama, and the index is then renewed twice.
- **Meanwhile** you can use everything. Search may miss things until it is finished. **Settings → Health and backups** shows how far it is.
- **Time:** on a computer with 4 cores and no graphics card, count about 2 seconds for each long passage of a document, pauses included, so 10,000 passages take about 5 and a half hours. Chats, notes, entries and memories come first and are done much sooner. With a graphics card it is much faster.
- **It waits** until the update has finished and until models Lumogis is downloading are there. After an update run by hand that did not finish, it can wait up to 24 hours.
- **The same happens by itself** whenever the embedding model behaves differently, for example after you update Ollama yourself or restore an older backup.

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

<a id="online-models"></a>

## Online AI models that no longer exist

Providers retire their models. The models Lumogis shipped for Claude, ChatGPT, Grok and Gemini have ended or are about to, and this version names new ones. Perplexity and Mistral keep their names.

**On an ordinary install there is nothing to do.** Updating brings the new models. Your keys and your choice of model stay, and old chats go on.

**If you changed `config/models.yaml` or mount your own**, Lumogis never overwrites it, so update the entries yourself. Replace each entry you use with the one below, and keep any settings of your own, such as `proxy_url`:

```yaml
  claude:
    adapter: anthropic
    model: claude-sonnet-5-6
    api_key_env: ANTHROPIC_API_KEY
    tools: true
    vision: true
    thinking: adaptive

  chatgpt:
    adapter: openai
    model: gpt-6-luna
    base_url: https://api.openai.com/v1
    api_key_env: OPENAI_API_KEY
    tools: true
    vision: true
    tools_reasoning_effort: "none"
    thinking_room: 8192
    optional: true

  grok:
    adapter: openai
    model: grok-4.7
    base_url: https://api.x.ai/v1
    api_key_env: XAI_API_KEY
    tools: false
    vision: false
    thinking_room: 8192
    optional: true

  gemini:
    adapter: openai
    model: gemini-3.8-flash
    base_url: https://generativelanguage.googleapis.com/v1beta/openai/
    api_key_env: GEMINI_API_KEY
    tools: false
    vision: true
    thinking_room: 8192
    optional: true

  mistral:
    adapter: openai
    model: mistral-large-latest
    base_url: https://api.mistral.ai/v1
    api_key_env: MISTRAL_API_KEY
    tools: false
    vision: false
    thinking_room: 8192
    optional: true
```

These lines matter:

- `tools_reasoning_effort: "none"` for `chatgpt` is required. Without it the new model refuses every question that uses a tool.
- `thinking_room` is required for `chatgpt`, `grok`, `gemini` and `mistral`. Without it short answers can come back cut off.
- `thinking: adaptive` for `claude` is optional. It only shows Claude's thinking. The model thinks either way.

Then restart Lumogis: `docker compose restart orchestrator` for a mounted file, or `make update` in a git checkout.

---

## AI keys from the old dashboard move to the system tier

On an install used without sign-in, AI keys saved in the old dashboard (`/dashboard`) used to be kept in Lumogis's plain-text settings, where chat never read them. On the first start of this version Lumogis moves each one into the encrypted credential store, where you see it under **Settings → Connected services**, **Whole system** tab, and deletes the plain-text copy.

A key on the **Whole system** tab serves every member who has not switched their own key off. If members should bring their own keys, remove it on that tab.

The Core log may show these lines on that first start (`docker compose logs orchestrator | grep "llm key move"`):

- **`… moved to the system tier`**: done; nothing to do.
- **`… LUMOGIS_CREDENTIAL_KEY is not set`**: nothing was moved, and chat cannot use those keys either. Add the key to `.env` (the start script normally does this itself) and restart.
- **`… differs from … in the environment`** or **`… differs from the system-tier key`**: the old copy was left in place because chat uses the other key, and keeps using it. Save the key you want on the **Whole system** tab.
- **`… the existing system-tier key cannot be read`**: the old copy was kept, because the stored key was saved with a credential key Lumogis no longer has. Restore that `LUMOGIS_CREDENTIAL_KEY`, or save the key again on the **Whole system** tab.
- **`… is not used: no encrypted home exists for this vendor`**: a model you added to `models.yaml` for a vendor Lumogis has no built-in support for. Chat cannot use such a key.

Going back to an older version is by restoring the backup you took before updating (see [Going back](#going-back)), which also restores the old copies.

## Update from Settings

An admin can update a release install without a terminal. Open **Settings → Health and backups**. When a newer release is out, the **Software updates** card shows its release notes and **Update now**. This works only on an install made from the two release files, with the defaults below. Anything else shows the reason on the same card and the manual steps above still work.

**What Update now does, in this order:**

1. Checks that the update can run, and says why when it cannot (see the list below).
2. Starts a short-lived helper container from the stack-control image. It lives outside your Compose project, so it keeps running while Lumogis restarts.
3. Keeps the images you run under rollback names, then downloads the new ones. Nothing running changes during the download.
4. Takes a backup and checks it. If the backup fails, is skipped, or saved only the databases, the update stops here with nothing restarted.
5. Recreates the stack on the new images and waits for Lumogis to be healthy and its migrations to be clean. The wait is up to 10 minutes by default (a release can set a longer one); the page says "Still starting…" after the first minute.
6. If the new version does not start, it goes back to the previous images by itself. When the new version had already applied database migrations, it first takes a **safety snapshot** of the current data, then restores the backup from step 4, then starts the previous images. If the safety snapshot cannot be taken, it stops with your data untouched and says what to do.

The page shows the steps (Downloading, Backing up, Restarting, Checking) and "Reconnecting…" while Lumogis restarts. Lumogis is unavailable for a few minutes. When it is done the page says **Updated to X**, or **Went back to Y** with the reason.

**What can refuse an update** (the card says which, in plain words):

- A git checkout, or an install it cannot identify: use `git pull && make update`.
- `LUMOGIS_VERSION` set to anything but `release` in `.env`: update by hand (see [Choosing the version](#choosing-the-version)). To use the button again, see [Going back](#going-back) step 5.
- An `image:` line for a Lumogis image in `docker-compose.override.yml` (or in any other file named in `COMPOSE_FILE` than `docker-compose.yml`), or an `include:` there: remove it, or update by hand. Your overrides of other images never refuse.
- Backups switched off (`BACKUP_ENABLED=false`): turn them on first.
- The helper service (stack-control) is not reachable, or is older than Lumogis: run `docker compose up -d` and try again.
- The release needs a hand step first, is too old to reach in one jump, or changed `docker-compose.yml`: the card lists the steps with links. See [When the compose file changed](#when-the-compose-file-changed).
- The release does not say it can be installed from here, or the release information cannot be read right now: update by hand, or try later.
- The knowledge graph is being turned on or off, or another update is running: wait.
- The last update did not finish: see [If the update did not finish](#if-the-update-did-not-finish).

If online lookups are limited by the egress ceiling (`LUMOGIS_FF_EGRESS_GUARD_CEILING`), GitHub is not reachable for Lumogis and the panel does not appear; update by hand.

**What a rollback loses.** A rollback that restores the backup loses what you saved between the backup and the stop: the backup itself, the restart and the health wait, not the download. The safety snapshot holds those changes; to keep them, restore the safety snapshot instead (see [Going back](#going-back), with the id shown on the page). The confirm dialog says changes made while updating may be lost.

**Disk.** The previous images stay tagged on the host after a successful update, one extra set, until the next update removes them. A full disk makes the download or the backup fail, before anything restarts.

**Worst case.** Every step has its own time limit, so a stuck step ends with a reason instead of waiting forever. If every step ran to its limit the update would take about 8.6 hours; only the backup, safety snapshot and restore grow with the size of your data.

**Where the record is.** In the install folder, `.lumogis-state/`:

- `update-status.json`: the current phase, the result and its code, the snapshot ids, and whether the data was restored.
- `update-<id>.log`: the full output of that update (the newest five are kept). It can contain Compose messages; treat it like `.env`.
- `previous-images.txt`: the images that ran before the update.

### If the page does not come back

During the restart the page shows "Reconnecting…". If Lumogis is still unreachable after several minutes (45 minutes in the browser before it says it lost touch), on the server, in the install folder:

1. `docker compose ps` shows which services run. The updater is a container named `<project>-lumogis-updater` (the project is usually `lumogis`): while `docker ps` lists it, the update is still working; wait for it.
2. Read `.lumogis-state/update-status.json` and the end of the newest `.lumogis-state/update-*.log`.
3. If the status says `rolled_back`, Lumogis is back on the old version and is starting; give it a few minutes.
4. If it says `rollback_failed` or `interrupted`, follow [If the update did not finish](#if-the-update-did-not-finish).

### If the update did not finish

This applies when the page shows that going back failed (`rollback_failed`), that the update was interrupted or stopped, or that Lumogis is still running the old version but **must not be restarted**:

1. Check `docker ps` for a container named `<project>-lumogis-updater-restore` or `<project>-lumogis-updater-safety`. If one runs, a restore or a safety snapshot is still finishing; wait until it is gone. Do not stop it.
2. If the status names `tags_not_restored`, or the update was interrupted while downloading or backing up, put the old image names back before anything restarts. For each line of `.lumogis-state/previous-images.txt` that is `service<TAB>image<TAB>rollback-name`, skipping images whose name contains `@sha256:` (those are pinned and never move), run `docker tag <rollback-name> <image>`.
3. If the status names `safety_backup_failed`, Lumogis was stopped on purpose and your data was not changed. First try the backup once more: with the knowledge graph on, run `docker compose up -d --no-deps --wait falkordb`, then do step 1 of [Going back](#going-back). Its snapshot is the only copy of the changes made since the update's own backup, and your way back if the restore fails. If it fails again, fix that first; go on without it only if you accept both. Then follow Going back from step 3 with the `snapshot_id` from the status file; the image names are not put back in this case, so do step 2 as well, after the restore.
4. If the status names `rollback_up_failed`, or `stopped` with the result `rollback_failed`, or the update was interrupted while restarting, checking or going back: do step 2. If `restored` is `false`, the new version may have changed the database, so also follow [Going back](#going-back) from step 3 with the `snapshot_id`. If there is no `safety_snapshot_id`, do its step 1 first.
5. If the status names `rollback_health_failed`, the previous version was started but did not become healthy. Its image names are back, and your data was restored (`restored` is `true`) or needed no restore because no migration had run. Do not restore; go on, and check `docker compose logs orchestrator`.
6. If the status names `restore_failed`, follow [Going back](#going-back) from step 3, with the `snapshot_id` and, to keep the changes made since, the `safety_snapshot_id` from the status file.
7. Start Lumogis: `docker compose up -d`.
8. Once Lumogis works again, run `rm .lumogis-state/update-in-progress`. That clears the flag that blocks the next **Update now**.

---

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

## Better speech recognition

New installs use a better speech model, `Systran/faster-whisper-small.en`. **An update keeps your model**, the one named in `STT_MODEL` in your `.env`. The new `docker-compose.yml` runs it in 8-bit, which needs less memory and is faster. You get that only with the new file ([When the compose file changed](#when-the-compose-file-changed)); new images alone don't bring it.

To change to the better model, first take the new `docker-compose.yml`: without it the model runs in full precision and needs about 2.2 GB of memory. Then change the `STT_MODEL` line in `.env` to this and run `docker compose up -d` (for other languages use `Systran/faster-whisper-small`):

```
STT_MODEL=Systran/faster-whisper-small.en
```

It is a download of about 0.5 GB and needs about 0.9 GB of memory while it transcribes. A sentence takes about 1.5 seconds on a home computer, about half a second longer than before. If you use your own speech image, for example one for a graphics card, `docker-compose.override.yml` can set another `WHISPER__COMPUTE_TYPE`.

If your `.env` has no `STT_MODEL` line, or in a git checkout without one, the new model is used by itself: Dictate says the speech model is still downloading until it is there. The old model stays on disk.

---

## Turn on speech-to-text after an update

New installs from the Release files have speech-to-text on; **an update does not switch it on** for an install you already have (it is a download of about 1.3 GB and about 3.5 GB of disk, or 1.0 GB and 2.7 GB on arm64; [spoken answers](#spoken-answers) add about 0.34 GB, see [Speech-to-text](quickstart.md#speech-to-text)). To turn it on, download the `docker-compose.yml` of the release you run (it carries the speech engine), keep your `.env`, and add these lines to `.env`. Add `stt` to an existing `COMPOSE_PROFILES` line (for example `COMPOSE_PROFILES=stt,graph`) rather than writing a second line, which would replace the first:

```
COMPOSE_PROFILES=stt
STT_BACKEND=whisper_sidecar
STT_SIDECAR_URL=http://lumogis-stt:8000
STT_MODEL=Systran/faster-whisper-small.en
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
5. Set the previous version in `.env`, for example `LUMOGIS_VERSION=0.16.1`, and download that release's `docker-compose.yml` (`https://github.com/lumogis/lumogis/releases/download/v0.16.1/docker-compose.yml`) if the compose file changed in between. Step 6 starts that version; keep it pinned. Later, to get updates again, which updates Lumogis to the newest release: back up (`docker compose run --rm backup /scripts/backup/backup.sh run`), set `LUMOGIS_VERSION=release`, download the current `docker-compose.yml` (`https://github.com/lumogis/lumogis/releases/latest/download/docker-compose.yml`), then directly run `docker compose pull && docker compose up -d`.
6. `docker compose pull && docker compose up -d`.

Going back after a failed in-app update is automatic: when the new version does not start, the updater restores the backup it took first, after a safety snapshot of the current data (see [Update from Settings](#update-from-settings)). The steps above are for going back by choice, or when that did not finish.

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
- Rollback also returns Ollama to its previous image. If the search index had been renewed, search by meaning misses things until you restore the backup from before the update or update again.
- Rollback also returns Postgres and Qdrant to their previous images. If the update changed their version, restore the backup after the rollback (see [below](#putting-the-data-back-after-make-rollback)).
- A `docker compose build` without `up` leaves the running containers on images that no longer exist. `make update` then stops and tells you to run `make build` first.

**The graph overlay was renamed.** `docker-compose.premium.yml` is now `docker-compose.graph.yml`. If your `.env` lists it in `COMPOSE_FILE`, `make update` changes the name for you and keeps a copy of the old file as `.env.bak-<time>`. If you update another way, change it in `COMPOSE_FILE` yourself; until then Compose stops with a "no such file" error. If you check out an older version again, change the name back first.

### Putting the data back after make rollback

`make rollback` puts the previous images back, not your data. Do this only if data changed under the new version and you want it as it was before the update.

1. Back up what you have now, while everything runs:

   ```bash
   docker compose run --rm --no-deps backup /scripts/backup/backup.sh run
   ```

   `--no-deps` matters: without it Compose would recreate Postgres and Qdrant from the newer version. Note the name of the new snapshot.
2. Pick the last snapshot taken **before** `make update`. In a checkout every snapshot says `dev`, so go by time. The names in `.lumogis-state/previous-images.txt` end in the time of the update (`YYYYMMDDTHHMMSSZ`), and snapshot names (`YYYYMMDD-HHMMSS`) use the same clock (UTC):

   ```bash
   cat .lumogis-state/previous-images.txt
   ls ai-workspace/backups/snapshots/
   ```

   If there is no snapshot from before the update, stop here: the data can't be put back.
3. Everything saved since that snapshot is taken back.
4. Stop Lumogis: `docker compose stop orchestrator lumogis-web falkordb lumogis-graph` (name the last two only with the knowledge graph on).
5. Restore:

   ```bash
   docker compose run --rm --no-deps -it backup /scripts/backup/restore.sh <YYYYMMDD-HHMMSS> --reset-schema --yes
   ```

   If it fails after it emptied the database, run it again with the snapshot from step 1.
6. Start Lumogis with `docker compose start`. **Do not** use `docker compose up -d`, also where `make restore` suggests it: that starts the version you came from again. For the same reason, until your next `make update`, don't restart Lumogis or turn the knowledge graph on or off from **Settings**.

### Moving a git checkout to the two release files

The release files cover the default stack. Installs that use LibreChat (`COMPOSE_PROFILES=librechat`) or the LiteLLM overlay stay on a checkout for now. For the graphics card, download `docker-compose.gpu.yml` too ([GPU setup](../guides/gpu-setup.md)).

0. Bring the checkout to the current release first: `git pull && make update`. This copies capture media and the stop-entities list out of the old orchestrator container, which `docker compose down` would delete.
1. Back up: `make backup`.
2. In a **new** folder, download the two files ([quickstart](quickstart.md), step 2), but do not start yet.
3. Copy your old `.env` over the downloaded one. Keep `COMPOSE_PROJECT_NAME` (default `lumogis`), so the new install reuses the same database and index volumes. Remove `COMPOSE_FILE`, unless it names only files you carry over.
4. Point `WORKSPACE_HOST_DIR`, `FILESYSTEM_ROOT` and `BACKUP_HOST_DIR` at the old folders, for example `WORKSPACE_HOST_DIR=/home/me/lumogis/ai-workspace`, or move those folders into the new one.
5. Copy `docker-compose.override.yml` if you have one.
6. In the old folder run `docker compose down`, then in the new folder `docker compose up -d`.
