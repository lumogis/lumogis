# Graphics card (GPU) setup

Lumogis runs its AI models with Ollama. It works without a graphics card, but an NVIDIA card makes answers much faster and decides which model a new install uses.

**Recommended: 32 GB of memory and an NVIDIA graphics card with 12 GB. Lumogis then uses Gemma 4 12B, its local AI model. A card with 8 GB should be enough; that is calculated, not tested. Lumogis also installs on smaller computers (from 8 GB of memory, no graphics card), but then has no local AI model: documents and search work, and chat needs an [online AI](../deployment/quickstart.md#without-a-local-model).**

Gemma 4 12B (`gemma4:12b-it-qat`) is a 7.2 GB download. In our test on a 12 GB card it used about 6.5 GB of the card and took 3.3 seconds for a chat answer.

After each start Lumogis loads Gemma by itself, which can take a minute or two; a question asked in that time waits for it. After 30 minutes without a question Ollama unloads the model, and the next answer takes a few seconds longer.

**When to switch the card on:**

- **Before the first start, or before the first account is created:** Lumogis chooses Gemma 4 12B by itself, if the computer has 32 GB of memory.
- **Later:** nothing changes by itself. An admin opens **Settings → AI models**, presses **Download**, then **Use as the standard model**.

---

## Switch the card on

This is for an install made from the release files (see the [quickstart](../deployment/quickstart.md)).

1. Install the NVIDIA driver and the NVIDIA Container Toolkit: see [Linux](#linux-nvidia) or [Windows](#windows-nvidia-with-wsl-2) below.

2. In your Lumogis folder, next to `docker-compose.yml`, download the graphics card file from the latest release:

   ```bash
   curl -fsSL -o docker-compose.gpu.yml https://github.com/lumogis/lumogis/releases/latest/download/docker-compose.gpu.yml
   ```

   On Windows, do this and the next steps in the Ubuntu (WSL) window where you installed Lumogis.

3. Add this line to `.env`:

   ```
   COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml
   ```

   - **`.env` already has a `COMPOSE_FILE` line:** don't add a second one. Add `:docker-compose.gpu.yml` to the end of that line.
   - **You have a `docker-compose.override.yml`** and had no `COMPOSE_FILE` line: name it too, or it is no longer read: `COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml:docker-compose.override.yml`.

4. Start Lumogis:

   ```bash
   docker compose up -d
   ```

**Updates:** `docker compose pull` and **Update now** don't change `docker-compose.gpu.yml`. When a release note says it changed, download it again with the command in step 2.

**Git checkout:** the file is already there. Put `docker-compose.gpu.yml` into the `COMPOSE_FILE` line of your `.env` and run `docker compose up -d`.

### Check that it works

```bash
docker compose exec ollama nvidia-smi
```

This shows your card. After an answer from the local model, `docker compose exec ollama ollama ps` shows how much of the model is on the card. **Settings → AI models** says so too when the card is too small for Gemma 4 12B.

---

## Linux (NVIDIA)

**You need:** an NVIDIA card, the NVIDIA driver and the NVIDIA Container Toolkit.

**Install the NVIDIA Container Toolkit** (Ubuntu and Debian):

```bash
# Add the NVIDIA Container Toolkit repository
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | \
  sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg

curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' | \
  sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

sudo apt-get update && sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

**Check that Docker sees the card:**

```bash
docker run --rm --gpus all nvidia/cuda:12.0-base nvidia-smi
```

---

## Windows (NVIDIA with WSL 2)

**You need:** an NVIDIA card, a current NVIDIA driver for Windows and Docker Desktop with the WSL 2 engine. You don't need to install CUDA inside WSL 2.

1. Install the [NVIDIA driver for Windows](https://www.nvidia.com/Download/index.aspx) (version 470.76 or newer).
2. In Docker Desktop, open **Settings → General** and check that **Use the WSL 2 based engine** is on.
3. Give Docker enough memory (see [below](#docker-desktop-memory)).
4. In the Ubuntu (WSL) window, check that Docker sees the card:

   ```bash
   docker run --rm --gpus all nvidia/cuda:12.0-base nvidia-smi
   ```

Then [switch the card on](#switch-the-card-on).

---

## Docker Desktop memory

Docker Desktop gives containers only part of the computer's memory, and Lumogis can only count that part. On a computer with 32 GB, Docker may get 16 GB, and Lumogis then has no local AI model.

- **Windows with WSL 2:** WSL decides how much Docker gets. Open (or create) the file `.wslconfig` in your user folder, add these two lines, then run `wsl --shutdown` in PowerShell and start Docker Desktop again:

  ```
  [wsl2]
  memory=30GB
  ```

  On a smaller computer write a smaller number: `memory=8GB` with 16 GB, `memory=5GB` with 8 GB.

- **Docker Desktop with a memory slider:** raise it under **Settings → Resources**.

When memory is what is missing, **Settings → AI models** shows how much Lumogis can use.

---

## macOS

Docker Desktop on a Mac can't use the graphics chip, so Ollama inside Docker runs on the processor only.

You can install Ollama on the Mac itself, which does use the graphics chip, and point Lumogis to it:

1. Install a current version of Ollama: https://ollama.com/download/mac
2. In your `.env`:

   ```
   OLLAMA_URL=http://host.docker.internal:11434
   ```

3. Download the search model:

   ```bash
   ollama pull nomic-embed-text
   ```

4. Run `docker compose up -d`, without the graphics card file.

Lumogis can't check a computer outside Docker, so it starts without a local AI model. To use Gemma 4 12B, run `ollama pull gemma4:12b-it-qat`, then open **Settings → AI models** and press **Use as the standard model**. We have not tested this on a Mac.

The same applies when Ollama runs on another computer.

---

## AMD graphics cards (Linux)

`docker-compose.gpu.yml` is for NVIDIA only. An AMD card needs your own compose file with ROCm, which we have not tested. See the [Ollama documentation](https://docs.ollama.com/gpu). Lumogis does not count an AMD card when it chooses the model.

---

## Settings of the graphics card file

The file sets these for every model Ollama loads. You can change the first two in `.env`, then run `docker compose up -d`.

| Setting in `.env` | Default | What it does |
| --- | --- | --- |
| `OLLAMA_CARD_RESERVE_MB` | `1536` | Graphics memory, in MB, that Ollama leaves free for the search model and for reading photos |
| `OLLAMA_KEEP_ALIVE` | `30m` | How long a model stays loaded after its last answer |
| `OLLAMA_FLASH_ATTENTION` | `1` | Saves graphics memory, together with the next one |
| `OLLAMA_KV_CACHE_TYPE` | `q8_0` | How compactly Ollama keeps what the model has read |
