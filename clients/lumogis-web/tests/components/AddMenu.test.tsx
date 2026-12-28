// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1048 (item 10) — the composer's "+": an Add sheet (Camera, Photos, Files) on a touch
// screen, a Photos/Files menu with a mouse; the three inputs live OUTSIDE the layers, so a
// picker that answers after the sheet closed still reaches `onFiles` (iOS Safari drops the
// change event of an input removed from the DOM).

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BookOpen, Globe } from "lucide-react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { IngestLimits } from "../../src/api/chatAttachments";
import { AddMenu } from "../../src/components/AddMenu";
import { acceptFromLimits } from "../../src/features/chat/attachments/useIngestLimits";

const LIMITS: IngestLimits = {
  max_file_bytes: 1,
  max_image_bytes: 1,
  max_image_pixels: 1,
  document_extensions: [".pdf", ".docx"],
  image_extensions: [".jpg", ".png", ".webp"],
  image_mime_types: ["image/jpeg", "image/png", "image/webp"],
  ocr_enabled: true,
  max_attachments_per_message: 5,
  chat_ocr_max_pages: 20,
} as IngestLimits;

function pointer(coarse: boolean) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((q: string) => ({ matches: coarse && q.includes("coarse"), media: q, addEventListener() {}, removeEventListener() {} })),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

function setup(props: Partial<Parameters<typeof AddMenu>[0]> = {}) {
  const onFiles = vi.fn();
  render(<AddMenu limits={LIMITS} onFiles={onFiles} {...props} />);
  return onFiles;
}

const file = (name: string, type: string) => new File(["x"], name, { type });

describe("AddMenu on a touch screen", () => {
  it("opens a sheet named Add with Camera, Photos and Files, and a Close", async () => {
    pointer(true);
    setup();
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    const sheet = await screen.findByRole("dialog", { name: "Add" });
    for (const name of ["Camera", "Photos", "Files", "Close"]) {
      expect(sheet.querySelector(`button[aria-label="${name}"]`) ?? screen.getByRole("button", { name })).toBeTruthy();
    }
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("Camera captures with the allowed image types; Photos takes images only; Files is unchanged", () => {
    pointer(true);
    setup();
    const camera = screen.getByTestId("chat-attach-camera-input");
    expect(camera).toHaveAttribute("capture", "environment");
    expect(camera).toHaveAttribute("accept", acceptFromLimits(LIMITS, { photos: true, only: "images" }));
    expect(camera.getAttribute("accept")).not.toContain(".pdf");
    const photos = screen.getByTestId("chat-attach-photos-input");
    expect(photos.getAttribute("accept")).toBe(".jpg,.png,.webp,image/jpeg,image/png,image/webp");
    expect(photos).not.toHaveAttribute("capture");
    const files = screen.getByTestId("chat-attach-input");
    expect(files).toHaveAttribute("accept", acceptFromLimits(LIMITS, { photos: true }));
    expect(files).toHaveAttribute("multiple");
    expect(files).not.toHaveAttribute("capture");
  });

  it("without limits the Camera still asks for images (capture needs an image accept)", () => {
    pointer(true);
    setup({ limits: null });
    expect(screen.getByTestId("chat-attach-camera-input")).toHaveAttribute("accept", "image/*");
  });

  it("a row clicks its input in the gesture and closes the sheet; the chosen file reaches onFiles", async () => {
    pointer(true);
    const onFiles = setup();
    const photos = screen.getByTestId("chat-attach-photos-input") as HTMLInputElement;
    const clicked = vi.spyOn(photos, "click");
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    await userEvent.click(await screen.findByRole("button", { name: "Photos" }));
    expect(clicked).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Add" })).toBeNull());
    // The picker answers after the sheet has closed: the input is still in the DOM.
    expect(photos.isConnected).toBe(true);
    const pic = file("roof.jpg", "image/jpeg");
    fireEvent.change(photos, { target: { files: [pic] } });
    expect(onFiles).toHaveBeenCalledWith([pic]);
  });

  it("each input hands its files to onFiles", () => {
    pointer(true);
    const onFiles = setup();
    for (const id of ["chat-attach-camera-input", "chat-attach-photos-input", "chat-attach-input"]) {
      const f = file(`${id}.png`, "image/png");
      fireEvent.change(screen.getByTestId(id), { target: { files: [f] } });
      expect(onFiles).toHaveBeenLastCalledWith([f]);
    }
  });

  it("renders extra rows (LUM-1030's From your Library)", async () => {
    pointer(true);
    const onSelect = vi.fn();
    setup({ extraRows: [{ key: "library", label: "From your Library", icon: BookOpen, onSelect }] });
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    await userEvent.click(await screen.findByRole("button", { name: "From your Library" }));
    expect(onSelect).toHaveBeenCalled();
  });
});

describe("AddMenu with a mouse", () => {
  it("opens a menu with Photos and Files, and no Camera", async () => {
    pointer(false);
    setup();
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    expect(await screen.findByRole("menuitem", { name: "Photos" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Files" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Camera" })).toBeNull();
    expect(screen.queryByRole("dialog", { name: "Add" })).toBeNull();
  });

  it("Files clicks the Files input", async () => {
    pointer(false);
    setup();
    const files = screen.getByTestId("chat-attach-input") as HTMLInputElement;
    const clicked = vi.spyOn(files, "click");
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Files" }));
    expect(clicked).toHaveBeenCalledTimes(1);
  });

  it("disabled disables the button", () => {
    pointer(false);
    setup({ disabled: true });
    expect(screen.getByRole("button", { name: "Attach a file or photo" })).toBeDisabled();
  });
});

describe("AddMenu checked rows (LUM-56)", () => {
  const row = (checked: boolean, onSelect = vi.fn()) => ({
    key: "web-search",
    label: "Search the web",
    icon: Globe,
    checked,
    description: "Sends a few words from your message to public search engines.",
    onSelect,
  });

  it("with a mouse a checked row is a menuitemcheckbox with aria-checked and its description", async () => {
    pointer(false);
    const onSelect = vi.fn();
    setup({ extraRows: [row(true, onSelect)] });
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    const item = await screen.findByRole("menuitemcheckbox", { name: /Search the web/ });
    expect(item).toHaveAttribute("aria-checked", "true");
    expect(item).toHaveTextContent("Sends a few words from your message to public search engines.");
    await userEvent.click(item);
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it("an unchecked row says aria-checked false; a row without `checked` stays a plain menuitem", async () => {
    pointer(false);
    setup({ extraRows: [row(false), { key: "library", label: "From your Library", icon: BookOpen, onSelect: vi.fn() }] });
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    expect(await screen.findByRole("menuitemcheckbox", { name: /Search the web/ })).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("menuitem", { name: "From your Library" })).toBeInTheDocument();
  });

  it("on a touch screen the row is a switch in the sheet, with a check mark when on", async () => {
    pointer(true);
    const onSelect = vi.fn();
    setup({ extraRows: [row(true, onSelect)] });
    await userEvent.click(screen.getByRole("button", { name: "Attach a file or photo" }));
    const sw = await screen.findByRole("switch", { name: /Search the web/ });
    expect(sw).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("add-menu-check")).toBeInTheDocument();
    await userEvent.click(sw);
    expect(onSelect).toHaveBeenCalledTimes(1);
  });
});
