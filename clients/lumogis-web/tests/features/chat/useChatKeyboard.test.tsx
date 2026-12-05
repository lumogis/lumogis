// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { fireEvent, render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useChatKeyboard } from "../../../src/features/chat/useChatKeyboard";

function Harness(props: { streaming: boolean; onStop: () => void; onNewChat: () => void }) {
  useChatKeyboard(props);
  return <textarea aria-label="composer" />;
}

describe("useChatKeyboard", () => {
  it("Esc stops only while streaming", () => {
    const onStop = vi.fn();
    const { rerender } = render(<Harness streaming={false} onStop={onStop} onNewChat={vi.fn()} />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onStop).not.toHaveBeenCalled();
    rerender(<Harness streaming onStop={onStop} onNewChat={vi.fn()} />);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("Esc does nothing when the event was already handled", () => {
    const onStop = vi.fn();
    const { getByLabelText } = render(<Harness streaming onStop={onStop} onNewChat={vi.fn()} />);
    const el = getByLabelText("composer");
    el.addEventListener("keydown", (e) => e.preventDefault());
    fireEvent.keyDown(el, { key: "Escape" });
    expect(onStop).not.toHaveBeenCalled();
  });

  it("Esc does nothing with focus in a dialog or an edit box", () => {
    const onStop = vi.fn();
    render(
      <>
        <Harness streaming onStop={onStop} onNewChat={vi.fn()} />
        <div role="dialog">
          <button>in dialog</button>
        </div>
        <div data-slot="edit-question">
          <textarea aria-label="edit" />
        </div>
      </>,
    );
    const inDialog = document.querySelector<HTMLElement>('[role="dialog"] button')!;
    inDialog.focus();
    fireEvent.keyDown(inDialog, { key: "Escape" });
    document.querySelector<HTMLElement>('[data-slot="edit-question"] textarea')!.focus();
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    expect(onStop).not.toHaveBeenCalled();
  });

  it("Esc does nothing while a Base UI popup is open", () => {
    const onStop = vi.fn();
    render(
      <>
        <Harness streaming onStop={onStop} onNewChat={vi.fn()} />
        <div role="menu" data-open />
      </>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onStop).not.toHaveBeenCalled();
  });

  it("a closed popup does not block Esc", () => {
    const onStop = vi.fn();
    render(
      <>
        <Harness streaming onStop={onStop} onNewChat={vi.fn()} />
        <div role="listbox" data-closed />
      </>,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it("Ctrl+Shift+O and Cmd+Shift+O start a new chat with preventDefault, even from the composer", () => {
    const onNewChat = vi.fn();
    const { getByLabelText } = render(<Harness streaming={false} onStop={vi.fn()} onNewChat={onNewChat} />);
    const el = getByLabelText("composer");
    el.focus();
    const ctrl = new KeyboardEvent("keydown", { key: "O", ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true });
    el.dispatchEvent(ctrl);
    expect(ctrl.defaultPrevented).toBe(true);
    const meta = new KeyboardEvent("keydown", { key: "o", metaKey: true, shiftKey: true, bubbles: true, cancelable: true });
    el.dispatchEvent(meta);
    expect(meta.defaultPrevented).toBe(true);
    expect(onNewChat).toHaveBeenCalledTimes(2);
  });

  it("plain O and Ctrl+O do not start a new chat; the listener is removed on unmount", () => {
    const onNewChat = vi.fn();
    const { unmount } = render(<Harness streaming={false} onStop={vi.fn()} onNewChat={onNewChat} />);
    fireEvent.keyDown(document, { key: "o" });
    fireEvent.keyDown(document, { key: "o", ctrlKey: true });
    expect(onNewChat).not.toHaveBeenCalled();
    unmount();
    fireEvent.keyDown(document, { key: "o", ctrlKey: true, shiftKey: true });
    expect(onNewChat).not.toHaveBeenCalled();
  });
});
