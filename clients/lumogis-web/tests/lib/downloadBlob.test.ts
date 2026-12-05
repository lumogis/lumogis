// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { afterEach, describe, expect, it, vi } from "vitest";

import { downloadBlob } from "../../src/lib/downloadBlob";

describe("downloadBlob", () => {
  afterEach(() => vi.restoreAllMocks());

  it("creates an object URL, clicks an anchor with the file name, and revokes the URL", () => {
    const create = vi.fn(() => "blob:test-1");
    const revoke = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: create, revokeObjectURL: revoke }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
    downloadBlob(new Blob(["hi"]), "chat.md");
    expect(create).toHaveBeenCalledTimes(1);
    expect(click).toHaveBeenCalledTimes(1);
    const anchor = click.mock.contexts[0] as HTMLAnchorElement;
    expect(anchor.download).toBe("chat.md");
    expect(anchor.href).toBe("blob:test-1");
    expect(revoke).toHaveBeenCalledWith("blob:test-1");
  });

  it("revokes the URL even when the click throws", () => {
    const revoke = vi.fn();
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: revoke }));
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => downloadBlob(new Blob(["x"]), "a.txt")).toThrow("blocked");
    expect(revoke).toHaveBeenCalledWith("blob:x");
  });
});
