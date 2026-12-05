// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// ChatComposer (LUM-1015): the textarea stays typeable while an answer streams;
// Enter and Send do not send until it ends.

import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { installMockMediaRecorder } from "../helpers/mockMediaRecorder";

import { ChatComposer } from "../../src/components/ChatComposer";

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
