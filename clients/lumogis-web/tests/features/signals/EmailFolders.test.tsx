// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-1146 — folder questions, changing a folder, the old folders, and the
// question on the clean-up card.
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { AuthProvider } from "../../../src/auth/AuthProvider";
import { EmailCleanupPass } from "../../../src/features/signals/EmailCleanupPass";
import { EmailFolders } from "../../../src/features/signals/EmailFolders";
import { jsonResponse } from "../../helpers/jsonResponse";
import { seedSignedInDevice } from "../../helpers/signedInDevice";

const cat = (slug: string, label: string, parent = "") => ({
  slug,
  label,
  parent,
  enabled: true,
  is_custom: false,
  is_protected: false,
  sort: 0,
  hint: "",
});
const TAX = {
  categories: [cat("admin", "Admin"), cat("updates", "Updates"), cat("school", "School", "admin")],
};
const FOLDERS = [
  { slug: "school", path: "Admin/School", status: "ask" },
  { slug: "updates", path: "Updates", status: "refused" },
  { slug: "admin", path: "Admin", status: "made" },
];

interface Api {
  puts: { url: string; body: unknown }[];
  moves: number;
  /** What the mailbox has now; a test changes these to stand for a mail check. */
  moving: boolean;
  folders: unknown[];
  fetchImpl: typeof fetch;
}

function fakeApi(opts: { folders?: unknown[]; oldMails?: number; job?: unknown } = {}): Api {
  const api: Api = {
    puts: [],
    moves: 0,
    moving: false,
    folders: opts.folders ?? [],
    fetchImpl: vi.fn(async (input: RequestInfo, init?: RequestInit) => {
      const u = String(input);
      if (u.includes("/auth/me"))
        return jsonResponse(200, { id: "u1", email: "u@home.lan", role: "user" });
      if (u.includes("/email-taxonomy")) return jsonResponse(200, TAX);
      if (u.endsWith("/folders/available"))
        return jsonResponse(200, { folders: ["Archive", "Schule"] });
      if (u.endsWith("/folders/move-old")) {
        api.moves += 1;
        api.moving = true;
        return jsonResponse(202, { moving: true });
      }
      if (init?.method === "PUT") {
        api.puts.push({ url: u, body: JSON.parse(String(init.body)) });
        api.folders = api.folders.map((f) => ({ ...(f as object), status: "chosen" }));
        return jsonResponse(200, { slug: "school", path: "x", status: "chosen" });
      }
      if (u.endsWith("/folders")) return jsonResponse(200, { folders: api.folders });
      if (u.endsWith("/organize")) {
        return jsonResponse(200, {
          organize_label: false,
          organize_label_categories: null,
          organize_folder: false,
          organize_folder_categories: [],
          old_folder_mails: opts.oldMails ?? 0,
          old_folder_moving: api.moving,
        });
      }
      if (u.endsWith("/cleanup")) return jsonResponse(200, { job: opts.job ?? null });
      return jsonResponse(404, {});
    }) as unknown as typeof fetch,
  };
  return api;
}

/** Both parts, as under Organize my mailbox. */
const BOTH = (
  <>
    <EmailFolders sourceId="src-1" show="questions" />
    <EmailFolders sourceId="src-1" show="folders" />
  </>
);

function renderWith(api: Api, ui: ReactElement) {
  const store = new AccessTokenStore();
  const client = new ApiClient({ tokens: store, fetchImpl: api.fetchImpl });
  return render(
    <AuthProvider client={client} tokens={store} skipRefreshOnMount>
      {ui}
    </AuthProvider>,
  );
}

