// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { useConfirm, type ConfirmOptions } from "../../../src/components/page/ConfirmDialog";

const OPTS: ConfirmOptions = {
  title: "Delete this chat?",
  description: "It is deleted for good.",
  confirmLabel: "Delete chat",
};

let ask: (o?: ConfirmOptions) => Promise<boolean>;
function Harness({ showDialog = true }: { showDialog?: boolean }): JSX.Element {
  const { confirm, dialog } = useConfirm();
  ask = (o = OPTS) => confirm(o);
  return <div>{showDialog ? dialog : null}</div>;
}

afterEach(() => vi.restoreAllMocks());

describe("useConfirm", () => {
  it("opens an alertdialog with the title, description and labels; Cancel has focus", async () => {
    render(<Harness />);
    let p!: Promise<boolean>;
    act(() => {
      p = ask();
    });
    const dlg = await screen.findByRole("alertdialog");
    expect(dlg).toHaveTextContent("Delete this chat?");
    expect(dlg).toHaveTextContent("It is deleted for good.");
    expect(screen.getByRole("button", { name: "Delete chat" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus());
    await userEvent.setup().click(screen.getByRole("button", { name: "Cancel" }));
    await expect(p).resolves.toBe(false);
  });

  it("the confirm label resolves true", async () => {
    render(<Harness />);
    let p!: Promise<boolean>;
    act(() => {
      p = ask();
    });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Delete chat" }));
    await expect(p).resolves.toBe(true);
  });

  it("Escape resolves false", async () => {
    render(<Harness />);
    let p!: Promise<boolean>;
    act(() => {
      p = ask();
    });
    await screen.findByRole("alertdialog");
    await userEvent.setup().keyboard("{Escape}");
    await expect(p).resolves.toBe(false);
  });

  it("a second confirm while one is open resolves the first false", async () => {
    render(<Harness />);
    let first!: Promise<boolean>;
    let second!: Promise<boolean>;
    act(() => {
      first = ask();
    });
    await screen.findByRole("alertdialog");
    act(() => {
      second = ask({ ...OPTS, title: "Again?" });
    });
    await expect(first).resolves.toBe(false);
    expect(await screen.findByText("Again?")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Delete chat" }));
    await expect(second).resolves.toBe(true);
  });

  it("unmounting while open resolves false", async () => {
    const { unmount } = render(<Harness />);
    let p!: Promise<boolean>;
    act(() => {
      p = ask();
    });
    await screen.findByRole("alertdialog");
    unmount();
    await expect(p).resolves.toBe(false);
  });

  it("without {dialog} rendered it resolves false at once and names the cause", async () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => undefined);
    render(<Harness showDialog={false} />);
    await expect(ask()).resolves.toBe(false);
    expect(err).toHaveBeenCalledWith(expect.stringContaining("{dialog}"));
  });

  it("a double click on the confirm button resolves once", async () => {
    render(<Harness />);
    const onSettled = vi.fn();
    act(() => {
      void ask().then(onSettled);
    });
    const btn = await screen.findByRole("button", { name: "Delete chat" });
    await userEvent.setup().dblClick(btn);
    await waitFor(() => expect(onSettled).toHaveBeenCalledTimes(1));
    expect(onSettled).toHaveBeenCalledWith(true);
  });

  it("keeps the same confirm function across renders", () => {
    const seen: unknown[] = [];
    function C(): JSX.Element {
      const { confirm, dialog } = useConfirm();
      seen.push(confirm);
      return dialog;
    }
    const { rerender } = render(<C />);
    rerender(<C />);
    expect(seen[0]).toBe(seen[1]);
  });
});
