// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// ModelChip (LUM-993 Decision 9): the composer's model choice. LUM-1047 fix pass 2: usable
// models only, in sections, by name; the chip shows the name and a house or cloud icon; with no
// usable model it is a link to Settings → AI models. Loading and error states are compact.
// Every render is inside a router: the chip may render a <Link>.

import { render as rtlRender, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { ModelDescriptor } from "../../../src/api/models";
import { ModelChip, modelSection } from "../../../src/features/chat/ModelChip";

const render = (ui: ReactElement) => rtlRender(<MemoryRouter>{ui}</MemoryRouter>);

const model = (over: Partial<ModelDescriptor>): ModelDescriptor =>
  ({ id: "llama", label: "Llama", is_local: true, enabled: true, ...over }) as ModelDescriptor;

const MODELS = [
  model({}),
  model({ id: "claude", label: "Claude", is_local: false, enabled: false, disabled_reason: "privacy_mode" }),
  model({ id: "gpt", label: "GPT", is_local: false, enabled: false, disabled_reason: "no_credentials" }),
  model({ id: "x", label: "X", is_local: false, enabled: false, disabled_reason: "something_new" as ModelDescriptor["disabled_reason"] }),
];
const SUB = model({ id: "sub", label: "Claude Sub", is_local: false, subscription: true });
const GPT4O = model({ id: "gpt4o", label: "GPT-4o", is_local: false });
const ALL = [...MODELS, SUB, GPT4O];
const visibleChip = () => screen.getByRole("combobox", { name: "Model" }).parentElement!.querySelector("[aria-hidden='true']")!;

describe("ModelChip", () => {
  it("lists only usable models, by name without \"(local)\"", async () => {
    const onChange = vi.fn();
    render(<ModelChip models={ALL} value="llama" onChange={onChange} error={null} onRetry={() => {}} />);
    const select = screen.getByRole("combobox", { name: "Model" });
    const options = screen.getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["Llama", "Claude Sub", "GPT-4o"]);
    expect(options.some((o) => (o as HTMLOptionElement).disabled)).toBe(false);
    for (const o of options) expect(o.textContent).not.toMatch(/\(local\)|—/);
    await userEvent.selectOptions(select, "gpt4o");
    expect(onChange).toHaveBeenCalledWith("gpt4o");
  });

  it("groups into sections in order", () => {
    render(<ModelChip models={[GPT4O, SUB, ...MODELS]} value="llama" onChange={() => {}} error={null} onRetry={() => {}} />);
    const groups = screen.getAllByRole("group");
    expect(groups.map((g) => g.getAttribute("label"))).toEqual(["On this computer", "Subscription", "Online"]);
  });

  it("has no headings with one section", () => {
    render(<ModelChip models={[model({}), model({ id: "q", label: "Qwen" })]} value="llama" onChange={() => {}} error={null} onRetry={() => {}} />);
    expect(screen.queryAllByRole("group")).toHaveLength(0);
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["Llama", "Qwen"]);
  });

  it("a subscription flag on a local model keeps it on this computer", () => {
    expect(modelSection(model({ subscription: true }))).toBe("local");
    expect(modelSection(SUB)).toBe("subscription");
    expect(modelSection(GPT4O)).toBe("online");
  });

  it("the chip shows the name, an icon and a screen-reader hint", () => {
    const { rerender } = render(<ModelChip models={ALL} value="llama" onChange={() => {}} error={null} onRetry={() => {}} />);
    const hint = () => {
      const id = screen.getByRole("combobox", { name: "Model" }).getAttribute("aria-describedby")!;
      return document.getElementById(id)!.textContent;
    };
    expect(visibleChip()).toHaveTextContent(/^Llama$/);
    expect(visibleChip().querySelector("svg")).not.toBeNull();
    expect(hint()).toBe("Runs on this computer");
    for (const value of ["gpt4o", "sub"]) {
      rerender(
        <MemoryRouter>
          <ModelChip models={ALL} value={value} onChange={() => {}} error={null} onRetry={() => {}} />
        </MemoryRouter>,
      );
      expect(hint()).toBe("Online");
    }
    expect(visibleChip()).toHaveTextContent(/^Claude Sub$/);
  });

  it("with no usable model the chip is a link to Settings → AI models", () => {
    render(<ModelChip models={MODELS.slice(1)} value="claude" onChange={() => {}} error={null} onRetry={() => {}} />);
    const link = screen.getByRole("link", { name: /No model available/ });
    expect(link).toHaveAttribute("href", "/settings/models");
    expect(link).toHaveTextContent("No model available");
    expect(screen.queryByRole("combobox")).toBeNull();
  });

  it("a current model that is not usable shows a hidden fallback option, not another model", () => {
    render(<ModelChip models={MODELS} value="claude" onChange={() => {}} error={null} onRetry={() => {}} />);
    const select = screen.getByRole("combobox", { name: "Model" }) as HTMLSelectElement;
    expect(select.value).toBe("claude");
    expect(visibleChip()).toHaveTextContent(/^Choose a model$/);
    expect(visibleChip().querySelector("svg")).toBeNull();
    expect(select).not.toHaveAttribute("aria-describedby");
    const fallback = select.querySelector("option[value='claude']") as HTMLOptionElement;
    expect(fallback.disabled).toBe(true);
    expect(fallback.hidden).toBe(true);
  });

  it("shows a quiet loading state before the models arrive", () => {
    render(<ModelChip models={[]} value="claude" onChange={() => {}} error={null} onRetry={() => {}} />);
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByText("Loading models…").closest("[aria-busy]")).toHaveAttribute("aria-busy", "true");
  });

  it("says when models cannot be loaded and offers Retry", async () => {
    const onRetry = vi.fn();
    render(<ModelChip models={[]} value="claude" onChange={() => {}} error="Lumogis couldn't load the models. Try again." onRetry={onRetry} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Lumogis couldn't load the models. Try again.");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("shows a friendly name over a transparent select that still fills the chip", () => {
    render(<ModelChip models={MODELS} value="llama" onChange={() => {}} error={null} onRetry={() => {}} />);
    const select = screen.getByRole("combobox", { name: "Model" });
    expect(select.className).toContain("opacity-0");
    expect(select.className).toContain("absolute");
    expect(select.className).toContain("text-[16px]");
    expect(visibleChip()).toHaveTextContent(/^Llama$/);
  });

  it("the error branch keeps role=alert, the Retry name and the sentence in the DOM", () => {
    render(<ModelChip models={[]} value="x" onChange={() => {}} error="Couldn't load the models." onRetry={() => {}} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Couldn't load the models.");
    expect(alert).toHaveAttribute("title", "Couldn't load the models.");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    // LUM-1047 fix pass: the chip shows only in the open composer or on a wide screen, so the
    // sentence is visible text there (the composer hides the whole chip at rest).
    expect(screen.getByText("Couldn't load the models.").className).not.toContain("sr-only");
  });

  it("the loading text is visible text (LUM-1047 fix pass)", () => {
    render(<ModelChip models={[]} value="x" onChange={() => {}} error={null} onRetry={() => {}} />);
    expect(screen.getByText("Loading models…").className).not.toContain("sr-only");
  });
});
