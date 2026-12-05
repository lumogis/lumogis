// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1016 — describeError: one plain sentence, never server text.
import { describe, expect, it } from "vitest";

import { ApiError } from "../../src/api/client";
import { humaniseChatError } from "../../src/features/chat/chatErrors";
import { formatCaptureErrorMessage } from "../../src/api/captures";
import { formatWebPushUserMessage } from "../../src/api/webPush";
import {
  NETWORK_ERROR_COPY,
  SHARED_CODES,
  STATUS_COPY,
  describeError,
  errorCodeOf,
  statusSentence,
} from "../../src/copy/errors";

describe("errorCodeOf", () => {
  it("reads ApiError.code", () => {
    expect(errorCodeOf(new ApiError(503, '{"detail":{"code":"stt_disabled"}}', "stt_disabled"))).toBe("stt_disabled");
  });
  it("reads {error} and {detail:{error}} bodies", () => {
    expect(errorCodeOf(new ApiError(409, '{"error":"integrity_check_running"}'))).toBe("integrity_check_running");
    expect(errorCodeOf(new ApiError(409, '{"detail":{"error":"already_reversed"}}'))).toBe("already_reversed");
    expect(errorCodeOf(new ApiError(409, '{"detail":{"code":"x_y"}}'))).toBe("x_y");
  });
  it("reads a bare literal, but not a sentence or malformed JSON", () => {
    expect(errorCodeOf(new ApiError(409, "busy"))).toBe("busy");
    expect(errorCodeOf(new ApiError(403, "Origin mismatch: x"))).toBeNull();
    expect(errorCodeOf(new ApiError(500, "{"))).toBeNull();
    expect(errorCodeOf("busy")).toBeNull();
  });
});

