// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-1017 W3 — pasting into the composer. Files with no text become attachments. A
// paste that carries text stays a text paste, even when the clipboard also holds a
// picture: a table copied from Excel, Word or Sheets comes with a rendered PNG, which
// must not turn into a chip.

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ChatComposer } from "../../src/components/ChatComposer";

function clipboard(text: string, files: File[]) {
  return {
    getData: (type: string) => (type === "text/plain" ? text : ""),
    files,
    types: [...(text ? ["text/plain"] : []), ...(files.length ? ["Files"] : [])],
  };
}

const png = () => new File(["x"], "image.png", { type: "image/png" });

describe("ChatComposer paste (LUM-1017 W3)", () => {
  it("files and no text call onPasteFiles and prevent the default paste", () => {
    const onPasteFiles = vi.fn();
    render(<ChatComposer value="" onChange={() => {}} onSubmit={() => {}} onPasteFiles={onPasteFiles} />);
    const file = png();
    const notCancelled = fireEvent.paste(screen.getByRole("textbox"), { clipboardData: clipboard("", [file]) });
    expect(onPasteFiles).toHaveBeenCalledTimes(1);
    expect(onPasteFiles).toHaveBeenCalledWith([file]);
    expect(notCancelled).toBe(false); // preventDefault was called
  });

  it("files plus text (an Excel table) keeps the text and attaches nothing", () => {
    const onPasteFiles = vi.fn();
    render(<ChatComposer value="" onChange={() => {}} onSubmit={() => {}} onPasteFiles={onPasteFiles} />);
    const notCancelled = fireEvent.paste(screen.getByRole("textbox"), {
      clipboardData: clipboard("A1\tB1\nA2\tB2", [png()]),
    });
    expect(onPasteFiles).not.toHaveBeenCalled();
    expect(notCancelled).toBe(true); // the browser pastes the text as usual
  });

  it("text only is a normal paste", () => {
    const onPasteFiles = vi.fn();
    render(<ChatComposer value="" onChange={() => {}} onSubmit={() => {}} onPasteFiles={onPasteFiles} />);
    const notCancelled = fireEvent.paste(screen.getByRole("textbox"), { clipboardData: clipboard("hello", []) });
    expect(onPasteFiles).not.toHaveBeenCalled();
    expect(notCancelled).toBe(true);
  });

  it("without onPasteFiles a file paste is left to the browser", () => {
    render(<ChatComposer value="" onChange={() => {}} onSubmit={() => {}} />);
    const notCancelled = fireEvent.paste(screen.getByRole("textbox"), { clipboardData: clipboard("", [png()]) });
    expect(notCancelled).toBe(true);
  });
});
