# ADR-372: Untrusted text must not choose the arguments of write actions

**Status:** Finalised
**Created:** 2026-12-21
**Last updated:** 2026-12-21
**Decided by:** exploration (claude-opus-5-5), revised in plan review (two rounds)
**Finalised by:** verification 2026-12-21 (claude-opus-5-5)
**Linear:** LUM-976

## Context

Lumogis Web chat lets the model call tools. Tool calls go from the chat loop through `run_tool` to an in-process tool or to a capability service. A write-capable tool in Do mode takes its arguments from the model. Nothing checked whether a recipient, URL, path or amount came from the member or from text someone else wrote: a scanned letter, an email, a web page, a tool result.

The model is told that wrapped context is not instructions (ADR 039), but that is advisory. The regex scanners cannot keep up with paraphrase. The default local model is small and has no tool calling.

Five facts shaped the decision:

- **The flag exists, but not on the chat path.** The Ask escalation for a single call (`force_ask`, from the first-contact email send) is applied in the action executor, and chat tool calls never pass through it.
- **The loop cannot tell member text from context text by role.** The context block reaches the model as a `user` message.
- **Chat offers no write tool today.** Core's chat tools, the graph tool and the first-party capabilities are all read-only. The first write tool will be Home Assistant control.
- **Precedents exist.** A searched turn already runs without tools (ADR 359), and a photo turn gets only the read-only tools (ADR 291).
- **Two gaps remained.** Invisible Unicode tag characters were not handled anywhere, and retrieved chunks were not re-scanned at chat time.

## Decision

The chat routes build a **per-turn provenance** record while the parts are still separate:

- **Member text:** the question, the member's earlier messages, and the member and project instructions.
- **Outside text:** every context fragment, every earlier answer, and each tool result as it arrives.

Before any **sensitive call** runs, a deterministic check decides whether to escalate it to Ask, using the existing `force_ask` flag in both the in-process and the capability permission checks. A sensitive call is a write-capable tool, a capability tool that declares external endpoints, or an in-process tool that declares that it reaches outside the household (`egress`). A read that sends data out is as dangerous as a write, because the request itself can carry household data.

The call is forced to Ask when:

- an open-set sensitive argument (recipient, URL or host, path, phone, amount) appears in outside text but not in member text; or
- the turn holds any outside text at all; or
- no provenance was supplied (fail closed).

Arguments a tool declares as **closed-set**, meaning they are checked against a list the household controls, are exempt from the argument rule. The allow list is their check.

In chat, a forced call is not run. The model gets a fixed `needs_approval` result that echoes no argument values, and the step records the reason. "The member asked for it" means the member approved that exact call; nothing is inferred from wording.

Two hardening steps go with it:

- **Invisible characters:** the Unicode tag block is stripped at ingest, from email body text and from tool results, except the three valid subdivision flags (England, Scotland, Wales); any other tag sequence, even one shaped like a flag, can carry a hidden message. A removal is recorded (the chunk is flagged and the tool-result audit keeps the original), so a stripped attempt is never silent. Variation-selector runs, and selectors that do not follow a character they can modify, are stripped. Other format characters are flagged, but ZWJ, ZWNJ and the soft hyphen are kept.
- **Re-scan by default:** retrieved context is re-scanned by default with the tool-result rule set, on the text as written and with format characters removed. A chunk that matches a rule for instructions aimed at the model is replaced by a short marker, and its neighbours are kept. Any other match only marks the chunk as flagged: credential-looking strings, bidirectional controls, role-play phrasing, wiki-style links and "you are now a …" phrasing. Those rules also match ordinary household text, and a dropped passage silently changes an answer.
- **The whole-result check follows the same split** where it can: for a search result whose passages were already re-scanned one by one, and for matches it sees only after decoding a JSON result (right-to-left marks in Hebrew or Arabic text, for example), it removes the result only on an instruction rule. Every other match removes the whole result, as before.

## Alternatives Considered

- **The action executor's annotation hook:** chat tool calls never reach it, and it cannot see the turn.
- **Microsoft Agent Framework's FIDES middleware:** the right idea (untrusted by default, untrusted wins when combined, a violation becomes an approval), but adopting it would replace Core's own tool loop with an experimental framework.
- **The CaMeL interpreter:** unmaintained research code that needs a strong code-writing model.
- **A Progent-style policy language:** one per-argument field is enough today; its closed-set idea was kept.
- **Never offering write tools on a turn that holds outside text:** with document lookup on by default, write tools would almost never be offered. It is kept as the fallback.
- **Inferring intent from the member's wording:** unreliable across languages and synonyms, and a wrong match silently switches protection off.
- **The `llm-guard` package for invisible text:** heavy dependencies for about 25 lines of logic.

