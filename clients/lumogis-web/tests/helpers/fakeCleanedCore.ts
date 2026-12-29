// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * Test double for `/api/v1/chat/cleaned` (LUM-1127), on top of `FakeChatCore`. It hides the
 * values it is told about, takes the whole wanted state on a change, gives every text its own
 * digest and refuses a send with another one, like `services/cleaned_question.py`. What is
 * hidden and what stays home is decided and proven in Core; here a test says it.
 * `recorder` holds what the online model got.
 */
import type { CleanedAnswer, CleanedChoice, CleanedItem, CleanedLeftOut, CleanedPart } from "../../src/api/cleanedChat";
import { FakeChatCore, json } from "./fakeChatCore";

const BASE = "/api/v1/chat/cleaned";

interface Draft {
  body: Record<string, unknown>;
  question: string;
  choice: CleanedChoice;
}

export class FakeCleanedCore {
  /** Value → type; the label is `[TYPE_n]` in this order. */
  hidden: Array<[value: string, type: string]> = [["Mia Kohl", "PERSON"]];
  locked = new Set<string>();
  /** Other spellings Core treats as the same value ("500 kWh" for "500kWh"). */
  spellings: Record<string, string[]> = {};
  /** Words Core takes but leaves in the text. */
  stubborn = new Set<string>();
  /** Extracts and earlier turns that come with every question. */
  extra: CleanedPart[] = [];
  leftOut: CleanedLeftOut[] = [];
  reason: CleanedAnswer["reason"] = null;
  /** LUM-1211: the question is a command Core answers itself. */
  command = false;
  /** Answer the next request to this step with a refusal, once. */
  refuse: { step: "prepare" | "change" | "send"; status: number; error: string } | null = null;
  /** Holds the answer to `prepare` until it is resolved. */
  gate: Promise<void> | null = null;
  reply = "[PERSON_1] is home.";
  calls: Array<{ step: "prepare" | "change" | "cancel" | "send"; id?: string; body: Record<string, unknown> }> = [];
  recorder: string[] = [];
  drafts = new Map<string, Draft>();
  sent = new Map<string, Record<string, unknown>>();

  constructor(readonly chats: FakeChatCore) {}

  steps(): string[] {
    return this.calls.map((c) => c.step);
  }

  async handle(url: URL, init?: RequestInit): Promise<Response | undefined> {
    if (!url.pathname.startsWith(BASE)) return undefined;
    const body = typeof init?.body === "string" ? (JSON.parse(init.body) as Record<string, unknown>) : {};
    const [id, sub, message] = url.pathname.slice(BASE.length + 1).split("/");
    if (id === "sent") {
      const row = this.sent.get(message!);
      return row ? json(200, row) : json(404, { detail: { error: "message_not_found" } });
    }
    const step = !id ? "prepare" : sub === "send" ? "send" : init?.method === "DELETE" ? "cancel" : "change";
    this.calls.push({ step, id, body });
    if (this.refuse?.step === step) {
      const { status, error } = this.refuse;
      this.refuse = null;
      return json(status, { detail: { error } });
    }
    if (step === "prepare") {
      if (this.gate) await this.gate;
      if (this.command) return json(200, { state: "core_command", reason: null, left_out: [], preview: null });
      if (this.reason) return json(200, { state: "stays_home", reason: this.reason, left_out: this.leftOut, preview: null });
      const chat = this.chats.chats.get(String(body.conversation_id));
      const again = chat?.messages.find((m) => m.message_id === body.question_message_id);
      const draft = `d${this.calls.length}`;
      this.drafts.set(draft, {
        body,
        question: again?.content ?? String(body.question),
        choice: { show: [], hide: [], remove: [] },
      });
      return json(200, this.preview(draft));
    }
    const draft = this.drafts.get(id!);
    if (draft === undefined) return json(404, { detail: { error: "preview_not_found" } });
    if (step === "cancel") {
      this.drafts.delete(id!);
      return new Response(null, { status: 204 });
    }
    if (step === "change") {
      const words = (body.hide as string[]) ?? [];
      const all = [draft.question, ...this.extra.map((p) => p.text)].join("\n");
      if (words.some((w) => !all.includes(w))) return json(422, { detail: { error: "unknown_word" } });
      const before = draft.choice;
      draft.choice = body as unknown as CleanedChoice;
      const answer = this.preview(id!);
      // As Core's last look: a word of several pieces must not stand there with other signs either.
      const pieces = (t: string): string => ` ${t.toLowerCase().split(/[^\p{L}\p{N}]+/u).filter(Boolean).join(" ")} `;
      const left = pieces(answer.preview!.text.replace(/\[[A-Z_]+_\d+\]/g, " | "));
      if (words.some((w) => !this.stubborn.has(w) && pieces(w).trim().includes(" ") && left.includes(pieces(w)))) {
        draft.choice = before;
        return json(200, { state: "stays_home", reason: "check_failed", left_out: this.leftOut, preview: null });
      }
      return json(200, answer);
    }
    return this.send(id!, draft, body, init);
  }

