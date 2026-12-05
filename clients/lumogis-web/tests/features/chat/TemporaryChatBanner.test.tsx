// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  TEMPORARY_CHAT_BODY,
  TEMPORARY_CHAT_TITLE,
  TemporaryChatBanner,
} from "../../../src/features/chat/TemporaryChatBanner";

describe("TemporaryChatBanner", () => {
  it("renders its region with the title and the body", () => {
    render(<TemporaryChatBanner />);
    const region = screen.getByRole("region", { name: "Temporary chat" });
    expect(region).toHaveAttribute("data-testid", "temporary-chat-banner");
    expect(region).toHaveTextContent(TEMPORARY_CHAT_TITLE);
    expect(region).toHaveTextContent(TEMPORARY_CHAT_BODY);
  });

  it("says what stays true: memory is still used, an online provider sees the messages, actions still ask", () => {
    expect(TEMPORARY_CHAT_BODY).toMatch(/does not save this chat/);
    expect(TEMPORARY_CHAT_BODY).toMatch(/memory/);
    expect(TEMPORARY_CHAT_BODY).toMatch(/provider/);
    expect(TEMPORARY_CHAT_BODY).toMatch(/actions still ask first/);
  });
});
