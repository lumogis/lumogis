# ADR-383: Sign-in is always required, also for a household of one (LUM-31)

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-25
**Decided by:** owner decision Thomas 2026-12-23 ("Lumogis needs always a sign in."; the option is removed, also for a single admin)
**Finalised by:** verification 2026-12-23 (Claude Code, claude-opus-5-6)
**Supersedes:** [ADR 273](273-lum-981-first-admin-setup.md) Decision 1 ("unset means off", existing installs keep what `.env` says); the bi-state `AUTH_ENABLED` of [ADR 012](012-family-lan-multi-user.md)

## Context

With `AUTH_ENABLED=false` every request was the synthetic admin `default`. Security audit #2 (ID-003) found that any website open in a browser on the network could use that: a request with a foreign `Host` and `Origin` and no credential got 200 on the backup, restart, user and token routes. New installs have had sign-in on since ADR 273 and Lumogis Web refuses to work without it, so the mode served only old installs and tests.

The ticket first asked for Host and Origin checks for that mode. The owner chose to end the mode instead.

## Decision

1. **`auth_enabled()` is always true**, in Core and in the graph service. No `.env`, compose or shell value changes it.
2. **The unit tests keep the old mode through a module attribute** (`auth._env_switch_for_tests`), not an environment variable, so no setting can reach it. A test fails when product code assigns it. The branches only that mode used stay for now and are deleted in a follow-up.
3. **An install that ran without sign-in keeps its data:**
   - no account: setup opens, and the claim moves every `default` row and search entry to the new admin (existing code of ADR 273);
   - exactly one account, an enabled admin: the start-up remap uses it. With two or more accounts nothing is guessed;
   - no enabled admin left: a boot warning names `scripts.reset_password --make-admin`;
   - an account somebody else made: `scripts.reset_password --new-email` hands it over (address, sessions, tokens, push subscriptions). Every shell reset also revokes the account's open invites;
   - the knowledge graph: the graph service re-tags `default` nodes and links to the member their Postgres rows moved to, before any pass that deletes orphans. Core cannot do it, because in service mode only the graph service talks to FalkorDB. Without it the hourly orphan sweep would have deleted the shared nodes.
   - an account that was used beside the open install can have the same entry already. A feed, mailbox or Paperless connection then moves whole, as a second, paused one: messages, rules, passwords and filed documents name it by id, in three stores, and merging them one by one kept leaving pieces behind. Removing it in the product removes all of that. A file keeps one index row, the account's own, which takes over the sharing. Of a mere setting the account's own stays and the old one is deleted; a test keeps that list to tables nothing depends on.
4. **MCP tokens made without sign-in are revoked as they move.** Moved unchanged they would act as the real admin for whoever made them. Accounts, invites, connections, permissions, instructions and routines stay, because they cannot be told apart from the household's own; the upgrade notes ask the admin to look through each of them.
5. **`LUMOGIS_PUBLIC_ORIGIN=http://localhost` counts as not pinned.** Compose files up to 0.13.x filled it in when nobody had chosen an address. As a pin it would refuse the first-admin claim from any other address and put `localhost` into invite links.
6. **The owner variables' value `default`** (`INBOX_OWNER_USER_ID`, `INGEST_PATHS_OWNER_USER_ID`) stands for the first admin, or for no owner before there is one.
7. **AI keys from the old dashboard** still move to the system tier on an install that ran without sign-in: `AUTH_ENABLED` is set to something other than `true`, or it is not set and there is no account yet. Elsewhere leftover rows stay, because moving them would switch online models on for members.
8. **The entrypoint always generates the three secrets** and refuses to start when it cannot save them.
9. **`AUTH_ENABLED=true` stays in both env templates**, only because versions up to 0.17 read a missing line as "off": going back to one must not open the install.

## Alternatives considered

- **Keep the mode and add `TrustedHostMiddleware` plus an API-wide Origin check:** rejected by the owner. It would also have refused installs opened by an own domain or a container name.
- **Add those checks, or a double-submit token, with sign-in on:** no gain. Every route outside the bypass list needs a Bearer header, which a browser never attaches by itself and a rebinding page cannot read. The bypassed routes guard themselves (`SameSite=Strict` cookie plus same-origin, the claim's private-host list, single-use tokens).
- **Allow it for one user:** rejected by the owner. The gap does not depend on the number of users.
- **Import mail, calendar, ntfy, Paperless and provider credentials from `.env`:** rejected; ADR 273 records that no such installs are known. The boot log names each setting it no longer reads.

## Consequences

- New code must not read `AUTH_ENABLED`.
- Until the first account is created after such an update, anyone on the network can create it. They already had admin access before the update; the upgrade notes ask for it straight away.
- LibreChat and the old `/dashboard` cannot sign in, so they stop working on those installs, as on every default install since ADR 273.
- The bundled desktop build starts Core without sign-in and without secrets. It must create an account in its first-run wizard before its next build.

## Revisit when

- A way to use Lumogis without a password is wanted again (a trusted device or passkey would be the shape, not an open mode).

## Amendments

* **2026-12-23:** Uploaded files and note attachments from before sign-in stay in the `default` folders; they are not moved, because their paths are part of index entries. The account whose own rows name such a file can export and delete it, and deleting that account removes it. A file that two accounts name is left alone.
* **2026-12-23:** Search points keep the ids made for `default` when they move. So deleting a chat also deletes its summary points by member and chat id, writing a summary again removes the older one, and a re-read document drops points whose id was made for someone else. Notes and saved pages already cleared their points by their own id.
* **2026-12-25 (LUM-1165):** Point 3, the knowledge graph: passes may overlap, with each other and with Core moving the rows, so nothing takes a lock. Of two nodes for one thing the old one stays in the first move, because it holds the history. That move marks its nodes `moved_from_default`; from then on a `default` node is a late write, by work that read its row before Core moved it, and the member's node stays. A node goes as a double only while it and its twin still have the owners the pass saw, checked inside the query that deletes. The orphan pass keeps a `default` node while any member has a row with its id, and any node whose merge record is still under another owner. Checking in every writer that the row is still there was rejected: it leaves a gap between check and write, and costs a read per write for good. A lock around the passes was considered and rejected: it needs its own database connection in two processes, a rule for the pass that has to wait, and it would not cover Core's move.
