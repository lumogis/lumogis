// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/** LUM-1127: the hand-written types of the online preview must match what Core publishes. */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import { LEFT_OUT_REASONS, STAYS_HOME_REASONS } from "../../src/api/cleanedChat";

interface Prop {
  enum?: string[];
  anyOf?: Prop[];
}
const { schemas } = (
  JSON.parse(readFileSync(resolve(__dirname, "../../openapi.snapshot.json"), "utf8")) as {
    components: { schemas: Record<string, { properties: Record<string, Prop> }> };
  }
).components;
const fields = (name: string): string[] => Object.keys(schemas[name]!.properties).sort();

describe("cleaned question contract", () => {
  it("knows every reason Core can give", () => {
    const reason = schemas.CleanedQuestionResponse!.properties.reason!.anyOf!.find((x) => x.enum)!;
    expect([...STAYS_HOME_REASONS].sort()).toEqual([...reason.enum!].sort());
    expect([...LEFT_OUT_REASONS].sort()).toEqual([...schemas.CleanedLeftOut!.properties.reason!.enum!].sort());
  });

  it("names the fields Core sends and takes", () => {
    expect(fields("CleanedQuestionRequest")).toEqual(
      ["attachment_ids", "conversation_id", "history", "model", "question", "question_message_id", "temporary_chat_id"],
    );
    expect(fields("CleanedPreview")).toEqual(
      ["digest", "expires_in_s", "hidden_items", "id", "items", "model", "parts", "system", "text"],
    );
    expect(fields("CleanedPart")).toEqual(["id", "kind", "role", "source", "text"]);
    expect(fields("CleanedItem")).toEqual(["can_show", "label", "shown", "type", "unsure", "value"]);
    expect(fields("CleanedChange")).toEqual(["hide", "remove", "show"]);
    expect(fields("CleanedSend")).toEqual(["after_message_id", "digest", "user_message_id"]);
    expect(fields("CleanedSentResponse")).toEqual(["items", "model", "sent_at", "system", "text"]);
    expect(schemas.ModelsResponse!.properties.cleaned_models).toBeTruthy();
    expect(schemas.ChatRouteDTO!.properties.path!.enum).toEqual(["local", "cloud", "cleaned"]);
    expect(schemas.ChatRouteDTO!.properties.hidden_items).toBeTruthy();
    expect(schemas.MePrivacyModeResponse!.properties.health_online).toBeTruthy();
  });
});
