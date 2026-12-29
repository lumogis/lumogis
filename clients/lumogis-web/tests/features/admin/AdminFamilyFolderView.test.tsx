// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-893: the Family folder page. The fake server answers as the routes do; what the
// page sends is what these tests check, because the server saves what it is told.

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../../src/api/client";
import type {
  FamilyFolderPreview,
  FamilyFolderSettings,
  FamilyFolderState,
  OnlyMeFolder,
} from "../../../src/api/familyFolder";
import { AdminFamilyFolderView } from "../../../src/features/admin/AdminFamilyFolderView";

type Sub = [name: string, files: number];

function mark(path: string, over: Partial<OnlyMeFolder> = {}): OnlyMeFolder {
  return {
    path,
    mine: true,
    owner_label: "Anna",
    owner_exists: true,
    exists: true,
    replaced: false,
    ...over,
  };
}

function setting(
  over: Partial<FamilyFolderSettings> = {},
  state: FamilyFolderState = "ok",
): FamilyFolderSettings {
  return {
    mode: "family",
    choice_pending: false,
    path: "/data/Family",
    owner: { user_id: "anna", label: "Anna", exists: true },
    only_me: [],
    candidates: ["/data"],
    status: {
      watching: "event",
      state,
      last_checked_at: "2026-12-25T10:00:00Z",
      held_removals: state === "removals_held" ? 12 : 0,
      documents: 5,
      shared_documents: 4,
    },
    ...over,
  };
}

const UNDECIDED = setting(
  { mode: "undecided", choice_pending: true, path: null, owner: null },
  "undecided",
);

const server = vi.hoisted(() => ({
  settings: null as unknown,
  folders: {} as Record<string, unknown>,
  familyWith: ["Ben", "Cleo"] as string[] | null,
  puts: [] as Array<Record<string, unknown>>,
  posts: [] as Array<[string, unknown]>,
  put: null as null | (() => unknown),
  loadFails: false,
}));

const client = vi.hoisted(() => ({
  getJson: async (address: string) => {
    const url = new URL(address, "http://x");
    if (url.pathname === "/api/v1/me/shell") return { family_with: server.familyWith };
    if (url.pathname === "/api/v1/admin/family-folder") {
      if (server.loadFails) throw new Error("down");
      return structuredClone(server.settings);
    }
    const found = server.folders[url.searchParams.get("path")!];
    if (found instanceof Error) throw found;
    if (!found) throw new Error(`unexpected: ${address}`);
    return found;
  },
  putJson: async (_path: string, body: Record<string, unknown>) => {
    server.puts.push(body);
    return server.put ? server.put() : structuredClone(server.settings);
  },
  postJson: async (path: string, body: unknown) => {
    server.posts.push([path, body]);
    return {};
  },
}));

const session = vi.hoisted(() => ({ id: "anna" }));
vi.mock("../../../src/auth/AuthProvider", () => ({
  useAuth: () => ({ client, user: { id: session.id, role: "admin" } }),
}));

function folder(
  path: string,
  subs: Sub[] = [],
  over: Partial<FamilyFolderPreview> = {},
): FamilyFolderPreview {
  return {
    path,
    files: 10,
    becomes_visible: 8,
    duplicates: 0,
    subfolders: subs.map(([name, files]) => ({ name, files })),
    truncated: false,
    ...over,
  };
}

function show(
  settings: FamilyFolderSettings,
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  server.settings = settings;
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AdminFamilyFolderView />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

type User = ReturnType<typeof userEvent.setup>;

const press = async (user: User, name: string | RegExp) =>
  user.click(await screen.findByRole("button", { name }));
const answer = async (user: User, name: string) =>
  user.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name }));
const tick = async (user: User, name: string) =>
  user.click(await screen.findByRole("checkbox", { name: `Only me: ${name}` }));
const dialogText = async () => (await screen.findByRole("alertdialog")).textContent!;

