// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// ChatComposer (LUM-1015): the textarea stays typeable while an answer streams;
// Enter and Send do not send until it ends.

import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { installMockMediaRecorder } from "../helpers/mockMediaRecorder";

import { ChatComposer, REST_DELAY_MS } from "../../src/components/ChatComposer";

describe("ChatComposer while streaming", () => {
  it("lets you type, shows Stop instead of Send, and does not send on Enter", async () => {
    const onChange = vi.fn();
    const onSubmit = vi.fn();
    render(<ChatComposer value="next question" onChange={onChange} onSubmit={onSubmit} streaming onStop={() => {}} />);
    const box = screen.getByRole("textbox");
    expect(box).toBeEnabled();
    await userEvent.type(box, "x");
    expect(onChange).toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
  });

  it("stays disabled when the page says so", () => {
    render(<ChatComposer value="" onChange={() => {}} onSubmit={() => {}} disabled />);
    expect(screen.getByRole("textbox")).toBeDisabled();
  });

  it("says \"Ask Lumogis\" and keeps the accessible name \"Message\" (LUM-1047 fix pass 2)", () => {
    render(<ChatComposer value="" onChange={() => {}} onSubmit={() => {}} />);
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveAttribute("placeholder", "Ask Lumogis");
  });

  it("sends on Enter when idle", () => {
    const onSubmit = vi.fn();
    render(<ChatComposer value="hi" onChange={() => {}} onSubmit={onSubmit} />);
    fireEvent.submit(screen.getByRole("textbox").closest("form")!);
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });
});

// LUM-1047: the pill layout. jsdom cannot evaluate container queries, so these are structure and
// class assertions; the pixels are Playwright's job (tests/e2e/chat_phone.spec.ts).
describe("ChatComposer pill layout (LUM-1047)", () => {
  const voice = async () => "x";
  const all = () => (
    <ChatComposer
      value="hi"
      onChange={() => {}}
      onSubmit={() => {}}
      voiceTranscribe={voice}
      modelSlot={<span data-testid="chip">chip</span>}
      attachButton={<button type="button" data-testid="attach">attach</button>}
    />
  );

  it("keeps separate Stop and Send nodes", () => {
    const { rerender } = render(all());
    const send = screen.getByRole("button", { name: "Send" });
    rerender(
      <ChatComposer value="hi" onChange={() => {}} onSubmit={() => {}} streaming onStop={() => {}} />,
    );
    expect(screen.getByRole("button", { name: "Stop" })).not.toBe(send);
    expect(send.isConnected).toBe(false);
  });

  it("holds every control in one grid, in tab order: text, attach, chip, Dictate, Send", () => {
    render(all());
    const grid = screen.getByTestId("composer-grid");
    const order = [
      screen.getByRole("textbox"),
      screen.getByTestId("attach"),
      screen.getByTestId("chip"),
      screen.getByRole("button", { name: "Send" }),
    ];
    for (const el of order) expect(grid.contains(el)).toBe(true);
    const positions = order.map((el) => Array.from(grid.querySelectorAll("*")).indexOf(el));
    expect(positions).toEqual([...positions].sort((a, b) => a - b));
  });

  it("every cell names its grid area, Stop included", () => {
    const recorder = installMockMediaRecorder(); // Dictate renders only where the browser can record
    const { rerender } = render(all());
    expect(screen.getByRole("textbox").className).toContain("[grid-area:text]");
    expect(screen.getByTestId("attach").parentElement!.className).toContain("[grid-area:attach]");
    expect(screen.getByTestId("chip").parentElement!.className).toContain("[grid-area:chip]");
    expect(screen.getByTestId("voice-dictation")?.className ?? "").toContain("[grid-area:voice]");
    expect(screen.getByRole("button", { name: "Send" }).className).toContain("[grid-area:send]");
    rerender(<ChatComposer value="hi" onChange={() => {}} onSubmit={() => {}} streaming onStop={() => {}} />);
    expect(screen.getByRole("button", { name: "Stop" }).className).toContain("[grid-area:send]");
    recorder.uninstall();
  });

  it("absent cells render nothing", () => {
    render(<ChatComposer value="hi" onChange={() => {}} onSubmit={() => {}} />);
    const grid = screen.getByTestId("composer-grid");
    expect(grid.querySelector("[class*='grid-area:chip']")).toBeNull();
    expect(grid.querySelector("[class*='grid-area:attach']")).toBeNull();
    expect(grid.querySelector("[class*='grid-area:voice']")).toBeNull();
    expect(grid.contains(screen.getByRole("textbox"))).toBe(true);
    expect(grid.contains(screen.getByRole("button", { name: "Send" }))).toBe(true);
  });
});

