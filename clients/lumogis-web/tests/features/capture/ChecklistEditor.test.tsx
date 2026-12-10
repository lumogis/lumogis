// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// The checklist body of the editor (LUM-977 step 3).

import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { ChecklistEditor } from "../../../src/features/capture/ChecklistEditor";
import { MAX_CAPTURE_TEXT } from "../../../src/features/capture/sharePrefill";

const inputs = (): HTMLInputElement[] => screen.queryAllByRole("textbox", { name: "List item" }) as HTMLInputElement[];
const values = (): string[] => inputs().map((i) => i.value);
const paste = (el: Element, text: string): void => {
  fireEvent.paste(el, { clipboardData: { getData: () => text } });
};

function mount(text: string, extra: { disabled?: boolean; readOnly?: boolean } = {}) {
  const sent: string[] = [];
  render(<ChecklistEditor text={text} onChange={(t) => sent.push(t)} {...extra} />);
  return { sent, last: () => sent.at(-1) };
}

describe("ChecklistEditor", () => {
  it("W7 shows open items, folds ticked ones, and sends nothing on open", async () => {
    const user = userEvent.setup();
    const m = mount("- [ ] milk\n- [x] eggs\n- [x] bread");
    expect(values()).toEqual(["milk"]);
    const fold = screen.getByRole("button", { name: /2 ticked items/ });
    expect(fold).toHaveAttribute("aria-expanded", "false");
    await user.click(fold);
    expect(values()).toEqual(["milk", "eggs", "bread"]);
    expect(m.sent).toEqual([]);
  });

  it("W8 a tick changes only that line and moves the item to the ticked group; untick puts it back", async () => {
    const user = userEvent.setup();
    // Spacing the editor itself would not write stays as it is: a tick is not an edit.
    const m = mount("- [ ] milk\n\n- [ ] eggs \n- [ ] bread");
    await user.click(screen.getByRole("checkbox", { name: "Tick eggs" }));
    expect(m.last()).toBe("- [ ] milk\n\n- [x] eggs \n- [ ] bread");
    expect(values()).toEqual(["milk", "bread"]);
    await user.click(screen.getByRole("button", { name: /1 ticked item/ }));
    await user.click(screen.getByRole("checkbox", { name: "Untick eggs" }));
    expect(m.last()).toBe("- [ ] milk\n\n- [ ] eggs \n- [ ] bread");
    expect(values()).toEqual(["milk", "eggs", "bread"]);
  });

  it("W9 Enter splits at the caret and focuses the new item", async () => {
    const user = userEvent.setup();
    const m = mount("- [ ] oatmilk");
    await user.type(inputs()[0]!, "{Enter}", { initialSelectionStart: 3, initialSelectionEnd: 3 });
    expect(values()).toEqual(["oat", "milk"]);
    expect(inputs()[1]).toHaveFocus();
    expect(inputs()[1]!.selectionStart).toBe(0);
    expect(m.last()).toBe("- [ ] oat\n- [ ] milk");
  });

  it("W9 Enter on an empty last item does nothing; Backspace on it removes it and goes up", async () => {
    const user = userEvent.setup();
    const m = mount("- [ ] milk");
    await user.type(inputs()[0]!, "{Enter}");
    await user.keyboard("{Enter}{Enter}");
    expect(values()).toEqual(["milk", ""]);
    await user.keyboard("{Backspace}");
    expect(values()).toEqual(["milk"]);
    expect(inputs()[0]).toHaveFocus();
    expect(inputs()[0]!.selectionStart).toBe(4);
    expect(m.sent).toEqual([]); // the empty item never reached the text
  });

  it("W9 Enter while an input method is composing does nothing", () => {
    mount("- [ ] milk");
    fireEvent.keyDown(inputs()[0]!, { key: "Enter", isComposing: true });
    fireEvent.keyDown(inputs()[0]!, { key: "Enter", keyCode: 229 });
    expect(values()).toEqual(["milk"]);
  });

  it("W10 pasting several lines adds one item per line", () => {
    const m = mount("- [ ] ");
    paste(inputs()[0]!, "milk\r\n\neggs\nbread");
    expect(values()).toEqual(["milk", "eggs", "bread"]);
    expect(m.last()).toBe("- [ ] milk\n- [ ] eggs\n- [ ] bread");
  });

  it("a line separator in a paste splits items instead of breaking the list", () => {
    const m = mount("- [ ] ");
    paste(inputs()[0]!, "milk\u2028eggs\rbread");
    expect(m.last()).toBe("- [ ] milk\n- [ ] eggs\n- [ ] bread");
  });

  it("W11 read-only: boxes are disabled, inputs read-only, nothing can be added", () => {
    mount("- [ ] milk", { readOnly: true });
    expect(screen.getByRole("checkbox", { name: "Tick milk" })).toHaveAttribute("aria-disabled", "true");
    expect(inputs()[0]).toHaveAttribute("readonly");
    expect(screen.queryByRole("button", { name: "Add item" })).toBeNull();
  });

  it("W11b a paste past the limit is cut at it, and typing at the limit adds nothing", async () => {
    const user = userEvent.setup();
    const m = mount("- [ ] ");
    paste(inputs()[0]!, "a".repeat(MAX_CAPTURE_TEXT + 50));
    expect(m.last()).toHaveLength(MAX_CAPTURE_TEXT);
    const before = m.sent.length;
    await user.type(inputs()[0]!, "b");
    expect(m.sent).toHaveLength(before);
    expect(inputs()[0]!.value).toHaveLength(MAX_CAPTURE_TEXT - 6);
    // A split in the middle would add a line and its mark: refused too.
    await user.type(inputs()[0]!, "{Enter}", { initialSelectionStart: 5, initialSelectionEnd: 5 });
    expect(inputs()).toHaveLength(1);
    expect(m.sent).toHaveLength(before);
  });
});
