// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1147 — the offer after a move: two stages, nothing sent before the user's yes.
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";

const mocks = vi.hoisted(() => ({
  getMailLike: vi.fn(),
  makeMoveRule: vi.fn(),
  moveMail: vi.fn(),
  undoStep: vi.fn(),
  switchRule: vi.fn(),
}));
vi.mock("../../../src/api/emailMoves", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  getMailLike: mocks.getMailLike,
  makeMoveRule: mocks.makeMoveRule,
  moveMail: mocks.moveMail,
  undoStep: mocks.undoStep,
}));
vi.mock("../../../src/api/meEmailLabels", () => ({ switchRule: mocks.switchRule }));
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => ({ client: {} }) }));

import { ApiError } from "../../../src/api/client";
import { MoveOffer, type MoveOfferProps } from "../../../src/features/email/MoveOffer";

const SENDER = "office@greenhill-school.example";
const DOMAIN = "greenhill-school.example";

const mail = (n: number, files: boolean) => ({
  signal_id: `old-${n}`,
  from_addr: SENDER,
  title: `Newsletter ${n}`,
  date: n === 3 ? null : "2026-12-01T08:00:00Z",
  files,
});

const LIKE = {
  sender: SENDER,
  domain: DOMAIN,
  future: true,
  folder: "Admin/School",
  mails: [mail(1, true), mail(2, true), mail(3, false)],
  more: false,
  checked: true,
};

function renderOffer(props: Partial<MoveOfferProps> = {}) {
  const onClose = vi.fn();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MoveOffer
        steps={[7]}
        moved={1}
        skipped={0}
        to="admin"
        toName="Admin"
        nameOf={() => "Admin"}
        offer
        onChanged={vi.fn()}
        onClose={onClose}
        {...props}
      />
    </QueryClientProvider>,
  );
  return { onClose };
}

const question = () => screen.findByText(`Do the same with other mail from ${SENDER}?`);

beforeEach(() => {
  vi.resetAllMocks();
  mocks.getMailLike.mockResolvedValue(LIKE);
  mocks.makeMoveRule.mockResolvedValue({ rule_id: "moved_1" });
  mocks.moveMail.mockResolvedValue({ steps: [8], moved: 2, skipped: [] });
  mocks.undoStep.mockResolvedValue({ undone: 1, kept: 0, rules: [] });
});

