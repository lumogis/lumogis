// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/**
 * A tapped notification lands on its own address, in an open window or a new one.
 */
import {describe, expect, it, vi} from "vitest";

import {openInWindow} from "../../src/pwa/swOpen";

const ORIGIN = "https://lumogis.home";
const URL_ = `${ORIGIN}/approvals`;

function windowAt(url = `${ORIGIN}/chat`) {
  return {
    url,
    focus: vi.fn(async () => undefined as unknown),
    navigate: vi.fn(async (_to: string) => undefined as unknown),
  };
}

function opener() {
  return vi.fn(async (_url: string) => undefined as unknown);
}

describe("openInWindow", () => {
  it("navigates and focuses the open window", async () => {
    const client = windowAt();
    const open = opener();
    await openInWindow([client], open, ORIGIN, URL_);
    expect(client.navigate).toHaveBeenCalledWith(URL_);
    expect(client.focus).toHaveBeenCalled();
    // The order that works on an iPhone.
    expect(client.focus.mock.invocationCallOrder[0]!).toBeLessThan(client.navigate.mock.invocationCallOrder[0]!);
    expect(open).not.toHaveBeenCalled();
  });

  it("opens a new window when navigate rejects", async () => {
    const client = windowAt();
    client.navigate.mockRejectedValue(new TypeError("not controlled"));
    const open = opener();
    await openInWindow([client], open, ORIGIN, URL_);
    expect(open).toHaveBeenCalledTimes(1);
    expect(open).toHaveBeenCalledWith(URL_);
  });

  it("opens a new window when the window has no navigate", async () => {
    const {url, focus} = windowAt();
    const open = opener();
    await openInWindow([{url, focus}], open, ORIGIN, URL_);
    expect(open).toHaveBeenCalledWith(URL_);
  });

  it("opens nothing more when focus rejects but navigate works", async () => {
    const client = windowAt();
    client.focus.mockRejectedValue(new TypeError("no focus"));
    const open = opener();
    await openInWindow([client], open, ORIGIN, URL_);
    expect(client.navigate).toHaveBeenCalledWith(URL_);
    expect(open).not.toHaveBeenCalled();
  });

  it("skips windows of another origin", async () => {
    const other = windowAt("https://other.test/");
    const open = opener();
    await openInWindow([other], open, ORIGIN, URL_);
    expect(other.navigate).not.toHaveBeenCalled();
    expect(other.focus).not.toHaveBeenCalled();
    expect(open).toHaveBeenCalledWith(URL_);
  });

  it("tries the second window after the first failed", async () => {
    const first = windowAt();
    first.navigate.mockRejectedValue(new TypeError("starting"));
    const second = windowAt();
    const third = windowAt();
    const open = opener();
    await openInWindow([first, second, third], open, ORIGIN, URL_);
    expect(second.navigate).toHaveBeenCalledWith(URL_);
    expect(third.navigate).not.toHaveBeenCalled();
    expect(open).not.toHaveBeenCalled();
  });

  it("opens a new window when there is none", async () => {
    const open = opener();
    await openInWindow([], open, ORIGIN, URL_);
    expect(open).toHaveBeenCalledWith(URL_);
  });
});
