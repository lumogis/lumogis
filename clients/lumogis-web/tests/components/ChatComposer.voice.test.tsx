// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-653 — the dictation button in ChatComposer: gated on the injected
// voiceTranscribe prop, inserts at the caret, and restores the caret AFTER the
// controlled value commits.

import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ChatComposer } from "../../src/components/ChatComposer";
import { installMockMediaRecorder } from "../helpers/mockMediaRecorder";

afterEach(() => {
  vi.unstubAllGlobals();
});

function Harness({ transcript }: { transcript: string }) {
  const [value, setValue] = useState("abc");
  return (
    <ChatComposer
      value={value}
      onChange={setValue}
      onSubmit={() => {}}
      showLabel={false}
      voiceTranscribe={async () => transcript}
    />
  );
}

describe("ChatComposer voice dictation", () => {
  it("renders the dictate button only when voiceTranscribe is provided", () => {
    const { rerender } = render(
      <ChatComposer value="" onChange={() => {}} onSubmit={() => {}} />,
    );
    expect(screen.queryByRole("button", { name: "Dictate" })).toBeNull();

    installMockMediaRecorder();
    rerender(
      <ChatComposer
        value=""
        onChange={() => {}}
        onSubmit={() => {}}
        voiceTranscribe={async () => "x"}
      />,
    );
    expect(screen.getByRole("button", { name: "Dictate" })).toBeInTheDocument();
  });

  it("inserts the transcript at the caret and restores the caret after commit", async () => {
    const h = installMockMediaRecorder();
    const user = userEvent.setup();
    render(<Harness transcript="XY" />);

    const ta = screen.getByRole("textbox") as HTMLTextAreaElement;
    ta.focus();
    ta.setSelectionRange(2, 2); // caret between "ab" and "c"

    await user.click(screen.getByRole("button", { name: "Dictate" }));
    await user.click(screen.getByRole("button", { name: "Stop dictation" }));

    await waitFor(() => expect(ta.value).toBe("abXYc"));
    // Caret restored to after the inserted text, not jumped to the end.
    expect(ta.selectionStart).toBe(4);
    h.uninstall();
  });
});

// LUM-1042 — the Talk button beside Dictate.
describe("ChatComposer Talk (voice mode)", () => {
  const base = { value: "", onChange: () => {}, onSubmit: () => {} };

  it("shows Talk beside Dictate when onTalk is given and the composer is not streaming", async () => {
    installMockMediaRecorder();
    const onTalk = vi.fn();
    render(<ChatComposer {...base} voiceTranscribe={async () => "x"} onTalk={onTalk} />);
    const talk = screen.getByRole("button", { name: "Talk with Lumogis" });
    expect(screen.getByRole("button", { name: "Dictate" })).toBeInTheDocument();
    await userEvent.setup().click(talk);
    expect(onTalk).toHaveBeenCalledTimes(1);
  });

  it("is absent without the prop, and hidden while streaming", () => {
    const { rerender } = render(<ChatComposer {...base} />);
    expect(screen.queryByRole("button", { name: "Talk with Lumogis" })).toBeNull();
    rerender(<ChatComposer {...base} onTalk={() => {}} streaming onStop={() => {}} />);
    expect(screen.queryByRole("button", { name: "Talk with Lumogis" })).toBeNull();
  });

  it("works without dictation (no speech-to-text recorder in the browser)", () => {
    render(<ChatComposer {...base} onTalk={() => {}} />);
    expect(screen.getByRole("button", { name: "Talk with Lumogis" })).toBeInTheDocument();
  });

  it("hides Talk while dictation records: one owner of the microphone", async () => {
    installMockMediaRecorder();
    render(<ChatComposer {...base} voiceTranscribe={async () => "x"} onTalk={() => {}} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Dictate" }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Talk with Lumogis" })).toBeNull());
  });

  it("keeps the voice cell's grid area whichever buttons it holds", () => {
    installMockMediaRecorder();
    render(<ChatComposer {...base} voiceTranscribe={async () => "x"} onTalk={() => {}} />);
    const talk = screen.getByTestId("composer-talk");
    expect(talk.parentElement!.className).toContain("[grid-area:voice]");
  });
});