  private items(draft: Draft): CleanedItem[] {
    const of = (value: string, type: string, n: number): CleanedItem => {
      const label = `[${type === "CHOSEN" ? "HIDDEN" : type}_${n}]`;
      return { label, value, type, unsure: false, can_show: !this.locked.has(value), shown: draft.choice.show.includes(label) };
    };
    return [
      ...this.hidden.map(([v, t], i) => of(v, t, 1 + this.hidden.slice(0, i).filter(([, x]) => x === t).length)),
      ...draft.choice.hide.map((v, i) => of(v, "CHOSEN", i + 1)),
    ];
  }

  preview(id: string): CleanedAnswer {
    const draft = this.drafts.get(id)!;
    const items = this.items(draft);
    const clean = (t: string): string =>
      items
        .filter((i) => !i.shown && !(i.type === "CHOSEN" && this.stubborn.has(i.value)))
        .reduce((s, i) => [i.value, ...(this.spellings[i.value] ?? [])].reduce((u, v) => u.replaceAll(v, i.label), s), t);
    const question: CleanedPart = { id: "question", kind: "question", role: "user", source: null, text: draft.question };
    const parts = [...this.extra, question]
      .filter((p) => !draft.choice.remove.includes(p.id))
      .map((p) => ({ ...p, text: clean(p.text) }));
    const text = parts.length === 1 ? parts[0]!.text : parts.map((p) => `${p.kind}:\n${p.text}`).join("\n\n");
    // As in Core: the items of the parts that are in, not of those left out.
    const kept = [...this.extra, question].filter((p) => !draft.choice.remove.includes(p.id));
    const inKept = (i: CleanedItem): boolean =>
      [i.value, ...(this.spellings[i.value] ?? [])].some((v) => kept.some((p) => p.text.includes(v)));
    const present = items.filter((i) => (i.shown ? inKept(i) : text.includes(i.label)));
    let hash = 0;
    for (const c of text) hash = (hash * 31 + c.codePointAt(0)!) >>> 0;
    return {
      state: "ready",
      reason: null,
      left_out: this.leftOut,
      preview: {
        id,
        model: draft.body.model === "auto" ? "claude" : String(draft.body.model),
        digest: hash.toString(16).padStart(64, "0"),
        system: "Answer one question.",
        text,
        hidden_items: present.filter((i) => !i.shown).length,
        expires_in_s: 1800,
        parts,
        items: present,
      },
    };
  }

  private async send(id: string, draft: Draft, body: Record<string, unknown>, init?: RequestInit): Promise<Response> {
    const { preview } = this.preview(id);
    if (body.digest !== preview!.digest) return json(409, { detail: { error: "cleaned_text_changed" } });
    this.recorder.push(preview!.text);
    const back = preview!.items.reduce((s, i) => s.replaceAll(i.label, i.value), this.reply);
    const before = this.chats.answer;
    this.chats.answer = {
      chunks: [back],
      model: preview!.model,
      route: {
        path: "cleaned",
        auto: false,
        model: preview!.model,
        reasons: ["approved_cleaned"],
        kept_local_sent: false,
        hidden_items: preview!.hidden_items,
      },
    };
    const conversation = draft.body.conversation_id as string | undefined;
    const model = this.chats.chats.get(String(conversation))?.model ?? "auto";
    const res = await this.chats.handle(new URL("http://x/api/v1/chat/completions"), {
      ...init,
      body: JSON.stringify({
        model,
        messages: [{ role: "user", content: draft.question }],
        ...(conversation ? { conversation_id: conversation, ...body } : {}),
        replaces_message_id: draft.body.question_message_id,
        attachment_ids: draft.body.attachment_ids,
      }),
    });
    this.chats.answer = before;
    this.chats.chatBodies.pop(); // that was this double talking to itself
    if (res!.ok) {
      this.drafts.delete(id);
      const answer = this.chats.chats.get(String(conversation))?.messages.at(-1)?.message_id;
      if (answer) {
        this.sent.set(answer, {
          model: preview!.model,
          sent_at: "2026-12-23T10:00:00Z",
          system: preview!.system,
          text: preview!.text,
          items: preview!.items.filter((i) => !i.shown).map(({ label, value, type }) => ({ label, value, type })),
        });
      }
    }
    return res!;
  }
}