describe("describeError", () => {
  it("codes win over status", () => {
    expect(describeError(new ApiError(409, "busy"), { codes: { busy: "X." } }).message).toBe("X.");
  });
  it("uses the shared busy copy without a page map", () => {
    expect(describeError(new ApiError(409, "busy")).message).toBe(SHARED_CODES.busy);
  });
  it.each([
    [0, STATUS_COPY.network],
    [400, STATUS_COPY[400]],
    [422, STATUS_COPY[422]],
    [401, STATUS_COPY[401]],
    [403, STATUS_COPY[403]],
    [404, STATUS_COPY[404]],
    [408, STATUS_COPY[408]],
    [504, STATUS_COPY[504]],
    [409, STATUS_COPY[409]],
    [413, STATUS_COPY[413]],
    [429, STATUS_COPY[429]],
    [503, STATUS_COPY[503]],
    [500, STATUS_COPY.server],
    [599, STATUS_COPY.server],
    [418, STATUS_COPY.other],
  ])("status %i gives the table sentence", (status, sentence) => {
    expect(describeError(new ApiError(status, "x")).message).toBe(sentence);
  });
  it("a fetch TypeError is a network failure", () => {
    const d = describeError(new TypeError("Failed to fetch"));
    expect(d.message).toBe(NETWORK_ERROR_COPY);
    expect(d.status).toBe(0);
  });
  it("a network failure with an action names Lumogis once", () => {
    const m = describeError(new TypeError("Failed to fetch"), { action: "get an answer" }).message;
    expect(m).toBe("Lumogis couldn't get an answer. Check your connection and try again.");
    expect(m.match(/Lumogis/g)).toHaveLength(1);
  });
  it("action prefixes only status-class copy", () => {
    expect(describeError(new ApiError(403, "x"), { action: "save the mailbox" }).message).toBe(
      "Lumogis couldn't save the mailbox. You don't have permission to do that.",
    );
    expect(describeError(new ApiError(409, "busy"), { action: "save", codes: { busy: "Hold on." } }).message).toBe(
      "Hold on.",
    );
  });
  it("a page's statuses entry overrides the table for that status only, without the prefix", () => {
    const opts = { action: "save the mailbox", statuses: { 409: "Someone else is editing." } };
    expect(describeError(new ApiError(409, "x"), opts).message).toBe("Someone else is editing.");
    expect(describeError(new ApiError(403, "x"), opts).message).toBe(
      "Lumogis couldn't save the mailbox. You don't have permission to do that.",
    );
  });

  const known = new Set<string>([...Object.values(STATUS_COPY), ...Object.values(SHARED_CODES)]);
  const raw = [
    "origin mismatch",
    '[{"loc":["body","port"],"msg":"value is not a valid integer","type":"type_error.integer"}]',
    '{"detail":{"message":"Couldn\'t fully unshare"}}',
    "<html><body>502 Bad Gateway</body></html>",
    "ollama: connection refused",
    'column "owner_id" violates not-null constraint',
    "Traceback (most recent call last): …",
    "http://10.0.0.5:11434/api/pull failed",
  ];
  it("never returns server text without trustServerMessage", () => {
    for (const detail of raw) {
      for (const status of [400, 403, 404, 409, 500, 502, 503]) {
        const m = describeError(new ApiError(status, detail), { action: "save it" }).message;
        const bare = m.replace("Lumogis couldn't save it. ", "");
        expect(known.has(bare)).toBe(true);
        expect(m).not.toContain(detail);
      }
    }
  });
  it("trustServerMessage uses detail.message, then message, and falls through otherwise", () => {
    const gov = new ApiError(409, '{"detail":{"message":"Couldn\'t fully unshare"}}');
    expect(describeError(gov, { trustServerMessage: true }).message).toBe("Couldn't fully unshare");
    expect(describeError(new ApiError(409, '{"message":"Top level."}'), { trustServerMessage: true }).message).toBe(
      "Top level.",
    );
    expect(describeError(new ApiError(409, '{"detail":{"message":""}}'), { trustServerMessage: true }).message).toBe(
      STATUS_COPY[409],
    );
    expect(describeError(new ApiError(409, '{"detail":{"message":4}}'), { trustServerMessage: true }).message).toBe(
      STATUS_COPY[409],
    );
    expect(describeError(gov).message).toBe(STATUS_COPY[409]);
  });
  it("details carry the status, code and pretty-printed raw detail", () => {
    const d = describeError(new ApiError(503, '{"detail":{"code":"stt_disabled"}}', "stt_disabled"));
    expect(d.details).toContain("HTTP 503");
    expect(d.details).toContain("code: stt_disabled");
    expect(d.details).toContain('"detail": {');
  });
  it("cuts details to 2000 characters including the marker", () => {
    const long = JSON.stringify({ blob: "x".repeat(3000) });
    const d = describeError(new ApiError(500, long));
    expect(d.details?.length).toBe(2000);
    expect(d.details?.endsWith("…")).toBe(true);
    const short = describeError(new ApiError(500, "y".repeat(1500)));
    expect(short.details?.endsWith("y")).toBe(true);
  });
  it("a plain Error gives the generic sentence and name: message details", () => {
    const d = describeError(new Error("boom"));
    expect(d.message).toBe(STATUS_COPY.other);
    expect(d.details).toBe("Error: boom");
    expect(d.status).toBeNull();
  });
  it("a thrown string has no details", () => {
    const d = describeError("nope");
    expect(d.details).toBeNull();
    expect(d.message).toBe(STATUS_COPY.other);
  });
  it("never throws", () => {
    const bad = new Error("x");
    Object.defineProperty(bad, "message", {
      get() {
        throw new Error("getter");
      },
    });
    expect(describeError(bad).message).toBe(STATUS_COPY.other);
    expect(() => describeError(new ApiError(500, "z".repeat(1_000_000)))).not.toThrow();
  });
});

describe("one 401 sentence", () => {
  it("is shared by the feature mappers", () => {
    const s = statusSentence(401);
    expect(s).toBe(STATUS_COPY[401]);
    expect(humaniseChatError(401, "x")).toBe(s);
    expect(formatCaptureErrorMessage(401, "x")).toBe(s);
    expect(formatWebPushUserMessage(401, "x")).toBe(s);
  });
});
