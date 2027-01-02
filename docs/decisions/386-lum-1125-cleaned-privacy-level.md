# ADR-386: A fourth privacy level for approved, cleaned questions, and a lock on every online model call

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** Thomas (2026-12-23, plan for online models with names and numbers hidden); detailed in planning (claude-opus-5-6)
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1125
**Amends:** [ADR 358](358-lum-1092-privacy-levels.md) (three levels become four; the one check per use stands)

## Context

ADR 358 has three privacy levels and says that a new one needs a stated reason. LUM-1046 lets a member send a question to an online model after Lumogis has hidden the names and numbers it finds in it and the member has read and approved the result. **The reason for a level of its own:** a cleaned, approved text is a different thing to send than the raw question. A household may want the first and refuse the second, and none of the three levels says that.

A level alone is not enough. About ten features ask Core for a model. Until now the level was checked when a feature asked for one, not when it used it, and a feature that forgot a new rule would have sent raw text.

## Decision

**Level.** "Online AI, cleaned" (`allow_cleaned`) stands between Local AI + online lookups and Online AI allowed.

| Level | Stored | Online lookups | Approved, cleaned text to online AI | Raw text to online AI |
| --- | --- | --- | --- | --- |
| Local only (default) | `local_only` | no | no | no |
| Local AI + online lookups | `allow_lookups` | yes | no | no |
| Online AI, cleaned | `allow_cleaned` | yes | yes | no |
| Online AI allowed | `allow_cloud` | yes | yes | yes |

The new use is `OutboundUse.ONLINE_AI_CLEANED`. `ONLINE_AI` keeps its meaning, raw text, so everything that already asks for it stays at home at the new level without being changed: speakers, background jobs, follow-up questions and other apps that use the chat address.

**Lock.** `config.get_llm_provider` hands out every online model inside `services.online_call_lock.OnlineCallLock`. On **each call**, directly before anything is sent, the lock reads the caller's level again. Without an approval the level must allow raw text. With one, the call must hold exactly the approved text (a digest over the system text and every message), for the approved member and model, and no picture, file, tool or reply schema; that holds at Online AI allowed too. Anything else raises an error, is audited without its text, and sends nothing. The lock is made per request and never cached, and sits outside the circuit breaker, because a refusal is not a provider failure.

**Choosing it.** Members may choose it when the household's level is the same or looser. A link that Lumogis shows an admin where an online model is blocked opens Settings → Privacy with the cleaned level selected, not saved. A household already on Online AI allowed keeps it and is offered the cleaned level once; saving any level answers the offer.

**Switch.** The level is behind the feature flag `CLEANED_ONLINE_AI`, off until the preview exists. While it is off the level can't be chosen, and a stored one reads as the next stricter level.

**Ollama's online service.** A model that Ollama passes on to its own online service (tag `cloud` or `…-cloud`, or a `remote_host` in Ollama's list, or the host `ollama.com`) counts as online. Before, it counted as local, because Core reaches it through the Ollama at home.

**Which earlier answers may go (note, 2026-12-23).** An earlier answer goes with a cleaned question only when Core can show what it was made from. **Once any earlier turn of the shown path has stayed home, every later answer that was not itself made from cleaned text stays home too**, because a follow-up can repeat what stayed home without naming a source. A turn that failed or is still running never goes, and counts only when it would have stayed home. An answer from documents is judged on the passages it was made from as well as on each document's beginning. A long chat with one private turn therefore sends less history: unclear stays home.

**What counts as at home (note, 2026-12-26).** An entry counted as local when "ollama" stood anywhere in its `base_url`, so a hosted Ollama passed the Local only level. It now also has to lead home: found by asking Ollama, the `OLLAMA_URL` address, this computer, a private network address or a name that leads only to such addresses, or a host in `EMAIL_LLM_ALLOWLIST`. A name that can't be looked up, and a lookup the egress guard refuses, count as not at home. Tailscale addresses count as online unless named in one of the two ways. `is_ollama_config` is unchanged, because it says how to talk to the server, not where it is. The address is checked when a model is prepared for a turn, not at each call in it.

## Alternatives considered

- **Trust each feature to follow the rule.** One that forgets would leak; now it gets an error.
- **Check only when a feature asks for a model.** An object kept across a changed level would go on sending.
- **A yes or no "approved" mark on the call.** It says nothing about the text that is sent.
- **Let approved text go at the lookups level.** It would quietly change what a household agreed to.

## Consequences

- **Easier:** a new feature is safe by default. A test runs every feature that asks for a model at the cleaned level and fails when a new one is not in its list, when a model client is built anywhere else, or when anything but the agreed place makes an approval.
- **Harder:** the whole outgoing text must be ready before the member approves it. Each online call reads the level from the database once more.
- **Rolling back:** migration 116 only widens the values a member's choice may have. A version with migration 105 reads the new value as Local only. Version 0.17.0 and older read an unknown member choice as no limit, so the SQL written in migration 116 has to run before going back that far.
- **Egress ceiling:** when it is switched on, its list of hosts is fixed at start and holds the online AI hosts at the cleaned level. The lock, not the ceiling, decides what goes there.
- **Not covered:** a capability service that calls an online model itself; its tools are ruled by what Lumogis may do on its own. A `models.yaml` entry written by an operator that points to a local copy of an Ollama online model under a plain name, or to a home model behind an online `proxy_url`, counts as local.

## Revisit conditions

- Someone wants to send pictures or files at the cleaned level.
- A background job should send cleaned text without a person approving it.
- A second online use needs approval and doesn't fit a digest of the text.

## Status history

- 2026-12-23: Draft in planning; critique corrected the rollback claim and added the Ollama rule.
- 2026-12-23: Finalised in verification.
- 2026-12-23: Note on which earlier answers may go, after a second-model review.
- 2026-12-23: The feature flag `CLEANED_ONLINE_AI` is removed, so the level can always be chosen and a stored one is in force; this replaces **Switch** above. A leftover env line that names the flag is ignored. The link that selects the cleaned level for an admin now does so only while the text cleaner is on.
- 2026-12-26: Note on what counts as at home, after a second-model code review.