describe("EmailFolders", () => {
  beforeEach(() => {
    seedSignedInDevice("u1");
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("asks about a folder that is there, and Use it answers", async () => {
    const api = fakeApi({ folders: FOLDERS });
    renderWith(api, BOTH);
    expect(
      await screen.findByText("Your mailbox already has a folder Admin/School. Use it?"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Your mailbox did not accept a folder called Updates."),
    ).toBeInTheDocument();
    // Only the one that exists can be used as it is.
    expect(screen.getAllByRole("button", { name: "Use it" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Use it" }));
    await waitFor(() =>
      expect(api.puts).toEqual([
        {
          url: expect.stringContaining("/me/email-sources/src-1/folders/school"),
          body: { path: "Admin/School", existing: true },
        },
      ]),
    );
  });

  it("changes a folder to a typed name or one from the mailbox", async () => {
    const api = fakeApi({ folders: FOLDERS });
    renderWith(api, BOTH);
    await userEvent.click(await screen.findByRole("button", { name: "Change folder for Admin" }));
    fireEvent.change(screen.getByLabelText("New folder for Admin"), {
      target: { value: "Office" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Make this folder" }));
    await waitFor(() => expect(api.puts[0]?.body).toEqual({ path: "Office", existing: false }));

    await userEvent.click(await screen.findByRole("button", { name: "Change folder for Admin" }));
    await userEvent.click(
      screen.getByRole("combobox", { name: "A folder from your mailbox for Admin" }),
    );
    await userEvent.click(await screen.findByRole("option", { name: "Archive" }));
    await userEvent.click(screen.getByRole("button", { name: "Use this folder" }));
    await waitFor(() => expect(api.puts[1]?.body).toEqual({ path: "Archive", existing: true }));
  });

  it("offers to move mail out of the old folders", async () => {
    const api = fakeApi({ oldMails: 312 });
    renderWith(api, BOTH);
    expect(
      await screen.findByText("312 mails are still in the old Lumogis folders."),
    ).toBeInTheDocument();
    expect(screen.getByText(/paperless or another program/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Move them to the new ones" }));
    expect(await screen.findByText(/Lumogis is moving your mail/)).toBeInTheDocument();
    expect(api.moves).toBe(1);
  });

  /** Press Move, then let the next mail check end the move with these folders. */
  async function moveThatEnds(folders: unknown[]): Promise<void> {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const api = fakeApi({ oldMails: 3 });
    renderWith(api, BOTH);
    fireEvent.click(await screen.findByRole("button", { name: "Move them to the new ones" }));
    await screen.findByText(/Lumogis is moving your mail/);
    api.moving = false;
    api.folders = folders;
    await vi.advanceTimersByTimeAsync(15000);
  }

  it("says mail could not be found after a move that left some behind", async () => {
    await moveThatEnds([]);
    expect(
      await screen.findByText("3 mails could not be found, you may have moved them yourself."),
    ).toBeInTheDocument();
  });

  it("does not say mail could not be found once a question about it is answered", async () => {
    await moveThatEnds([FOLDERS[0]]);
    await screen.findByText(/3 mails were not moved/);
    fireEvent.click(screen.getByRole("button", { name: "Use it" }));
    expect(
      await screen.findByText("3 mails are still in the old Lumogis folders."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/could not be found/)).toBeNull();
  });

  it("shows each folder under its category or label", async () => {
    renderWith(fakeApi({ folders: FOLDERS }), BOTH);
    expect(await screen.findByText("Folder: Admin")).toHaveClass("text-muted-foreground");
    expect(screen.queryByText("Admin: Admin")).toBeNull();
  });

  it("shows the question on a clean-up that waits for it", async () => {
    const job = {
      job_id: "job-1",
      state: "executing",
      kind: "window",
      progress: 1,
      folders_waiting: 1,
    };
    renderWith(
      fakeApi({ folders: FOLDERS, job }),
      <EmailCleanupPass sourceId="src-1" labelVisible />,
    );
    expect(
      await screen.findByText("Your mailbox already has a folder Admin/School. Use it?"),
    ).toBeInTheDocument();
    // The questions only; the list of folders is under Organize my mailbox.
    expect(screen.queryByRole("button", { name: /^Change folder/ })).toBeNull();
  });
});
