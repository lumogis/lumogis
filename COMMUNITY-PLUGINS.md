# Community Plugins

Extensions built by the community for Lumogis.

Community extensions run **out of process**, as **capability services**: a container of your own that serves a manifest over HTTP, which Core discovers. See the [capability contract](docs/extending/capability-contract-v1.md). In-process plugins, signal sources, action handlers, storage backends and extractors are part of Core: changes to them go through a pull request ([Extending Core with code](docs/extending/code-extensions.md), [extractors](docs/extending/extractors.md)).

This list is the discovery mechanism until a registry exists. To add your capability service, open a pull request to this file; see [Submitting a community plugin](CONTRIBUTING.md#submitting-a-community-plugin).

> **Note:** Community extensions are not maintained by Lumogis. Review the source before you run one, and understand what data its tools receive.

---

## Wanted integrations

Nothing here is implemented or endorsed by Lumogis yet: these are **gaps worth filling** with a capability service.

| Integration | Difficulty | Notes |
|---|---|---|
| Proton Drive | Medium | Privacy-first cloud storage; strong alignment with local-first values |
| Synology NAS | Medium | DSM API; large self-hosted community |
| WhatsApp | Medium | Often via a `whatsapp-web.js`-style bridge; **unofficial**, so check the provider's terms and your jurisdiction |
| Telegram | Low | Bot API; widely documented |
| Notion | Medium | Search, create and update pages |
| Slack | Low | Send and read messages |

---

## Capability services

| Service | What its tools do | Author |
|---|---|---|
| *No entries yet. Be the first.* | | |

To add yours, publish your image and source with a README that explains installation, configuration and use, then open a pull request that adds one row:

```markdown
| [Service name](https://github.com/you/your-service) | One sentence description. | @handle |
```

Your pull request changes only this file.

---

## Looking for a first contribution to Core?

- [Open good first issues](https://github.com/lumogis/lumogis/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)
- [Open help wanted issues](https://github.com/lumogis/lumogis/issues?q=is%3Aissue+is%3Aopen+label%3A%22help+wanted%22)
