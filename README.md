![Lumogis](branding/readme-banner.svg)

**[Install](#install)** · **[Help](docs/help.md)** · **[Documentation](docs/README.md)** · **[What's new](CHANGELOG.md)**

# A private AI for your household

Lumogis runs on a computer in your home. It reads the documents and email you give it. Everyone in your household can ask it questions in a web browser or on a phone, and gets answers that show where they came from. Each person's things stay theirs until they share them. The answers come from AI models that run on your own computer, and nothing goes to an online AI unless you add one.

**Lumogis is young.** It changes often and you will find rough edges. Our releases are installed and tested automatically on Linux before they are published. You need to be comfortable typing a few commands into a terminal.

![Ask the letter from school. Asked what is left to do for Mia's school camp, Lumogis lists the permission form and the payment with their dates, the medicine and the packing](branding/screenshots/ask.webp)

![Say it once, it remembers. Lumogis finds the payment date in the camp letter, shows the sentence it comes from and offers a reminder two days earlier](branding/screenshots/remind.webp)

![Your day on one page. The Today page on two phones, with appointments, a reminder, three emails that need an answer and an open garage door](branding/screenshots/today.webp)

![See how it all connects. The map around Mia, with lines to her family, her school and an address, and the documents that mention them](branding/screenshots/map.webp)

*The pictures show a made-up household.*

## What it does

| What | In plain words |
|---|---|
| Documents | Reads PDF (`.pdf`), Word (`.docx`), text and Markdown (`.txt`, `.md`), Jupyter notebooks (`.ipynb`) and pictures of pages (`.jpg`, `.jpeg`, `.png`, `.webp`; reading text from pictures can be switched off). |
| Questions and search | Finds things by meaning and by exact words. Answers about your documents say which ones they used. |
| Household sharing | Everyone has their own account. You can share a document with the whole household. |
| Email | Connects to your mailbox, sorts and searches your mail, and helps you write replies. It asks before sending, unless you tell it not to. |
| Paperless-ngx | If you keep scanned papers in paperless-ngx, each person can connect their own archive and ask about it. |
| Phone and voice | Use it in a phone's browser. Chats are saved on your computer and carry on across devices. You can also speak your questions; on phones this needs the secure home address. |
| News and web pages | Follows the news feeds and web pages you choose. |
| Knowledge graph (optional) | Can show how the people, places and projects in your files relate to each other. It needs about 2 GB more memory. |

An early desktop search app is on the [Releases page](https://github.com/lumogis/lumogis/releases/tag/search-v0.7.0). Lumogis Web is the main way to use Lumogis.

The [full list of what Lumogis can do](docs/capabilities.md) has more detail.

## What you need

- A computer that runs Linux, macOS or Windows 10 or 11, with [Docker](https://docs.docker.com/get-docker/): Docker Desktop on Mac and Windows, Docker Engine on Linux. Our release checks test Linux only.
- **Recommended:** 32 GB of memory and an NVIDIA graphics card with 12 GB, [switched on for Lumogis](docs/guides/gpu-setup.md) before the first start; on Windows, also [give Docker enough memory](docs/guides/gpu-setup.md#docker-desktop-memory). Lumogis then uses Gemma 4 12B, its standard model. Have 35 GB of free disk space; the first download is about 14 GB. A card with 8 GB should be enough, but we have only calculated that, not tested it.
- **All other computers:** Lumogis also installs from 8 GB of memory, with or without a graphics card. Without 32 GB and an NVIDIA card (so on Macs too, which we have not tested) it has no local AI model: your documents and search work, and chat needs an online AI key that you add, with online AI allowed in the privacy settings. Have 30 GB of free disk space; the first download is about 7 GB.

The [quick start](docs/deployment/quickstart.md#prerequisites) has the details for each system.

## Install

You download two files into an empty folder and start Lumogis. Nothing is built.

**Mac and Linux:**

```bash
mkdir -p ~/lumogis && cd ~/lumogis
curl -fsSL -o docker-compose.yml https://github.com/lumogis/lumogis/releases/latest/download/docker-compose.yml
[ -f .env ] || curl -fsSL -o .env https://github.com/lumogis/lumogis/releases/latest/download/example.env
docker compose up -d
```

**On Windows,** use an Ubuntu window: run `wsl --install` in PowerShell once, restart, switch on **Settings → Resources → WSL integration** for Ubuntu in Docker Desktop, open Ubuntu and use the commands above. Keep the folder inside Ubuntu, not on `C:\`.

Then open **http://localhost/** straight away and **create the admin account** with your email and a password of at least 12 characters. Until you do, anyone who can reach this computer can create it. Lumogis creates its own secret keys on the first start and saves them in the file `.env`, so keep a copy of that file.

**To update**, back up first ([how to back up and update](docs/deployment/upgrading.md)). Then use **Update now** under **Settings → Health and backups**, or run this in the same folder.

```bash
docker compose pull && docker compose up -d
```

This fetches the new programs, not a new `docker-compose.yml`. When the release notes say that file changed, [download it again](docs/deployment/upgrading.md#when-the-compose-file-changed) first.

The [quick start](docs/deployment/quickstart.md) walks you through the first run and the common problems.

## What leaves your home

By default the answers come from a model on your own computer, and your questions are not sent to an online AI. Lumogis does use the internet to download its software and models, to check for a new version when an admin opens it, and for what you switch on yourself, such as email, news feeds, web search, an online AI or a secure home address. It has no analytics and sends nothing about how you use it to anyone.

[Every connection Lumogis makes is listed here](TELEMETRY.md).

## Get help

- Start with [help](docs/help.md).
- Questions and ideas go in [Discussions](https://github.com/lumogis/lumogis/discussions).
- Faults go in [Issues](https://github.com/lumogis/lumogis/issues).
- For anything else, write to [hello@lumogis.ai](mailto:hello@lumogis.ai).
- For a security problem, write to [security@lumogis.ai](mailto:security@lumogis.ai) and do not post it in public. [SECURITY.md](SECURITY.md) says how.

## What it costs

Everything that runs at home is free. A paid option for reaching Lumogis from anywhere, and for a backup outside your home, may come later.

## For developers

- [How Lumogis is built](ARCHITECTURE.md)
- [Extending Lumogis](docs/extending/extending-the-stack.md) and [community plugins](COMMUNITY-PLUGINS.md)
- [Running from the source code](docs/deployment/quickstart.md#for-contributors-run-from-a-git-checkout)
- [Testing](docs/development/testing.md)
- [Contributing](CONTRIBUTING.md), with a [guide for first-time contributors](CONTRIBUTING-BEGINNERS.md)
- [Reference manual](docs/LUMOGIS_REFERENCE_MANUAL.md) and [design decisions](docs/decisions/)

Lumogis is licensed under [AGPL-3.0-only](LICENSE); see [NOTICE](NOTICE). This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).