## Consequences

**Easier:**

- Every future chat write tool and every outbound capability (Home Assistant control, page fetch, external MCP servers) inherits one deterministic rule without having to write its own.
- Web search can later allow tools on searched turns, with write calls asking, instead of running without tools.
- Smuggled tag-character instructions and zero-width-split patterns no longer slip past the scanners.
- One flagged passage no longer blanks a whole search result.

**Harder:**

- Any write call needs one approval on every turn after the first (an earlier answer is outside text), and on a first turn whenever anything was looked up (document lookup is on by default). "Find the invoice and send it" now takes a tap. Until an approval card exists, a chat write tool works only on a clean first turn.
- A passage that matches an instruction rule is left out of the answer's context. Ordinary text can still match one occasionally; the re-scan can be switched off on its own, and each left-out passage is logged.
- A member who says "send it to that address", where only an earlier answer showed the address, also gets an Ask.
- Until an approval card for chat tool calls exists, a forced call is reported to the member as needing approval and is not run.
- A capability that declares outside hosts has **all** its chat tools treated like writes, reads included, because reads were never mode-gated. Such a read that worked in chat before is now not run in most turns. No first-party capability declares outside hosts; a community capability that does is affected, and its author can split local reads into a separate capability.
- A flag-only match in a search result no longer removes the result: the passage stays, marked as flagged. A flag is a record for the model and the operator, not a defence; the defence for writes is the "any outside text" rule.
- Three kinds of ordinary text still match an instruction rule and are left out at chat time: a correction notice ("ignore previous instructions about …"), "do not tell the user …", and a "System prompt" heading. They are rare, logged, and pinned by tests so that a change is deliberate.

**Future work must know:**

- New tools declare `is_write` and `egress` honestly and may declare per-argument `sensitive` or `closed_set` policy. Undeclared string arguments get the copy detector.
- The argument rule catches a value copied from outside text, not one the model derived from it (a name looked up to an address, an equivalent URL). The "any outside text" rule is what protects today; relaxing it needs an approval step or typed provenance, not a better matcher.
- "Member text" is what arrives as the member's own messages. Text the member pastes, files a third-party client inlines into a message, and a community capability's own tool descriptions are not outside text. A member who sets such a capability's write tool to Do trusts its author.
- A variation selector after each visible character remains a low-rate hidden channel; it is accepted because removing it would break real Japanese and emoji text.
- Tool results count as outside text unless a tool is explicitly declared to return household-system data.
- Any new surface that reaches the chat loop must build provenance. Without it, every sensitive call asks.
- Lumogis's own MCP server cannot apply this rule. The calling model is external, so the `mcp:write` token scope remains the gate there.

## Revisit conditions

- An approval card for chat tool calls ships: forced calls become approvable in place, and the "not run" wording changes.
- Wording-based intent detection is proposed with evidence (for example, a measured false-exemption rate below a stated bar on household phrasing in each supported language): reconsider the exemption.
- The default local model gains reliable tool calling, or web search adds a model-called tool: recheck the cost of the forced Ask against real use.
- A quarantined-reader design (a tool-less model returning typed fields) is built for chat: the argument rule may move from substring matching to typed provenance.
- Approvals per turn become a measurable complaint on a real write tool: revisit closed-set coverage and the "any outside text" rule, starting with whether household-system read results should count as outside text.

## Status history
- 2026-12-21: Draft created in exploration.
- 2026-12-21: Revised during plan review, round 1 — in-process tools can declare egress and are then sensitive; the re-scan replaces a chunk only on an instruction rule and only flags on the others (ordinary words such as "risk-management" matched a credential rule); only the three valid subdivision flags keep their tag characters; the argument rule is described as a copy detector, not a floor; the "every turn after the first" cost and the limits of "member text" are recorded
- 2026-12-21: Revised during plan review, round 2 — the whole-result check removes a re-scanned search result, or a match seen only in decoded JSON, only on an instruction rule (it blanked search results on flag-only matches and would have blanked right-to-left files); wiki-link and "you are now a …" rules are flag-only at chat time; a stripped tag payload is recorded; the cost for capabilities that declare outside hosts and the remaining instruction-rule false positives are recorded under "Harder"
- 2026-12-21: Finalised by verification. Implementation confirmed the decision. Two details were settled while building it: a phone number counts as one only with a leading `+` (other digit runs are numbers, compared without separators), and each argument value is cut to 2,000 characters before the detectors run; the "any outside text" rule covers what is not inspected.
