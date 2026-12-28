// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { VoiceModeSheet } from "../../../src/features/voice/VoiceModeSheet";
import type { VoiceModeHandle } from "../../../src/features/voice/useVoiceMode";
import type { VoiceSnapshot } from "../../../src/features/voice/voiceLoop";

const SNAP: VoiceSnapshot = {
  state: "listening",
  level: 0,
  transcript: "",
  answerText: "",
  error: null,
  notice: null,
  fatal: false,
  heard: false,
  mode: "home",
  bargeIn: "tap",
  micReady: true,
  debug: { droppedFrames: 0 },
};

function handle(over: Partial<VoiceSnapshot> = {}, fns: Partial<VoiceModeHandle> = {}): VoiceModeHandle {
  return {
    supported: true,
    open: vi.fn(),
    close: vi.fn(),
    interrupt: vi.fn(),
    tryAgain: vi.fn(),
    isOpen: true,
    snapshot: { ...SNAP, ...over },
    ...fns,
  };
}

function ui(v: VoiceModeHandle, web: { webOn?: boolean; webAvailable?: boolean } = {}) {
  const onWebSearchChange = vi.fn();
  render(
    <VoiceModeSheet
      voice={v}
      webOn={web.webOn ?? false}
      webAvailable={web.webAvailable ?? true}
      onWebSearchChange={onWebSearchChange}
    />,
  );
  return { onWebSearchChange };
}

describe("VoiceModeSheet", () => {
  it.each([
    ["listening", "Listening…"],
    ["transcribing", "Getting your words…"],
    ["thinking", "Thinking…"],
    ["speaking", "Speaking… tap to interrupt"],
  ] as const)("says %s in one polite status line", (state, text) => {
    ui(handle({ state }));
    const status = screen.getByTestId("voice-status");
    expect(status).toHaveTextContent(text);
    expect(status).toHaveAttribute("role", "status");
    expect(status).toHaveAttribute("aria-live", "polite");
  });

  it("says it is getting the microphone while it reopens", () => {
    ui(handle({ state: "listening", micReady: false }));
    expect(screen.getByTestId("voice-status")).toHaveTextContent("Getting the microphone…");
    expect(screen.getByTestId("voice-circle")).toHaveClass("bg-muted");
  });

  it("the circle is a button while Lumogis thinks or speaks, and tapping it interrupts", async () => {
    const v = handle({ state: "speaking" });
    ui(v);
    await userEvent.setup().click(screen.getByRole("button", { name: "Interrupt" }));
    expect(v.interrupt).toHaveBeenCalledTimes(1);
  });

  it("the circle is not a button while listening", () => {
    ui(handle({ state: "listening" }));
    expect(screen.queryByRole("button", { name: "Interrupt" })).toBeNull();
  });

  it("End closes it; Try again shows only for a recoverable error", async () => {
    const v = handle({ state: "error", error: "Transcription failed. Try again." });
    ui(v);
    await userEvent.setup().click(screen.getByTestId("voice-try-again"));
    expect(v.tryAgain).toHaveBeenCalled();
    await userEvent.setup().click(screen.getByTestId("voice-end"));
    expect(v.close).toHaveBeenCalled();
  });

  it("a fatal error offers End only", () => {
    ui(handle({ state: "error", error: "Voice mode stopped.", fatal: true }));
    expect(screen.queryByTestId("voice-try-again")).toBeNull();
    expect(screen.getByTestId("voice-end")).toBeInTheDocument();
  });

  it("shows what was heard and the answer so far", () => {
    ui(handle({ state: "speaking", transcript: "What's in the freezer list?", answerText: "Peas and bread." }));
    expect(screen.getByTestId("voice-heard")).toHaveTextContent("What's in the freezer list?");
    expect(screen.getByTestId("voice-answer")).toHaveTextContent("Peas and bread.");
  });

  it("says answers are shown, not spoken, when nothing can speak", () => {
    ui(handle({ mode: "text" }));
    expect(screen.getByTestId("voice-text-only")).toHaveTextContent("Answers are shown, not spoken, on this device.");
  });

  it("shows the tap notice after the self-heal", () => {
    ui(handle({ notice: "Tap to interrupt. Lumogis was hearing itself on this device." }));
    expect(screen.getByTestId("voice-notice")).toHaveTextContent(/hearing itself/);
  });

  it("shows web search when it is on for the chat, and its switch turns it off", async () => {
    const { onWebSearchChange } = ui(handle(), { webOn: true });
    expect(screen.getByTestId("voice-web")).toHaveTextContent("Searching the web is on for this chat.");
    await userEvent.setup().click(screen.getByRole("switch", { name: "Search the web" }));
    expect(onWebSearchChange).toHaveBeenCalledWith(false);
  });

  it("shows no web line when it is off, and no switch when web search is not available", () => {
    const off = render(
      <VoiceModeSheet voice={handle()} webOn={false} webAvailable onWebSearchChange={() => {}} />,
    );
    expect(screen.queryByTestId("voice-web")).toBeNull();
    off.unmount();
    ui(handle(), { webOn: true, webAvailable: false });
    expect(screen.getByTestId("voice-web")).toBeInTheDocument();
    expect(screen.queryByRole("switch")).toBeNull();
  });
});