beforeEach(() => {
  server.puts.length = 0;
  server.posts.length = 0;
  server.put = null;
  server.loadFails = false;
  server.familyWith = ["Ben", "Cleo"];
  session.id = "anna";
  server.folders = {
    "/data": folder("/data", [
      ["Family", 6],
      ["Empty", 0],
      ["Taxes", 2],
    ]),
    "/data/Family": folder("/data/Family", [
      ["Diary", 2],
      ["Photos", 3],
    ]),
    "/data/Family/Photos": folder("/data/Family/Photos", [["2024", 1]], {
      files: 3,
      becomes_visible: 3,
    }),
    "/data/Empty": folder("/data/Empty", [], { files: 0, becomes_visible: 0 }),
  };
});

describe("Family folder page: what it says", () => {
  const BACKUP = "The family folder is not in the Lumogis backup.";

  it.each([
    ["ok", "Family folder is on."],
    ["scanning", "Lumogis is reading the folder. New documents appear bit by bit."],
    ["off", "On, but Lumogis isn't watching for changes."],
    ["folder_empty", "No files Lumogis can read yet."],
    ["folder_missing", "Lumogis can't find the files."],
    ["only_me_missing", "A folder kept to one person was renamed or moved, so new files wait."],
    ["removals_held", "until you decide. If a disk is not connected, connect it first."],
    ["owner_missing", "The account that looked after the library is gone"],
  ] as const)("state %s", async (state, sentence) => {
    show(setting({}, state));
    expect(await screen.findByTestId("family-folder-state")).toHaveTextContent(sentence);
    expect(screen.getByText(BACKUP)).toBeTruthy();
    expect(screen.getByText("4 documents in Family.")).toBeTruthy();
  });

  it.each([
    ["ok", "The library folder is private."],
    ["scanning", "The library folder is private. Lumogis is checking it."],
    ["folder_empty", "The library folder is private."],
  ] as const)("private and %s", async (state, sentence) => {
    show(setting({ mode: "private" }, state));
    expect((await screen.findByTestId("family-folder-state")).textContent).toBe(sentence);
    expect(screen.getByText(BACKUP)).toBeTruthy();
  });

  it("undecided: no status, both choices, and the backup note", async () => {
    show(UNDECIDED);
    expect(await screen.findByText("No folder chosen")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Choose folder" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep it private" })).toBeTruthy();
    expect(screen.queryByTestId("family-folder-state")).toBeNull();
    expect(screen.getByText(BACKUP)).toBeTruthy();
  });

  it("keeps the backup note when loading fails", async () => {
    server.loadFails = true;
    show(UNDECIDED);
    expect(await screen.findByText("Lumogis couldn't load the family folder.")).toBeTruthy();
    expect(screen.getByText(BACKUP)).toBeTruthy();
  });
});

