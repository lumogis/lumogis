# Telemetry

## Lumogis collects nothing.

Not because we disabled analytics.
Not because we turned off a setting.
Because there is no mechanism.

Lumogis runs on your hardware. Your documents, your voice captures,
your sessions — they live on your machine.
Lumogis sends no telemetry. The connections it does make to the outside are each
listed below, and the one Lumogis service among them, the name service for a
secure home address, is opt-in.

## How to verify

1. The orchestrator source code is published under AGPL v3:
   https://github.com/lumogis/lumogis
2. In a checkout: `make verify-no-telemetry`. It searches `orchestrator/` for the
   analytics libraries `posthog`, `mixpanel` and `amplitude`, and prints `OK` when
   there are none.
3. On any install, including one from the Release files: run Lumogis with a network
   monitor (Wireshark, Little Snitch, mitmproxy) on the host, and compare the
   outbound connections you see with the list below.

## The search database

The search database (Qdrant) can report usage to its maker, and Lumogis switches
that off (`QDRANT__TELEMETRY_DISABLED` in `docker-compose.yml`). **Up to version
0.17.0 it was on:** Qdrant sent reports to `telemetry.qdrant.io` every hour.
According to [Qdrant's telemetry page](https://qdrant.tech/documentation/guides/usage-statistics/)
they hold information about the system (such as processor, memory and disk type),
timings and counters, and reports of critical errors, with names and addresses
hashed and large numbers rounded. To switch it off on an existing install, take
the new `docker-compose.yml`.

## What does leave your machine (with your knowledge)

When you configure a cloud LLM provider (Anthropic, OpenAI, etc.)
and use cloud routing:
- A question goes to an online model when you pick it, or when Auto finds a chat
  too long for the model at home, or finds no model at home, and the privacy
  level allows it
- The model gets the question, the chat so far, your personal instructions, the
  facts Lumogis keeps about you and facts other members shared with the
  household, the passages Lumogis picked, any attached files or pictures, and
  what the model looks up in your files, memory and connected home while it
  answers
- An admin can also give an online model background work, such as feed summaries
  or finding how the people and places in what you add are connected; it then
  gets the text for that work
- The chat shows which model answers, and local models are marked. Online AI is
  off until an admin allows it and there is an API key for the service, and
  a member can choose a stricter privacy level for themselves. There is no
  separate notice before each message
- The household's **privacy level** is set in **Settings → Privacy** (admins), and has these choices:
  - **Local only** (the default): nothing a member asks leaves this computer.
  - **Local AI + online lookups**: the AI still runs here; the level also allows online lookups, such as web search when an admin turns it on and reading the pages behind links saved in notes. What a lookup sends is described with that feature.
  - **Online AI, cleaned**: a question can go to an online AI service only as text in which Lumogis has hidden the names and numbers it finds, and only after the member who asks has read that text and pressed Send. The service gets exactly that text and a fixed instruction about the labels, with the household's key and from this home's internet address. With a model used through a subscription, the subscription's own program adds text that Lumogis can't show, which can include the account's email address. No photo, file, tool or web search goes with it. The names are found and put back on this computer. What hiding can't do is in [Online AI with names and numbers hidden](docs/guides/online-ai-cleaned.md#what-hiding-cant-do).
  - **Online AI allowed**: questions can also go to the online AI services that are set up, as they are.

  A member can choose a stricter level for themselves, never a looser one. The levels do not cover connections an admin sets up (mailbox, Paperless, feeds, phone notifications, backup, remote access), the update check, model downloads and the home address, or what Lumogis may do on its own.
- A member's personal instructions (Settings → How Lumogis answers you) are part of the system prompt of every chat of that member, so they go to an online model along with the message when you pick one and the privacy level allows it. They are not sent anywhere else, and nothing new is contacted.
- The facts Lumogis keeps about a member, and facts other members shared with the household, go with a chat to whichever model answers it, also an online one, unless the member switches off using facts. Nothing new is contacted.
- Files and photos attached in a chat, including those attached earlier in the same chat, go to an online model when you pick one for that chat and the privacy level allows it; photos are sent as resized copies without location or camera data.

When speech-to-text is on (it is in an install from the Release files):
- The speech engine (Speaches) downloads the speech model from `huggingface.co`
  the first time Lumogis installs it, and again if you reset it, and checks the
  model for updates when it starts. These requests name the model; they carry no
  audio, transcript or Lumogis data. The engine's own usage reporting is switched
  off (`HF_HUB_DISABLE_TELEMETRY=1`). Measured with the engine's network traffic
  captured over a restart and two transcriptions: `huggingface.co` was the only
  destination.
- Spoken answers (the **Talk** button and Read aloud) use a voice model from
  the same engine. It downloads the voice model (Kokoro, about 330 MB) from
  `huggingface.co` once, naming the model only. The text that is spoken goes
  to the engine on your own computer and stays there; it is never logged. The
  fallback voice is the browser's own on-device voice, and a voice the browser
  marks as remote is never used. Turn spoken answers off with
  `TTS_BACKEND=none`.
- Turn it off in `.env` (`STT_BACKEND=none`, `TTS_BACKEND=none`, remove `stt`
  from `COMPOSE_PROFILES`) and nothing is contacted; see
  [Speech-to-text](docs/deployment/quickstart.md#speech-to-text).
- `make verify-no-telemetry` checks Lumogis's own code in `orchestrator/`, not
  this engine.

When an admin opens the local models settings (**Settings → AI models**),
Lumogis asks `ollama.com` for the list of models. The request carries nothing of
your household.

When an admin turns on better search ranking (**off by default**), Lumogis
downloads its model (about 1.1 GB) from `huggingface.co` and looks there for a
newer copy when it starts. The requests name the model and carry none of your
data.

When **Connected AI apps** is switched on (`LUMOGIS_MCP_ENABLED=true` in `.env`;
off by default), the first time a connected app searches Lumogis's memory and
finds something, Lumogis downloads a small ranking model
(`cross-encoder/ms-marco-MiniLM-L-6-v2`, about 90 MB) from `huggingface.co`, and
looks there for a newer copy when it loads the model again after a restart. The
requests name the model and carry neither the search nor anything it found. Set
`RECALL_RERANKER_BACKEND=none` to do without it.

Lumogis also fetches a small word-counting file (`cl100k_base`) from
`openaipublic.blob.core.windows.net`, OpenAI's public file store, the first time
it needs it: when it reads documents from a Paperless archive, or when the search
model cannot count words for itself. The request asks for that file and carries
none of your data. The file is fetched again after an update.

When web search is on (an admin turned it on in **Settings → Web search**; it is off by default):
- A member who turns on **Search the web** in a chat sends a few search words from this home's internet address, through a search service that runs on this computer (SearXNG), to Brave and Mojeek. Nothing else is sent: not the message, the chat, an answer, your documents or your memory. Members can search only while their privacy level is above **Local only**. A question sent with names and numbers hidden never searches.
- A member who switches on **Deep research** for a question sends search words that the model on this computer wrote from that question, to Brave and Mojeek as above and also to **Wikipedia** (`<language>.wikipedia.org`, directly from Core; only deep research asks it), and Lumogis opens some of the pages found, so those sites see this home's internet address. Documents, notes, mail, memory and earlier chats are never sent. The words, the addresses and the page texts are not logged; the activity record notes each search without the words.
- A model on this computer writes the search words from the one message the member sends that time (a tapped suggested question never searches). A fixed check refuses words that look like an e-mail address, a run of six or more digits, an IBAN or a link with a password. It does not catch names, street addresses, postcodes, number plates or dates written with `/`, so the claim is "a short query", not "nothing personal".
- Lumogis does not log the search words and does not write them to the activity record. The words are sent in the body of the request, so they are not in an address. The search service's own access log is switched off and its container logs are capped at 2 MB. The answer shows the words that were sent, and so does a chat shared with the household.
- Started with the network cut, the search service logged no connection attempt before its first search (its log, not a packet capture). If it ever contacts an engine on its own, that carries nothing a member asked.
- Turn it off in **Settings → Web search** and nothing is contacted. `make verify-no-telemetry` checks `orchestrator/` only, not this service.

When an admin connects Home Assistant or Frigate (**Settings → Apps → Home Assistant**; nothing is connected by default):
- Lumogis reads your own Home Assistant and Frigate on your home network. It reads the house when a member asks about it, opens **Today**, **Lists** or an answer that shows a camera, or links a speaker, when an admin opens the Home Assistant page, and once a day for the morning message. Nothing read is sent to anyone outside your home, or copied or kept, apart from what is listed next.
- A browser notification of the morning message can name things in the house; it goes through your browser maker's push service.
- If **Talk** is switched to use Home Assistant's speech recognition, the recordings go to your own Home Assistant. Shared lists and saved automations are written to it.
- An answer that mentions a camera keeps, for up to four events each time it looked at the house, Frigate's id of the event, the one line saying what the camera saw, the event's start time and whether it was a person. Its picture is read from Frigate each time the answer is opened and first comes on screen, passed to the member's browser and not stored. No model looks at it. When the answer came from an online model the member picked, the page shows a link to Frigate instead and asks for no picture; when Auto went online there is neither.
- If you use Lumogis at a Home Assistant speaker, Lumogis also writes to your own Home Assistant on your network (an ordinary device's service call, or an announcement on the speaker), only at a speaker's request after Lumogis's own checks, or when a member approves it or asks for it to be read aloud. Home Assistant sends sentences to Lumogis, not the other way round. No new outside host is contacted.
- If a member picks a named online model themselves, and the household privacy level is **Online AI allowed**, the answer's source text goes to that model like any other answer. Under **Auto** it stays on this computer.
- Remove the connection and nothing is contacted. `make verify-no-telemetry` checks `orchestrator/` only.

When a member uses the browser extension (**Settings → Lumogis in your browser**; nothing is installed by default):
- The extension talks to your own Lumogis and to the sites the member allows, and to nothing else. It has no analytics.
- The search words go to the chosen site from the member's own browser, with whatever account is signed in there. Lumogis opens up to 12 offers of that site in that browser.
- Each offer's text goes to your own Lumogis and is read by the model on your computer, never by an online model. For a search in the panel, Lumogis stores and logs none of it. This holds at every privacy level, **Local only** included, because the browser is what contacts the site.
- A price check asked for in a chat needs **Local AI + online lookups** or higher. Lumogis keeps that search for about a day, and the offers' titles, prices and links become part of the chat, so they go to whichever model answers later messages in it, also an online one.

When a member saves a link in a note and their privacy level allows online lookups, Lumogis reads that page: it contacts the page's own site from this home's internet address and asks for the page at the saved address, with no cookies; the request names the Lumogis version and the project's web address, and carries nothing else about the member. The address is sent as it was saved, so anything in it reaches that site. Lumogis does not open links that look private or one-time (sign-in, confirm, unsubscribe or token links) unless the member presses **Read the page** on that link. It reads at most three links per note, only pages on the public internet on the standard web ports, and ignores any proxy setting (an install that reaches the internet only through a proxy reads no links). At Local only nothing is read, and `LUMOGIS_NOTE_LINK_READS=false` turns link reads off for the whole install. The page's words are kept with the note, found by the notes search and recalled in chat as untrusted outside text (a chat that uses them runs without tools); they are not shared with the household and Lumogis does not learn from them. The setting `LUMOGIS_ALLOW_PRIVATE_OUTBOUND_URLS` does not apply to these links.

When you install or update Lumogis:
- Docker downloads the Lumogis images from `ghcr.io` and the other images
  (PostgreSQL, Qdrant, Ollama and the speech engine) from Docker Hub and `ghcr.io`.
- On first start Lumogis asks Ollama to download local models from Ollama's
  model registry: the search model (`nomic-embed-text`) and, on a computer with
  32 GB of memory and the graphics card switched on, a chat model, Gemma 4 12B
  (`gemma4:12b-it-qat`). Other computers get no chat model. After that they run
  offline. An update downloads no other chat model by itself. Leave out the chat
  model with `OLLAMA_EXTRA_MODELS=` (empty) in `.env`.

When an admin opens Lumogis, to see whether there is a newer version (also shown in **Settings → Health and backups**, Software updates):
- Lumogis asks GitHub (`api.github.com`) for the newest Lumogis release and keeps
  the answer for an hour. If GitHub can't be reached, it asks again the next time
  an admin opens Lumogis. The request names only the Lumogis repository; it
  carries no data about you or your install. Switch it off with
  `LUMOGIS_UPDATE_CHECK_ENABLED=0`.
- When an update is available and the install is eligible, the same section also
  downloads the release's small `update-manifest.json` from `github.com` (GitHub
  redirects the download to its own download host) and keeps it for an hour. After
  a failed download it waits five minutes before it tries again. The file says
  whether the release can be installed from Settings; it carries nothing about you
  or your install. The same switch turns it off.
- **Update now** (admin-started) pulls the new images from `ghcr.io`, the same
  registry a hand update uses.

When you turn on the secure address (**Settings → Home address**; off by default):
- Lumogis registers with Lumogis's name service (`dns.homes.lumogis.app`), sending
  this computer's public device key and its home-network address (for example
  `192.168.1.20`). The name and that address become visible in public DNS.
- Caddy gets the certificate from Let's Encrypt, so the name appears in public
  certificate logs. See [Secure address at home](docs/deployment/remote-access.md#secure-address-at-home).
- To limit misuse, the service also keeps the internet address the request came
  from (for IPv6, its first half): while the name is active, and for up to 7 days
  after the first certificate even if you turn it off.
- When the computer registers, the service also keeps its full internet address
  for up to an hour, to limit how often one address can register.
- Turning it off removes the name from public DNS as soon as Lumogis reaches
  the service. If it can't for 7 days, it stops trying and the name can stay.
  The service keeps the name and the public key, so that the same name works
  again. After that, nothing is contacted while it stays off.

When you connect something yourself (all off until you set them up):
- A mailbox (IMAP and SMTP), Paperless, a news feed or web page, a cloud AI
  provider, ntfy or browser notifications: Lumogis talks to the server you named
  (with Paperless, the word-counting file above is the one extra download).
  Browser notifications go through your browser maker's push service.
- A calendar (**Settings → Calendar**): when a member checks or adds one, and then
  every hour, Lumogis contacts the address of their private link or their calendar
  login's server, for example Google, Proton, Outlook, iCloud or your own Nextcloud.
  It only reads: the service gets the link or the login, and sees your home's
  internet address.
- A calendar server, a news feed or a web page can send Lumogis on to another
  address, for example when it has moved or the feed is kept elsewhere. Lumogis
  then contacts that address too.
- An Outlook mailbox set up with Microsoft sign-in also talks to
  `login.microsoftonline.com`, Microsoft's sign-in service.

Everything else stays on your machine. Lumogis has no analytics and sends nothing
about how you use it to anyone.
