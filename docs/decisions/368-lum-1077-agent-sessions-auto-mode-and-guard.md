# ADR-368: Agent sessions run in auto mode without held calls, guarded by a hook

**Status:** Finalised
**Created:** 2026-12-09
**Last updated:** 2026-12-21
**Decided by:** exploration (claude-opus-5-5), on the maintainer's answers of 2026-12-09
**Finalised by:** verification 2026-12-21 (claude-opus-5-5)
**Linear:** LUM-1077 (guard built in LUM-1078)

## Context

The conductor session (ADR-367) starts worker sessions on the development VM's Remote Control bridge. In the first full run, workers and the conductor stopped for approval on session tools: start a session, send a message to another session, archive a session, schedule a message, and set a title. A worker blocked this way stays in "requires action" and leaves a stale record. The cloud session service holds these calls after Claude Code's own permission check has passed, and no local allow rule or permission mode can approve them. Workers' local tool calls (shell, edits, commits) caused no prompts in auto mode. The hard limits for agent sessions are: no push or merge, no pipelines, and no issue tracker changes. Until now they rested on prompt text and the auto-mode classifier.

## Decision

Agent sessions keep the auto permission mode. Routine traffic avoids the calls the session service holds:

- Workers are background subagents of the conductor, which need no session calls. A worker session of its own starts only when the maintainer asks for one, and reports to the conductor through local cross-session messaging.
- The conductor waits on its own event feed instead of scheduled messages.
- Titles are optional, and archives are batched at the end of a ticket, with the number of cards announced first.

A deterministic `PreToolUse` guard hook enforces the hard limits for sessions registered as agent roles, and leaves the maintainer's own sessions alone. A per-worktree git setting that disables pushing backs it up.

## Alternatives Considered

- **Allow rules for the session tools:** rejected. The hold happens on the server after the local check, so the rules change nothing.
- **`dontAsk` mode:** rejected. Held calls fail silently, and every tool needs a static allowlist.
- **`bypassPermissions` mode:** rejected. It drops the classifier for agents that run commands, holds inbound cross-session messages, and still needs approval cards.
- **Worker sessions as the default:** dropped. Each one costs an approval card to start and another to archive. Background subagents need none, though they have no session of their own in the app and cannot see their own context size.
- **Headless `claude -p` workers started by the conductor:** rejected at the time, because the conductor did not start pipelines. ADR-361 later let the conductor start approved tickets on the existing pipeline, which runs its own step sessions.

## Consequences

- **Easier:** a run proceeds without taps. Workers end cleanly instead of waiting on a send card, and the limits hold in every mode.
- **Harder:** worker results travel inside the conductor's session, not as messages visible in the app, so the conductor's chat lines must carry them. Each new agent-side tool or command family must be checked against the guard's rules.
- **Future work must know:**
  - Project `.claude/settings.json` does not load in bridge worktrees, so harness settings for bridge sessions belong in user settings or in a `--settings` file on the remote-control service. The guard is registered in user settings for that reason.
  - A `--settings` file turns off the auto-compact default.

## Implementation notes (verification, 2026-12-21)

The implementation matches the decision, with one change: the draft kept a worker session (one approval card) for every worker. The 2026-12-09 fix-up before the trial made background subagents the default, because the maintainer wanted no cards on routine work. ADR-361 then took pipeline steps away from conductor workers altogether.

The guard hook is registered in user settings for every tool. For a registered agent session, it refuses pushes, merges, pipeline starts, issue tracker writes and changes to the guard itself. It sets the per-worktree push setting on the agent's linked worktree. If the guard itself fails, it lets the call through and logs one line, so a bug cannot lock every session. ADR-361 added the approval rules and the pipeline step role. The guard is a tripwire for drift and prompt injection, not a wall against a hostile process running as the same user. The real limits stay with the push setting, where the tracker key lives, and branch protection on the remote.

Live evidence: in the one-day trial (2026-12-11), the conductor registered with the guard and its worktree showed pushing disabled. A chain of four background subagent workers ran one ticket from plan to verification. In the ADR-361 live check, the guard refused an approval command from a real pipeline step session.

## Revisit conditions

- The session service offers a durable pre-approval for session tools, per session or per tool (for example an "allow for this session" that can be passed on to child sessions): revisit cloud messaging between sessions.
- Local messaging between bridge sessions is held, blocked by the classifier or removed: worker sessions fall back to accepting send cards.
- Claude Code starts loading project settings from a parent directory in worktrees: move the guard to the project settings.
- Agent work moves off the bridge to cloud sessions: local messaging and the local guard no longer apply.

## Status history

- 2026-12-09: Draft created in exploration.
- 2026-12-09: Revised in implementation: background subagents are the default workers, and worker sessions start only on request.
- 2026-12-21: Finalised by verification. Implementation confirmed the decision with the worker change above, and the live evidence is recorded under Implementation notes.
