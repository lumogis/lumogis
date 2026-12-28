# Lumogis help

Start here if you are setting Lumogis up or something isn't working.

## Install

Download two files and run one command: see the [Quick start](deployment/quickstart.md). What your computer needs, and how big the first download is, are in [Prerequisites](deployment/quickstart.md#prerequisites). To move to a newer version, see [Upgrading](deployment/upgrading.md).

## First steps

- Open Lumogis in your browser and create the first admin account: [Sign-in and the first admin](deployment/quickstart.md#sign-in).
- Invite the household in **Settings → Members and invites**.
- Add feeds and web pages in **Settings → Feeds and web pages**. **Settings → Apps** (admins) lists every optional part, Paperless included, and opens its page.
- Read [What Lumogis knows about you](guides/what-lumogis-knows.md) to see what it keeps and how to change it.
- Optional: an admin can let members look things up on the web from a chat: [Turn on web search](deployment/quickstart.md#turn-on-web-search).

## Phones and other devices

Open Lumogis at the computer's network address, not `localhost`. To put Lumogis on a phone, open **Settings → Phone app** on your computer and scan the code with the phone. If you are at `localhost`, the page first looks up the computer's network address, or asks you for it. On an iPhone, tap **Share**, then **Add to Home Screen**; the app on your Home Screen asks you to sign in once, separately from the browser. On Android, tap **Install Lumogis**; Android offers it at the secure address only, and at the plain address Chrome can only add a shortcut. For HTTPS, the microphone and installing the app on a phone, an admin turns on a secure address in **Settings → Home address**: see [Secure address at home](deployment/remote-access.md#secure-address-at-home). More in [Remote access](deployment/remote-access.md).

On the sign-in page, **Keep me signed in** is ticked: you stay signed in on that device until 30 days pass without using it (an admin can change the time). Untick it on a shared computer, and the sign-in ends when you close the browser, or after 24 hours with Lumogis closed. A Lumogis page left open can keep you signed in, and so can a browser that reopens your last tabs, so use **Sign out** to be sure.

To save links, text and photos from other apps, see [Share to Lumogis](guides/share-to-lumogis.md).

## Backups

Lumogis can keep scheduled copies of your data: see [Backup and restore](guides/backup-restore.md). Keep your own copy of the `.env` file too, because it holds the key that opens your saved passwords ([Sign-in](deployment/quickstart.md#sign-in), point 3).

## When something doesn't work

Start with [Troubleshooting](guides/troubleshooting.md), which is organised by what you see:

- [Lumogis did not start: a data folder does not look right](guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right)
- [Lumogis Web doesn't open](guides/troubleshooting.md#lumogis-web-doesnt-open)
- [The first download seems stuck](guides/troubleshooting.md#the-first-download-seems-stuck)
- [The AI isn't answering](guides/troubleshooting.md#the-ai-isnt-answering)
- [It's slow](guides/troubleshooting.md#its-slow)
- [My phone can't reach Lumogis](guides/troubleshooting.md#my-phone-cant-reach-lumogis)
- [A mailbox doesn't sync](guides/troubleshooting.md#a-mailbox-doesnt-sync)
- [Windows: Docker Desktop or WSL problems](guides/troubleshooting.md#windows-docker-desktop-or-wsl-problems)

For saved passwords and sign-ins to outside services, see [Connected services](guides/connector-credentials.md). For what leaves your computer, see [Privacy: what leaves your computer](../TELEMETRY.md).

## Ask someone

- Questions and ideas: [Discussions](https://github.com/lumogis/lumogis/discussions).
- Faults: [Issues](https://github.com/lumogis/lumogis/issues).
- Anything else: write to [hello@lumogis.ai](mailto:hello@lumogis.ai).
- Security problems: write to [security@lumogis.ai](mailto:security@lumogis.ai) and do not post them in public. [SECURITY.md](../SECURITY.md) says how.
