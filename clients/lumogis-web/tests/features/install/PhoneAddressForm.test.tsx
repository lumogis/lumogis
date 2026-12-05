// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — the address field. It makes no request of its own.

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PhoneAddressForm, type PhoneAddressFormProps } from "../../../src/features/install/PhoneAddressForm";
import { SECURE_ADDRESS_DOCS_URL } from "../../../src/copy/docLinks";
import { INSTALL_COPY } from "../../../src/copy/install";
import { normaliseOrigin } from "../../../src/pwa/install/phoneAddress";

const address = {
  url: null,
  source: null,
  plainAlternative: null,
  plainAlternativeSource: null,
  secureAddress: null,
  lanUnknown: true,
  detectionCannotWork: false,
  hostIsName: false,
};

function mount(over: Partial<PhoneAddressFormProps> = {}) {
  const props: PhoneAddressFormProps = {
    address,
    saveTyped: vi.fn((raw: string) => (normaliseOrigin(raw) ? ("ok" as const) : ("invalid" as const))),
    clearTyped: vi.fn(),
    detecting: false,
    detectFailed: false,
    defaultOpen: true,
    ...over,
  };
  return { props, ...render(<PhoneAddressForm {...props} />) };
}

describe("PhoneAddressForm", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("detecting: a muted line, and the field still works", async () => {
    const user = userEvent.setup();
    const { props } = mount({ detecting: true });
    expect(screen.getByText(INSTALL_COPY.detecting)).toBeInTheDocument();
    await user.type(screen.getByRole("textbox"), "192.168.1.20");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(props.saveTyped).toHaveBeenCalledWith("192.168.1.20");
  });

  it("failed, with Look again: it calls back; it is disabled while detecting", async () => {
    const user = userEvent.setup();
    const onDetectAgain = vi.fn();
    const { rerender, props } = mount({ detectFailed: true, onDetectAgain });
    expect(screen.getByText(INSTALL_COPY.detectFailed)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Look again" }));
    expect(onDetectAgain).toHaveBeenCalledTimes(1);
    rerender(<PhoneAddressForm {...props} detectFailed onDetectAgain={onDetectAgain} detecting />);
    expect(screen.getByRole("button", { name: "Look again" })).toBeDisabled();
  });

  it("failed, with no onDetectAgain: the message and no Look again", () => {
    mount({ detectFailed: true });
    expect(screen.getByText(INSTALL_COPY.detectFailed)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Look again" })).toBeNull();
  });

  it("makes no request of its own", async () => {
    const f = vi.fn();
    vi.stubGlobal("fetch", f);
    const user = userEvent.setup();
    mount();
    await user.type(screen.getByRole("textbox"), "192.168.1.20");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(f).not.toHaveBeenCalled();
  });

  it.each(["localhost", "attacker.example"])("%s is refused with the home-network message", async (bad) => {
    const user = userEvent.setup();
    mount();
    await user.type(screen.getByRole("textbox"), bad);
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert")).toHaveTextContent(INSTALL_COPY.invalidAddress);
  });

  it("a stored address can be forgotten", async () => {
    const user = userEvent.setup();
    const { props } = mount({ address: { ...address, url: "http://192.168.1.30", source: "stored", lanUnknown: false } });
    await user.click(screen.getByRole("button", { name: INSTALL_COPY.forget }));
    expect(props.clearTyped).toHaveBeenCalledTimes(1);
  });

  it("an address Core finds after the form opened is shown in the field until the person types", () => {
    const { rerender, props } = mount();
    expect(screen.getByRole("textbox")).toHaveValue("");
    rerender(
      <PhoneAddressForm
        {...props}
        address={{ ...address, url: "http://192.168.1.20:3000", source: "admin-prefill", lanUnknown: false }}
      />,
    );
    expect(screen.getByRole("textbox")).toHaveValue("http://192.168.1.20:3000");
  });

  it("links to the one docs copy of how to find the address", () => {
    mount();
    expect(screen.getByRole("link", { name: INSTALL_COPY.howToFindLink })).toHaveAttribute("href", SECURE_ADDRESS_DOCS_URL);
  });
});