describe("Family folder page: the picker", () => {
  it("opens folders, goes up, names who gains, and takes an empty folder", async () => {
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    expect(screen.getByTestId("picker-place")).toHaveFocus();
    expect(await screen.findByTestId("picker-preview")).toHaveTextContent(
      "10 files. 8 more files become visible to Ben and Cleo, less those you mark Only me.",
    );
    await press(user, "Open Empty");
    expect(screen.getByTestId("picker-place")).toHaveFocus();
    await waitFor(() =>
      expect(screen.getByTestId("picker-preview")).toHaveTextContent(
        "No files Lumogis can read here.",
      ),
    );
    expect(screen.getByTestId("picker-place")).toHaveFocus();
    await press(user, "Up");
    expect(screen.getByTestId("picker-place").textContent).toBe("Library folder");
    expect(screen.getByTestId("picker-place")).toHaveFocus();
    await press(user, "Open Empty");
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    await waitFor(() =>
      expect(server.puts).toEqual([{ mode: "family", path: "/data/Empty", only_me: [] }]),
    );
  });

  it("says when nobody else sees Family, when counting stopped and about duplicates", async () => {
    server.familyWith = [];
    server.folders["/data"] = folder("/data", [["Taxes", 2]], { truncated: true, duplicates: 2 });
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    expect(await screen.findByTestId("picker-preview")).toHaveTextContent(
      "More than 10 files. Nobody else can see Family at the moment.",
    );
    expect(screen.getByText(/2 documents that other members added/)).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: "Only me: Taxes" })).toBeTruthy();
    expect(screen.queryByText("2 files")).toBeNull();
  });

  it("does not say that nobody else sees Family when the names are unknown", async () => {
    server.familyWith = null;
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    expect(await screen.findByTestId("picker-preview")).toHaveTextContent("visible to the family");
    await press(user, "Share this folder");
    const question = await screen.findByRole("alertdialog");
    expect(question).toHaveTextContent("Everyone who can see Family");
    expect(question).not.toHaveTextContent("Nobody else");
  });

  it("cannot save while the folder cannot be looked into, and Up still works", async () => {
    server.folders["/data/Family"] = new ApiError(
      422,
      JSON.stringify({
        detail: { error: "invalid_folder", message: "Lumogis cannot see this folder." },
      }),
    );
    const user = show(setting({}, "folder_missing"));
    await press(user, "Change folder");
    expect(await screen.findByText("Lumogis cannot see this folder.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Share this folder" })).toBeDisabled();
    await press(user, "Up");
    expect(await screen.findByTestId("picker-preview")).toBeTruthy();
  });

  it("first save sends both marks relative to the folder, listing none twice", async () => {
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    await press(user, "Open Family");
    await tick(user, "Diary");
    await tick(user, "Photos");
    expect(screen.queryByTestId("picker-own-marks")).toBeNull();
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    await waitFor(() =>
      expect(server.puts).toEqual([
        { mode: "family", path: "/data/Family", only_me: ["Diary", "Photos"] },
      ]),
    );
  });

  it("a change of folder keeps old marks as full paths and never sends others'", async () => {
    const before = setting({
      only_me: [mark("Diary"), mark("Secret", { mine: false, owner_label: "Ben" })],
    });
    const user = show(before);
    await press(user, "Change folder");
    expect(await screen.findByTestId("picker-other-marks")).toHaveTextContent(
      "Family / Secret: kept by Ben.",
    );
    await press(user, "Up");
    await tick(user, "Taxes");
    await press(user, "Share this folder");
    expect(await dialogText()).not.toContain("leave Family");
    await answer(user, "Share this folder");
    await waitFor(() =>
      expect(server.puts).toEqual([
        { mode: "family", path: "/data", only_me: ["/data/Family/Diary", "Taxes"] },
      ]),
    );
  });

  it("says that the old folder's documents leave Family", async () => {
    const user = show(setting());
    await press(user, "Change folder");
    await press(user, "Up");
    await press(user, "Open Empty");
    await press(user, "Share this folder");
    const text = await dialogText();
    expect(text).toContain("Documents outside this folder leave Family, except those shared by hand.");
    expect(text).not.toContain("can't find the old folder");
  });

  it("warns before the folder is changed while its disk is off", async () => {
    const user = show(setting({}, "folder_missing"));
    await press(user, "Change folder");
    await press(user, "Up");
    await press(user, "Open Empty");
    await press(user, "Share this folder");
    expect(await dialogText()).toContain("If only its disk is off, connect it first");
  });

  it("keeps a tick made in a subfolder after going up", async () => {
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    await press(user, "Open Family");
    await press(user, "Open Photos");
    await tick(user, "2024");
    await press(user, "Up");
    expect(screen.getByTestId("picker-own-marks")).toHaveTextContent("Family / Photos / 2024");
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    await waitFor(() => expect(server.puts[0]!.only_me).toEqual(["Photos/2024"]));
  });

  it("does not send a new mark outside the folder being shared, and says so", async () => {
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    await tick(user, "Taxes");
    await press(user, "Open Family");
    expect(await screen.findByText("Not in the folder you are sharing")).toBeTruthy();
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    await waitFor(() =>
      expect(server.puts).toEqual([{ mode: "family", path: "/data/Family", only_me: [] }]),
    );
  });

  it.each([
    [true, false],
    [false, true],
  ])("asks before a stored mark is taken away (there: %s)", async (exists, longer) => {
    const user = show(setting({ only_me: [mark("Diary", { exists })] }));
    await press(user, "Change folder");
    await tick(user, "Diary");
    const text = await dialogText();
    expect(text).toContain("Files in it are shared with the family.");
    expect(text.includes("mark it under its new name first")).toBe(longer);
    await answer(user, "Cancel");
    expect(screen.getByRole("checkbox", { name: "Only me: Diary" })).toBeChecked();
    await tick(user, "Diary");
    await answer(user, "Remove the mark");
    expect(screen.getByRole("checkbox", { name: "Only me: Diary" })).not.toBeChecked();
    expect(screen.getByTestId("picker-preview")).toHaveTextContent(
      "Also the files in Family / Diary, which you no longer keep to yourself.",
    );
    expect(server.puts).toEqual([]);
  });

  it("says that a mark's files get shared when sharing starts again", async () => {
    const user = show(setting({ mode: "private", only_me: [mark("Diary")] }));
    await press(user, "Change folder");
    await tick(user, "Diary");
    expect(await dialogText()).toContain("Files in it are shared with the family.");
  });

  it("names the open folder, not the whole marked folder above it", async () => {
    server.folders["/data/Family/Photos/2024"] = folder("/data/Family/Photos/2024", [], {
      files: 1,
      becomes_visible: 0,
    });
    const user = show(setting({ mode: "private", only_me: [mark("Photos")] }));
    await press(user, "Change folder");
    await press(user, "Open Photos");
    await press(user, "Open 2024");
    await press(user, "Remove Family / Photos");
    await answer(user, "Remove the mark");
    expect(screen.getByTestId("picker-preview")).toHaveTextContent(
      "Also visible to Ben and Cleo: the files in Family / Photos / 2024, which you no longer keep to yourself.",
    );
  });

  it("a new mark that will not be saved hides nothing", async () => {
    const user = show(
      setting({ mode: "private", path: "/data", only_me: [mark("Family/Diary")] }),
    );
    await press(user, "Change folder");
    await tick(user, "Family");
    await press(user, "Remove Family / Diary");
    await answer(user, "Remove the mark");
    await press(user, "Open Family");
    expect(await screen.findByText("Not in the folder you are sharing")).toBeTruthy();
    expect(screen.getByTestId("picker-preview")).toHaveTextContent("the files in Family / Diary");
  });

  it("does not call a new mark misplaced while marking only", async () => {
    const user = show(
      setting({ only_me: [mark("Old", { exists: false })] }, "only_me_missing"),
    );
    await press(user, /renamed folder/);
    await tick(user, "Diary");
    await press(user, "Open Photos");
    expect(await screen.findByRole("checkbox", { name: "Only me: 2024" })).toBeTruthy();
    expect(screen.getByTestId("picker-own-marks")).toHaveTextContent("Family / Diary");
    expect(screen.queryByText("Not in the folder you are sharing")).toBeNull();
  });

  it.each([
    ["marks", { only_me: [mark("Diary"), mark("Photos")] }],
    ["folder", { path: "/data/Other", only_me: [mark("Diary")] }],
    ["mode", { mode: "private" as const, only_me: [mark("Diary")] }],
  ])("saves nothing when the %s changed in the meantime", async (_what, change) => {
    const user = show(setting({ only_me: [mark("Diary")] }));
    await press(user, "Change folder");
    await screen.findByTestId("picker-preview");
    server.settings = setting(change);
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    expect(
      await screen.findByText("Someone changed this in the meantime. Look at it again."),
    ).toBeTruthy();
    expect(server.puts).toEqual([]);
    expect(screen.queryByTestId("family-folder-picker")).toBeNull();
    expect(screen.getByTestId("family-folder-path")).toHaveTextContent(
      (server.settings as FamilyFolderSettings).path!.replace("/data/", "Library folder / "),
    );
  });

  it("compares with what the picker opened on, also after the page read the setting again", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const user = show(setting(), qc);
    await press(user, "Change folder");
    await screen.findByTestId("picker-preview");
    // Another tab marks a folder, and this page reads the setting again meanwhile.
    server.settings = setting({ only_me: [mark("Diary")] });
    await act(() => qc.refetchQueries({ queryKey: ["admin", "family-folder"] }));
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    expect(
      await screen.findByText("Someone changed this in the meantime. Look at it again."),
    ).toBeTruthy();
    expect(server.puts).toEqual([]);
  });

  it("warns when the save left copies behind, closes and reads again", async () => {
    server.put = () => {
      server.settings = setting({ path: "/data/Empty" });
      throw new ApiError(
        503,
        JSON.stringify({ detail: { error: "family_leave_incomplete", remaining: 2 } }),
      );
    };
    const user = show(setting());
    await press(user, "Change folder");
    await press(user, "Up");
    await press(user, "Open Empty");
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    expect(
      await screen.findByText(
        "Saved, but 2 documents can still be found in Family. Lumogis keeps trying.",
      ),
    ).toBeTruthy();
    expect(screen.queryByTestId("family-folder-picker")).toBeNull();
    await waitFor(() =>
      expect(screen.getByTestId("family-folder-path")).toHaveTextContent("Library folder / Empty"),
    );
  });

  it("stays open with its choice when the folder is refused", async () => {
    server.put = () => {
      throw new ApiError(
        422,
        JSON.stringify({ detail: { error: "invalid_folder", message: "Choose another folder." } }),
      );
    };
    const user = show(setting());
    await press(user, "Change folder");
    await tick(user, "Diary");
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    expect(await screen.findByText("Choose another folder.")).toBeTruthy();
    expect(screen.getByRole("checkbox", { name: "Only me: Diary" })).toBeChecked();
  });
});