describe("MoveOffer", () => {
  it("asks with future ticked and older unticked, and sends nothing by itself", async () => {
    renderOffer();
    expect(screen.getByText("Moved to Admin.")).toBeInTheDocument();
    await question();
    expect(screen.getByRole("checkbox", { name: "Future mail" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "The 3 older mails too" })).not.toBeChecked();
    expect(mocks.makeMoveRule).not.toHaveBeenCalled();
    expect(mocks.moveMail).not.toHaveBeenCalled();
  });

  it("Yes with future only makes the rule and moves no older mail", async () => {
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Yes, do that" }));
    expect(await screen.findByText(`Future mail from ${SENDER} goes to Admin.`)).toBeInTheDocument();
    expect(mocks.makeMoveRule).toHaveBeenCalledWith(expect.anything(), 7, "sender");
    expect(mocks.moveMail).not.toHaveBeenCalled();
    expect(screen.queryByText(/Do the same/)).toBeNull();
  });

  it("moves only the ticked older mail, and only on Move", async () => {
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("checkbox", { name: "The 3 older mails too" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, do that" }));
    expect(
      await screen.findByText("2 of them leave your inbox for the folder Admin/School."),
    ).toBeInTheDocument();
    expect(mocks.moveMail).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("checkbox", { name: /Newsletter 3/ }));
    expect(
      screen.getByText("They leave your inbox for the folder Admin/School."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Move 2 mails" }));

    expect(mocks.moveMail).toHaveBeenCalledWith(expect.anything(), ["old-1", "old-2"], "admin", 7);
    expect(await screen.findByText("Moved 2 more mails to Admin.")).toBeInTheDocument();

    // One Undo for both steps.
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await screen.findByText("Undone.");
    expect(mocks.undoStep.mock.calls.map((c) => c[1])).toEqual([8, 7]);
    expect(screen.queryByText("Moved 2 more mails to Admin.")).toBeNull();
  });

  it("leaves future mail alone when its box is unticked", async () => {
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("checkbox", { name: "Future mail" }));
    expect(screen.getByRole("button", { name: "Yes, do that" })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "The 3 older mails too" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, do that" }));
    await userEvent.click(screen.getByRole("button", { name: "Move 3 mails" }));
    await waitFor(() => expect(mocks.moveMail).toHaveBeenCalled());
    expect(mocks.makeMoveRule).not.toHaveBeenCalled();
  });

  it("Show them keeps the question about future mail open", async () => {
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    expect(mocks.moveMail).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Not now" }));
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    await userEvent.click(screen.getByRole("button", { name: "Move 3 mails" }));
    await question();
    expect(mocks.makeMoveRule).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Show them" })).toBeNull();
  });

  it("switches between the address and the company", async () => {
    mocks.getMailLike.mockImplementation(async (_c, _id, by) =>
      by === "domain" ? { ...LIKE, mails: [mail(1, false)], more: true, checked: false } : LIKE,
    );
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: `Change: everyone at ${DOMAIN}` }));
    expect(
      await screen.findByText(`Do the same with other mail from everyone at ${DOMAIN}?`),
    ).toBeInTheDocument();
    expect(mocks.getMailLike).toHaveBeenLastCalledWith(expect.anything(), 7, "domain");
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    expect(screen.getByText("Showing the newest 1.")).toBeInTheDocument();
    expect(screen.getByText(/couldn't reach your mailbox/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Not now" }));
    await userEvent.click(screen.getByRole("button", { name: `Change: only ${SENDER}` }));
    await question();
  });

  it("offers nothing for several senders, or for a move sent in parts", async () => {
    mocks.getMailLike.mockResolvedValue({ ...LIKE, sender: "", mails: [] });
    renderOffer({ moved: 5 });
    expect(screen.getByText("Moved 5 mails to Admin.")).toBeInTheDocument();
    await waitFor(() => expect(mocks.getMailLike).toHaveBeenCalled());
    expect(screen.queryByText(/Do the same/)).toBeNull();

    mocks.getMailLike.mockClear();
    renderOffer({ moved: 450, offer: false, steps: [1, 2, 3] });
    expect(screen.getByText("Moved 450 mails to Admin.")).toBeInTheDocument();
    expect(mocks.getMailLike).not.toHaveBeenCalled();
  });

  it("Only this mail drops the question and keeps Undo", async () => {
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Only this mail" }));
    expect(screen.queryByText(/Do the same/)).toBeNull();
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
    expect(mocks.makeMoveRule).not.toHaveBeenCalled();
  });

  it("after Undo asks about the rule behind it, and switches it off", async () => {
    mocks.undoStep.mockResolvedValue({
      undone: 1,
      kept: 1,
      rules: [
        { rule_id: "moved_1", priority: -20, match: { sender: [SENDER] }, category: "admin", enabled: true },
      ],
    });
    mocks.switchRule.mockResolvedValue({ rules: [] });
    renderOffer();
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(
      await screen.findByText(`You also have this rule: from ${SENDER}, goes to Admin. Switch it off?`),
    ).toBeInTheDocument();
    expect(screen.getByText("1 mail was moved again since and stays where it is.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Switch it off" }));
    expect(mocks.switchRule).toHaveBeenCalledWith(expect.anything(), "moved_1", false);
    expect(
      await screen.findByText(`The rule is switched off: from ${SENDER}, goes to Admin.`),
    ).toBeInTheDocument();
  });

  it("says why a rule couldn't be made", async () => {
    mocks.makeMoveRule.mockRejectedValue(new ApiError(422, "x", "too_many_rules"));
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Yes, do that" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "You have too many rules. Delete some under Settings, Email, then try again.",
    );
  });

  it("takes the line about future mail away once the move is undone", async () => {
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Yes, do that" }));
    const future = `Future mail from ${SENDER} goes to Admin.`;
    await screen.findByText(future);
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await screen.findByText("Undone.");
    expect(screen.queryByText(future)).toBeNull();
  });

  it("holds Undo, Only this mail and Change while the rule is being made", async () => {
    mocks.makeMoveRule.mockReturnValue(new Promise(() => {}));
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Yes, do that" }));
    for (const name of ["Undo", "Only this mail", `Change: everyone at ${DOMAIN}`]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
  });

  it("holds Undo while older mail is being moved", async () => {
    mocks.moveMail.mockReturnValue(new Promise(() => {}));
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    await userEvent.click(screen.getByRole("button", { name: "Move 3 mails" }));
    expect(screen.getByRole("button", { name: "Undo" })).toBeDisabled();
  });

  it("doesn't offer mail again that it has just moved, and says what was skipped", async () => {
    mocks.moveMail.mockResolvedValue({ steps: [8], moved: 2, skipped: ["old-3"] });
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: "Show them" }));
    mocks.getMailLike.mockResolvedValue({ ...LIKE, mails: [] });
    await userEvent.click(screen.getByRole("button", { name: "Move 3 mails" }));
    expect(
      await screen.findByText("Moved 2 more mails to Admin. 1 mail couldn't be moved."),
    ).toBeInTheDocument();
    await waitFor(() => expect(mocks.getMailLike).toHaveBeenCalledTimes(2));
    await userEvent.click(screen.getByRole("button", { name: `Change: everyone at ${DOMAIN}` }));
    await userEvent.click(
      await screen.findByRole("button", { name: `Change: only ${SENDER}` }),
    );
    await question();
    expect(screen.queryByRole("button", { name: "Show them" })).toBeNull();
  });

  it("says when nothing was undone, and why", async () => {
    mocks.undoStep.mockResolvedValue({ undone: 0, kept: 1, rules: [] });
    renderOffer();
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText("Nothing was undone.")).toBeInTheDocument();
    expect(screen.getByText("1 mail was moved again since and stays where it is.")).toBeInTheDocument();
    expect(screen.queryByText("Undone.")).toBeNull();
  });

  it("says when the move had been undone elsewhere", async () => {
    mocks.undoStep.mockRejectedValue(new ApiError(409, "x", "already_undone"));
    renderOffer();
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(await screen.findByText("This was already undone.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says when the company can't be looked up, and goes back", async () => {
    mocks.getMailLike.mockImplementation(async (_c, _id, by) => {
      if (by === "domain") throw new Error("down");
      return LIKE;
    });
    renderOffer();
    await question();
    await userEvent.click(screen.getByRole("button", { name: `Change: everyone at ${DOMAIN}` }));
    expect(await screen.findByText("Couldn't look for more mail.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Back" }));
    await question();
  });
});
