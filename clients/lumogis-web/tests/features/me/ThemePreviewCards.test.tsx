// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1048 — Look and feel as three preview cards: one radio group named "Theme".

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { getStoredTheme } from "../../../src/design/theme";
import { ThemePreviewCards } from "../../../src/features/me/ThemePreviewCards";

afterEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

describe("ThemePreviewCards", () => {
  it("is a radiogroup named Theme with Light, Dark and System; the stored theme is checked", () => {
    localStorage.setItem("lumogis-theme", "light");
    render(<ThemePreviewCards />);
    const group = screen.getByRole("radiogroup", { name: "Theme" });
    expect(group).toBeInTheDocument();
    for (const name of ["Light", "Dark", "System"]) expect(screen.getByRole("radio", { name })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Light" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: "Dark" })).toHaveAttribute("aria-checked", "false");
  });

  it("choosing Dark stores it and applies it to <html>", async () => {
    render(<ThemePreviewCards />);
    await userEvent.click(screen.getByRole("radio", { name: "Dark" }));
    expect(getStoredTheme()).toBe("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(screen.getByRole("radio", { name: "Dark" })).toHaveAttribute("aria-checked", "true");
  });

  it("arrow keys move between the cards", async () => {
    render(<ThemePreviewCards />);
    screen.getByRole("radio", { name: "System" }).focus();
    await userEvent.keyboard("{ArrowLeft}");
    expect(screen.getByRole("radio", { name: "Dark" })).toHaveFocus();
  });
});
