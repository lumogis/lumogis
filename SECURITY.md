# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| Latest release (0.11.x today) | Yes |
| Older releases | No |

## Reporting a Vulnerability

**Do not open a public GitHub issue for security bugs.** Public disclosure before a fix is available puts all users at risk.

### GitHub Private Vulnerability Reporting

If you have a GitHub account, you may also use **GitHub Private vulnerability reporting** on **`lumogis/lumogis`** when it is enabled. This keeps the thread on GitHub’s platform and is subject to **GitHub’s terms and data handling**.

### Email reporting

Email **lumogis@pm.me** (ProtonMail). This path is intended to stay available even when you cannot or prefer not to use GitHub.

Include in your message:

- A description of the vulnerability
- Reproduction steps (as minimal as possible)
- Your OS and Docker version
- Whether you believe it is already being exploited

**Choose whichever channel fits your threat model** — either is acceptable for valid reports.

**Do not open a public GitHub issue** for undisclosed security bugs.

We aim to acknowledge all reports within **48 hours**. After acknowledgement, we provide **status updates at least every 14 days** while remediation work is ongoing.

For **confirmed** vulnerabilities we target issuing a coordinated fix or advisory within **90 days** by default. Some fixes take longer when they span multiple components — we explain extensions and revised timelines rather than silently delaying.

If we judge there is **material risk of active exploitation** (maintainer judgement informed by credible signals such as in-the-wild exploitation or authoritative third-party confirmation), we **accelerate** coordination toward earlier disclosure.

These timelines describe **maintainer intent**, not an undertaking that binds Lumogis in every jurisdiction — volunteer bandwidth may occasionally delay responses.

If you have not heard back within **14 days** of your initial mail, please **send one polite follow-up** (spam filters happen).

Concurrent reports may receive **bundled status updates** when effort is constrained.

## What to Expect

1. We confirm receipt of your report.
2. We investigate and confirm the vulnerability.
3. We develop and test a fix in a private branch.
4. We coordinate a disclosure date with you.
5. We publish the fix and, **if you requested credit**, credit you as above; otherwise we keep public credit **anonymous by default**.

## Credit Policy

If you **ask to be credited**, we will include your chosen name/handle (and optional link) in `CHANGELOG.md` and in the GitHub Security Advisory body when one is published.

If you **do not** ask for credit, we default to **anonymous** acknowledgement in those public surfaces (subject to mandatory legal disclosure).

## Coordinated disclosure

Please **do not publicly disclose** details of a vulnerability until we agree a coordinated release date that protects users.

We work towards **coordinated publication** alongside the fix or advisory. Default target is **90 days** after acknowledgement for confirmed issues, with faster timelines when exploitation risk warrants it, and documented extensions when fixes are unusually complex.

If we cannot meet a timeline, we explain why and propose next steps rather than going silent.

## Safe harbour for security research

This section is **not legal advice**. It summarises **community norms** we follow for **good-faith** security research coordinated through this policy. In this policy, **we** means **Proptagon Pty Ltd**, which owns and maintains Lumogis.

If you comply with this policy’s scope and reporting instructions, **we intend not to pursue legal action against you** solely for testing and reporting activities that we reasonably believe were **necessary** to discover and responsibly disclose a security issue.

Good-faith research **does not** include (for example): harming people or accessing their data without authorisation; destructive testing against systems you neither own nor operate with explicit permission; sustained denial-of-service attacks; violating applicable law; harvesting unrelated personal data.

We may still collaborate with authorities for **bad-faith** or **out-of-scope** activity.

## Reporter information

Your report may include contact details and reproduction materials. Access is limited to **maintainers triaging and fixing the issue**. We retain report content **only as long as reasonably necessary** to remediate and publish a coordinated disclosure, except where law requires otherwise.

We currently use **`lumogis@pm.me`** for **both** vulnerability reports and **Code of Conduct** enforcement mail. They are handled under **different processes** — please put “**security:**” in the subject for vulnerability mail.

## Scope

In scope:

- `orchestrator/` — all Python services, routes, and adapters
- `mcp-servers/` — MCP server implementations
- `postgres/` — SQL schema and init scripts
- Docker Compose stack configuration
- Authentication and permission boundaries
- `clients/lumogis-web/` — Lumogis Web SPA surface
- `docker/caddy/Caddyfile` — edge / reverse-proxy configuration we ship
- **GitHub Actions workflows, release automation, or registry-integrity concerns** affecting this repository are **accepted** through the **same private channels** above. **Published** **`ghcr.io/lumogis/lumogis-orchestrator`** and **`ghcr.io/lumogis/lumogis-web`** images built from the public **`lumogis/lumogis`** default branch or release tags carry **GitHub-hosted SLSA Level 2 build-provenance attestations** verifiable with **`gh attestation verify`** — see **`docs/capabilities.md`** (**Verifying image provenance**). **Automated regression guards** (actionlint + structural checks and post-publish **`gh attestation verify`**) live in the public repo: **[`attestation-guard.yml`](https://github.com/lumogis/lumogis/blob/main/.github/workflows/attestation-guard.yml)** and **[`attestation-verify.yml`](https://github.com/lumogis/lumogis/blob/main/.github/workflows/attestation-verify.yml)** on **`lumogis/lumogis`** (LUM-276). **Maintainer review:** every change to this repository, workflows included, is made and reviewed in the maintainer's development line and reaches this repository through the release export; pull requests here are reviewed and carried over, not merged as they are. `main` rejects force-pushes and deletion, workflows from outside contributors need maintainer approval before they run, and release tags cannot be moved or deleted, and fork pull requests receive no secrets. Attestations improve **detectability** of supply-chain tampering but do not replace review.

Out of scope:

- Vulnerabilities in third-party dependencies (report upstream)
- Denial of service via resource exhaustion on self-hosted instances
- Issues requiring physical access to the host machine

## Lumogis Web chat transcripts (LUM-162, LUM-994)

Lumogis Web saves every chat on your instance, as you go: the messages are stored in the Postgres tables **`web_conversations`** and **`web_messages`** (there is no sync switch). Data stays on your hardware. A chat started with no `conversation_id` (another client calling the chat API, or Lumogis Web's temporary chat) is not saved. A saved answer also keeps the list of document paths it cited (file path, chunk number and score). A later document delete or un-share does not edit it, just as it does not edit the answer text that quoted the document; deleting the chat removes both.

Chats are kept until deleted, **with every version**: when a message is edited or regenerated, the earlier version stays in `web_messages` (and in your data download) behind the version switcher until the whole chat is deleted. A member can **hard-delete** a chat with **`DELETE /api/v1/conversations/{id}`**: it removes the messages, the summary and their search and graph entries, everywhere, and also works for a chat that has no summary yet. Deleting a member account does **not** yet remove their chats (nor the rest of their data); erasing a removed member's data is tracked as LUM-188. See reference manual §6.

## Security Design Notes

For themes covered in the initial security review (SQL injection, path traversal, MCP boundary, Ask/Do boundary), see **`docs/LUMOGIS_REFERENCE_MANUAL.md`** and the cited **ADRs** under **`docs/decisions/`**.

→ See [TELEMETRY.md](TELEMETRY.md) for telemetry policy and verification.