describe("Family folder page: actions outside the picker", () => {
  const replaced = [
    mark("Diary", { exists: false, replaced: true }),
    mark("Notes", { exists: false, replaced: true }),
    mark("Taxes"),
  ];

  it.each(["private", "family"] as const)(
    "removing a mark keeps mode %s and sends no path",
    async (mode) => {
      const user = show(setting({ mode, only_me: [mark("Diary"), mark("Taxes")] }));
      await press(user, "Remove Family / Diary");
      await answer(user, "Cancel");
      expect(server.puts).toEqual([]);
      await press(user, "Remove Family / Diary");
      await answer(user, "Remove the mark");
      await waitFor(() => expect(server.puts).toEqual([{ mode, only_me: ["/data/Family/Taxes"] }]));
    },
  );

  it("takes replaced folders only after a question that names them all", async () => {
    const user = show(setting({ mode: "private", only_me: replaced }, "only_me_missing"));
    await user.click((await screen.findAllByRole("button", { name: "Yes, use it" }))[0]!);
    const text = await dialogText();
    expect(text).toContain("Family / Diary and Family / Notes");
    expect(text).toContain("cancel and mark that one first");
    expect(text).not.toContain("are shared");
    expect(server.puts).toEqual([]);
    await answer(user, "Cancel");
    expect(server.puts).toEqual([]);
    await user.click(screen.getAllByRole("button", { name: "Yes, use it" })[0]!);
    await answer(user, "Yes, use it");
    await waitFor(() =>
      expect(server.puts).toEqual([
        {
          mode: "private",
          only_me: ["/data/Family/Diary", "/data/Family/Notes", "/data/Family/Taxes"],
          accept_replaced: true,
        },
      ]),
    );
  });

  it("a save from the picker never accepts replaced or forgets orphaned marks", async () => {
    const orphan = mark("Old", { mine: false, owner_exists: false });
    const user = show(setting({ only_me: [...replaced, orphan] }, "only_me_missing"));
    await press(user, "Change folder");
    await press(user, "Share this folder");
    await answer(user, "Share this folder");
    await waitFor(() => expect(server.puts).toHaveLength(1));
    expect(server.puts[0]).not.toHaveProperty("accept_replaced");
    expect(server.puts[0]).not.toHaveProperty("drop_orphaned");
  });

  it("forgets orphaned marks only after a question", async () => {
    const orphan = mark("Old", { mine: false, owner_exists: false });
    const user = show(setting({ mode: "private", only_me: [orphan] }));
    expect(await screen.findByTestId("only-me-mark")).toHaveTextContent(
      "Kept to an account that no longer exists.",
    );
    await press(user, "Forget these folders");
    const text = await dialogText();
    expect(text).toContain("Family / Old");
    expect(text).not.toContain("are shared");
    await answer(user, "Cancel");
    expect(server.puts).toEqual([]);
    await press(user, "Forget these folders");
    await answer(user, "Forget these folders");
    await waitFor(() => expect(server.puts).toEqual([{ mode: "private", drop_orphaned: true }]));
  });

  it("stops sharing and keeps the folder private only after a question", async () => {
    const user = show(setting());
    await press(user, "Stop sharing the folder");
    expect(await dialogText()).toContain(
      "leave Family at once, except those shared by hand. They all stay in the Library of Anna.",
    );
    await answer(user, "Cancel");
    expect(server.puts).toEqual([]);
    await press(user, "Stop sharing the folder");
    await answer(user, "Stop sharing");
    await waitFor(() => expect(server.puts).toEqual([{ mode: "private" }]));
  });

  it("keeps the library folder private from undecided", async () => {
    const user = show(UNDECIDED);
    await press(user, "Keep it private");
    expect(server.puts).toEqual([]);
    await answer(user, "Keep it private");
    await waitFor(() => expect(server.puts).toEqual([{ mode: "private" }]));
  });

  it("lets the family see orphaned folders when Family is on", async () => {
    const orphan = mark("Old", { mine: false, owner_exists: false });
    const user = show(setting({ only_me: [orphan] }));
    await press(user, "Let the family see these folders");
    expect(await dialogText()).toContain("Their files are shared then.");
  });

  it.each([
    ["anna", "Nothing changes for others while the folder isn't shared."],
    ["dora", "The library's owner, Anna, gets its documents instead of you."],
  ])("does not say shared for a mark outside the family folder (%s)", async (id, sentence) => {
    session.id = id;
    const user = show(setting({ only_me: [mark("/data/Other")] }));
    await press(user, "Remove Other");
    const text = await dialogText();
    expect(text).toContain(sentence);
    expect(text).not.toContain("are shared");
  });

  it.each(["private", "family"] as const)(
    "choosing the renamed folder keeps mode %s, sends no path and says Save",
    async (mode) => {
      const gone = mark("Old", { exists: false });
      const user = show(setting({ mode, only_me: [gone] }, "only_me_missing"));
      await press(user, "Choose the renamed folder");
      await tick(user, "Diary");
      expect(screen.getByTestId("picker-preview").textContent).toBe("10 files.");
      expect(screen.queryByRole("button", { name: "Share this folder" })).toBeNull();
      // A folder outside the family folder cannot be marked without choosing another one.
      await press(user, "Up");
      expect(await screen.findByRole("button", { name: "Open Taxes" })).toBeTruthy();
      expect(screen.queryByRole("checkbox", { name: "Only me: Taxes" })).toBeNull();
      await press(user, "Save");
      await waitFor(() =>
        expect(server.puts).toEqual([{ mode, only_me: ["/data/Family/Old", "Diary"] }]),
      );
    },
  );

  it("names your broken folders in the status and puts their buttons under it", async () => {
    show(
      setting(
        { only_me: [mark("Diary", { exists: false, replaced: true }), mark("Taxes")] },
        "only_me_missing",
      ),
    );
    const status = await screen.findByTestId("family-folder-state");
    expect(status.textContent).toBe("Family / Diary was renamed or moved, so new files wait.");
    const under = screen.getByTestId("only-me-broken");
    expect(within(under).getByRole("button", { name: "Yes, use it" })).toBeTruthy();
    const folderPath = screen.getByTestId("family-folder-path");
    expect(under.compareDocumentPosition(folderPath)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(screen.getByTestId("only-me-mark")).toHaveTextContent("Family / Taxes");
  });

  it("asks about the number read now, and again when it changed before the answer", async () => {
    const held = (n: number) => {
      const s = setting({}, "removals_held");
      return { ...s, status: { ...s.status, held_removals: n } };
    };
    const user = show(held(12));
    await screen.findByTestId("family-folder-state");
    server.settings = held(20);
    await press(user, "Remove the documents");
    const text = await dialogText();
    expect(text).toContain("Remove 20 documents from the Library?");
    expect(text).toContain("If a disk is not connected, connect it first and choose Check now.");
    server.settings = held(31);
    await answer(user, "Remove the documents");
    await waitFor(() =>
      expect(screen.getByRole("alertdialog").textContent).toContain("Remove 31 documents"),
    );
    expect(server.posts).toEqual([]);
    await answer(user, "Remove the documents");
    await waitFor(() => expect(server.posts).toEqual([["/ingest", { confirm_removals: true }]]));
  });

  it("says about the share: how many files, to whom, your folders, the whole folder", async () => {
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    await tick(user, "Taxes");
    await press(user, "Share this folder");
    const text = await dialogText();
    expect(text).toContain("10 files in this folder. Ben and Cleo will see them.");
    expect(text).toContain("Folders you marked Only me stay with you.");
    expect(text).toContain("This is the whole library folder.");
  });

  it("says neither for a subfolder without marks", async () => {
    const user = show(UNDECIDED);
    await press(user, "Choose folder");
    await press(user, "Open Family");
    await press(user, "Share this folder");
    const text = await dialogText();
    expect(text).not.toContain("Only me stay");
    expect(text).not.toContain("whole library folder");
  });

  it("shows the library folder by name, with its path once", async () => {
    show(setting({ path: "/data" }));
    expect((await screen.findByTestId("family-folder-path")).textContent).toBe("Library folder");
    expect(screen.getAllByText("/data")).toHaveLength(1);
  });

  it("checks now, and removes held documents only after a question", async () => {
    const user = show(setting({}, "removals_held"));
    await press(user, "Check now");
    await waitFor(() => expect(server.posts).toEqual([["/ingest", { confirm_removals: false }]]));
    await press(user, "Remove the documents");
    expect(server.posts).toHaveLength(1);
    await answer(user, "Remove the documents");
    await waitFor(() => expect(server.posts[1]).toEqual(["/ingest", { confirm_removals: true }]));
  });
});

describe("Family folder page: asking again", () => {
  afterEach(() => vi.useRealTimers());

  const fake = () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const reads = vi.spyOn(client, "getJson");
    const count = () =>
      reads.mock.calls.filter(([a]) => a === "/api/v1/admin/family-folder").length;
    const after = async (ms: number) => {
      const before = count();
      await act(() => vi.advanceTimersByTimeAsync(ms));
      return count() - before;
    };
    return { qc, after };
  };
  const checked = (at: string, state: FamilyFolderState = "ok") => {
    const s = setting({}, state);
    return { ...s, status: { ...s.status, last_checked_at: at } };
  };

  it("every 30 s while something waits, not when all is well", async () => {
    const { qc, after } = fake();
    show(setting({}, "scanning"), qc);
    await screen.findByTestId("family-folder-state");
    expect(await after(25_000)).toBe(0);
    expect(await after(10_000)).toBe(1);
    server.settings = setting({}, "ok");
    await after(30_000);
    expect(await after(120_000)).toBe(0);
  });

  it("every 5 s after Check now until a new check is done", async () => {
    const { qc, after } = fake();
    const user = show(setting(), qc);
    await press(user, "Check now");
    await waitFor(() => expect(server.posts).toHaveLength(1));
    expect(await after(11_000)).toBe(2);
    server.settings = checked("2026-12-25T11:00:00Z");
    await after(6_000);
    expect(await after(60_000)).toBe(0);
  });

  it("gives up on the 5 s after two minutes", async () => {
    const { qc, after } = fake();
    const user = show(setting(), qc);
    await press(user, "Check now");
    await waitFor(() => expect(server.posts).toHaveLength(1));
    await after(130_000);
    expect(await after(60_000)).toBe(0);
  });

  it("every 5 s after a save too", async () => {
    const { qc, after } = fake();
    const user = show(setting(), qc);
    await press(user, "Stop sharing the folder");
    await answer(user, "Stop sharing");
    await waitFor(() => expect(server.puts).toHaveLength(1));
    expect(await after(11_000)).toBe(2);
  });
});
