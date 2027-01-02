// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1048 (P4) — the Settings index row values, pure. A missing input means no value
// (the purpose line shows): never "undefined", never "Loading".

import { describe, expect, it } from "vitest";

import type { MeShellState } from "../../../src/api/meShell";
import type { ModelDescriptor } from "../../../src/api/models";
import { ADD_ROW_VALUE, rowValueFor } from "../../../src/features/settings/useSettingsRowValues";

function shell(over: Partial<MeShellState> = {}): MeShellState {
  return {
    email_connected: true, can_act: false, pending_approvals: 0, voice_available: false,
    online_ai_allowed: false, knowledge_graph_on: false, web_search_available: false, calendar_on: false, feeds_on: false, paperless_on: false,
    mailbox_count: 1, account_label: null, ...over,
  };
}
const llama = { id: "llama3.2", label: "Llama 3.2", is_local: true } as ModelDescriptor;
const gpt = { id: "gpt-4o", label: "GPT-4o", is_local: false } as ModelDescriptor;
const models = (default_model_id: string | null) => ({ models: [llama, gpt], default_model_id });

describe("rowValueFor", () => {
  it("AI models: the default's label and where it runs", () => {
    expect(rowValueFor("models", { shell: shell(), models: models("llama3.2") })).toBe("Llama 3.2 · at home only");
    expect(rowValueFor("models", { shell: shell({ online_ai_allowed: true }), models: models("llama3.2") })).toBe(
      "Llama 3.2 · at home",
    );
    for (const online of [true, false]) {
      expect(rowValueFor("models", { shell: shell({ online_ai_allowed: online }), models: models("gpt-4o") })).toBe(
        "GPT-4o · online",
      );
    }
    expect(rowValueFor("models", { shell: shell(), models: models(null) })).toBe("Not chosen yet");
    expect(rowValueFor("models", { shell: shell(), models: models("gone") })).toBe("Not chosen yet");
  });

  it("theme", () => {
    expect(rowValueFor("appearance", { theme: "system" })).toBe("System");
    expect(rowValueFor("appearance", { theme: "light" })).toBe("Light");
    expect(rowValueFor("appearance", { theme: "dark" })).toBe("Dark");
  });

  it("email: a count once set up; no value when the count is missing or 0; Add before", () => {
    expect(rowValueFor("email", { shell: shell({ mailbox_count: 1 }) })).toBe("1 mailbox");
    expect(rowValueFor("email", { shell: shell({ mailbox_count: 2 }) })).toBe("2 mailboxes");
    expect(rowValueFor("email", { shell: shell({ mailbox_count: 0 }) })).toBeUndefined();
    const old = shell();
    delete (old as Partial<MeShellState>).mailbox_count;
    expect(rowValueFor("email", { shell: old })).toBeUndefined();
    expect(rowValueFor("email", { shell: shell({ email_connected: false }), addRow: true })).toBe("Add");
  });

  it("any Add row is the literal Add", () => {
    expect(ADD_ROW_VALUE).toBe("Add");
    expect(rowValueFor("feeds", { shell: shell(), addRow: true })).toBe("Add");
  });

  it("connected services", () => {
    expect(rowValueFor("connections", { connections: 0 })).toBe("None yet · Add");
    expect(rowValueFor("connections", { connections: 1 })).toBe("1 connected");
    expect(rowValueFor("connections", { connections: 3 })).toBe("3 connected");
  });

  it("while inputs load every value is absent", () => {
    for (const slug of ["models", "appearance", "email", "connections", "profile"]) {
      expect(rowValueFor(slug, {})).toBeUndefined();
    }
  });
});
