// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { beforeEach, describe, expect, it, vi } from "vitest";

const { toast } = vi.hoisted(() => {
  const toast = Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn() });
  return { toast };
});
vi.mock("sonner", () => ({ toast }));

import { notifyDone, notifyError, notifyRemoved, notifySaved } from "../../src/copy/feedback";

describe("copy/feedback", () => {
  beforeEach(() => vi.clearAllMocks());
  it("words every success the same way, always through toast.success", () => {
    notifySaved();
    expect(toast.success).toHaveBeenLastCalledWith("Saved.");
    notifySaved("mail settings");
    expect(toast.success).toHaveBeenLastCalledWith("Mail settings saved.");
    notifyRemoved("rule");
    expect(toast.success).toHaveBeenLastCalledWith("Rule removed.");
    notifyDone("Key revoked.");
    expect(toast.success).toHaveBeenLastCalledWith("Key revoked.");
    expect(toast).not.toHaveBeenCalled();
  });
  it("notifyError shows the plain message in an error toast", () => {
    notifyError({ message: "Nope.", details: "raw", code: null, status: 500 });
    expect(toast.error).toHaveBeenCalledWith("Nope.");
  });
});