// LUM-1047 fix pass: the phone composer rests as one row and opens to two. jsdom cannot evaluate
// container queries, so these pin the state machine (`form[data-state]`) and the class switch;
// the layout proof is tests/e2e/chat_phone.spec.ts.
describe("ChatComposer rest and open (LUM-1047 fix pass)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  type Props = Partial<Parameters<typeof ChatComposer>[0]>;
  const harness = (props: Props = {}) => (
    <div>
      <button type="button">Outside</button>
      <ChatComposer
        value=""
        onChange={() => {}}
        onSubmit={() => {}}
        attachButton={<button type="button" data-testid="attach">attach</button>}
        modelSlot={
          <select aria-label="Model">
            <option>a</option>
          </select>
        }
        {...props}
      />
    </div>
  );
  const form = () => screen.getByRole("textbox").closest("form")!;
  const textbox = () => screen.getByRole("textbox");
  const select = () => screen.getByRole("combobox", { name: "Model" });
  const outside = () => screen.getByRole("button", { name: "Outside" });
  /** One animation frame (the open waits for it). */
  const open = () => act(() => vi.advanceTimersByTime(20));
  /** Past the close delay. */
  const settle = () => act(() => vi.advanceTimersByTime(REST_DELAY_MS));

  it("starts at rest: chip hidden, one-row template", () => {
    render(harness());
    expect(form()).toHaveAttribute("data-state", "rest");
    expect(screen.getByTestId("composer-model").className).toContain("@max-[559px]:sr-only");
    expect(screen.getByTestId("composer-grid").className).toContain("[grid-template-areas:'attach_text_voice_send']");
  });

  it("focusing the text box opens it one frame later; leaving the form closes it after 350 ms", () => {
    render(harness());
    act(() => textbox().focus());
    expect(form()).toHaveAttribute("data-state", "rest");
    open();
    expect(form()).toHaveAttribute("data-state", "open");
    expect(screen.getByTestId("composer-model").className).not.toContain("sr-only");
    expect(screen.getByTestId("composer-grid").className).not.toContain("attach_text_voice_send");
    act(() => outside().focus());
    act(() => vi.advanceTimersByTime(REST_DELAY_MS - 1));
    expect(form()).toHaveAttribute("data-state", "open");
    act(() => vi.advanceTimersByTime(1));
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  it("moving focus to the model select keeps it open", () => {
    render(harness());
    act(() => textbox().focus());
    open();
    act(() => select().focus());
    settle();
    expect(form()).toHaveAttribute("data-state", "open");
  });

  it("a blur with no relatedTarget keeps it open while focus is still inside (the iOS picker case)", () => {
    render(harness());
    act(() => textbox().focus());
    open();
    act(() => select().focus());
    fireEvent.focusOut(select(), { relatedTarget: null });
    settle();
    expect(form()).toHaveAttribute("data-state", "open");
  });

  it("a blur with no relatedTarget closes it when focus really left", () => {
    render(harness());
    act(() => textbox().focus());
    open();
    act(() => select().focus());
    act(() => outside().focus());
    fireEvent.focusOut(select(), { relatedTarget: null });
    settle();
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  it("focus coming back cancels a pending close", () => {
    render(harness());
    act(() => textbox().focus());
    open();
    act(() => outside().focus());
    act(() => vi.advanceTimersByTime(100));
    act(() => textbox().focus());
    settle();
    expect(form()).toHaveAttribute("data-state", "open");
  });

  it("a button at rest does not open it", () => {
    render(harness());
    act(() => screen.getByTestId("attach").focus());
    open();
    settle();
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  it("focus that moves on to a button within the same frame does not open it", () => {
    render(harness());
    act(() => textbox().focus());
    act(() => screen.getByTestId("attach").focus());
    open();
    settle();
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  it("text or attachments keep it open without focus", () => {
    const { rerender } = render(harness({ value: "hi" }));
    expect(form()).toHaveAttribute("data-state", "open");
    rerender(harness({ value: "", attachmentCount: 1 }));
    expect(form()).toHaveAttribute("data-state", "open");
    rerender(harness({ value: "", attachmentCount: 0 }));
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  it("showModelAtRest keeps it open, and dropping it returns to rest", () => {
    const { rerender } = render(harness({ showModelAtRest: true }));
    expect(form()).toHaveAttribute("data-state", "open");
    rerender(harness());
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  it("with no second-row control (document chat) it never opens", () => {
    const { rerender } = render(harness({ attachButton: undefined, modelSlot: undefined }));
    act(() => textbox().focus());
    open();
    expect(form()).toHaveAttribute("data-state", "rest");
    rerender(harness({ attachButton: undefined, modelSlot: undefined, value: "hi" }));
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  // LUM-1047 fix pass 2 (G4). jsdom has no layout (`scrollHeight` is 0), so this proves only that
  // the height is measured again when the box comes to rest; the centring itself is
  // tests/e2e/chat_phone.spec.ts "after a send and a blur the resting text is centred on Send".
  it("measures the text box again when it goes from open to rest", () => {
    const { rerender } = render(harness({ value: "hi" }));
    act(() => textbox().focus());
    open();
    expect(form()).toHaveAttribute("data-state", "open");
    rerender(harness({ value: "" }));
    const writes: string[] = [];
    Object.defineProperty(textbox().style, "height", {
      configurable: true,
      get: () => "",
      set: (v: string) => void writes.push(v),
    });
    act(() => outside().focus());
    expect(writes).toHaveLength(0);
    settle();
    expect(form()).toHaveAttribute("data-state", "rest");
    expect(writes.length).toBeGreaterThan(0);
  });

  it("becoming disabled resets the focus state", () => {
    const { rerender } = render(harness());
    act(() => textbox().focus());
    open();
    expect(form()).toHaveAttribute("data-state", "open");
    rerender(harness({ disabled: true }));
    expect(form()).toHaveAttribute("data-state", "rest");
  });

  it("the glow is for fine pointers only (class string; the e2e E4 case is the proof)", () => {
    render(harness());
    const tokens = form().className.split(/\s+/);
    expect(tokens).toContain("pointer-fine:focus-within:ring-3");
    expect(tokens).not.toContain("focus-within:ring-3");
    expect(tokens).toContain("focus-within:border-ring");
  });

  it("the pending close is cancelled on unmount", () => {
    const setSpy = vi.spyOn(globalThis, "setTimeout");
    const clearSpy = vi.spyOn(globalThis, "clearTimeout");
    const { unmount } = render(harness());
    act(() => textbox().focus());
    open();
    setSpy.mockClear();
    act(() => outside().focus());
    const closeCall = setSpy.mock.calls.findIndex((c) => c[1] === REST_DELAY_MS);
    expect(closeCall).toBeGreaterThanOrEqual(0);
    const id = setSpy.mock.results[closeCall]!.value;
    unmount();
    expect(clearSpy).toHaveBeenCalledWith(id);
  });
});
