// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd

import { describe, expect, it } from "vitest";

import type { FamilyFolderPreview } from "../../../src/api/familyFolder";
import {
  folderName,
  onlyMeToSave,
  orphanedQuestion,
  previewSentence,
  relativeName,
  removeMarkQuestion,
  replacedQuestion,
  shareSentence,
} from "../../../src/features/admin/familyFolderCopy";

const preview: FamilyFolderPreview = {
  path: "/data",
  files: 10,
  becomes_visible: 8,
  duplicates: 0,
  subfolders: [],
  truncated: false,
};
const marking = { canMark: true, unmarked: [] as string[] };

describe("family folder words", () => {
  it("says who gains what", () => {
    expect(previewSentence(preview, ["Ben", "Cleo"], marking)).toBe(
      "10 files. 8 more files become visible to Ben and Cleo, less those you mark Only me.",
    );
    expect(
      previewSentence({ ...preview, files: 1, becomes_visible: 1 }, ["Ben"], {
        ...marking,
        canMark: false,
      }),
    ).toBe("1 file. 1 more file becomes visible to Ben.");
    expect(previewSentence(preview, ["Ben"], { canMark: true, unmarked: ["X", "Y"] })).toBe(
      "10 files. 8 more files become visible to Ben, less those you mark Only me. Also the files in X and Y, which you no longer keep to yourself.",
    );
    expect(
      previewSentence({ ...preview, becomes_visible: 0 }, ["Ben"], {
        canMark: true,
        unmarked: ["X"],
      }),
    ).toBe("10 files. Also visible to Ben: the files in X, which you no longer keep to yourself.");
    expect(previewSentence({ ...preview, truncated: true }, ["Ben"], marking)).toBe(
      "More than 10 files. More than 8 files become visible to Ben, less those you mark Only me.",
    );
    expect(previewSentence(preview, [], marking)).toBe(
      "10 files. Nobody else can see Family at the moment. People you invite will, unless you turn that off.",
    );
    expect(previewSentence({ ...preview, files: 0 }, ["Ben"], marking)).toBe(
      "No files Lumogis can read here.",
    );
  });

  it("says how many files the share question is about, and to whom", () => {
    expect(shareSentence(preview, ["Ben", "Cleo"])).toBe(
      "10 files in this folder. Ben and Cleo will see them.",
    );
    expect(shareSentence({ ...preview, files: 0 }, ["Ben"])).toBe(
      "No files Lumogis can read here. Ben will see the files you put here.",
    );
  });

  it("names folders below the library folder, and tells several apart", () => {
    expect(folderName("/data", ["/data"])).toBe("Library folder");
    expect(folderName("/data/Family/Old", ["/data"])).toBe("Library folder / Family / Old");
    expect(folderName("/nas", ["/data", "/nas"])).toBe("Library folder /nas");
    expect(folderName("/gone/x", ["/data"])).toBe("/gone/x");
    expect(relativeName("/data/Family/Old", ["/data"], null)).toBe("Family / Old");
    expect(relativeName("/data/A", ["/data", "/nas"], "/data/Family")).toBe("A");
    expect(relativeName("/nas/A", ["/data", "/nas"], "/data")).toBe("Library folder /nas / A");
  });

  const anna = { user_id: "anna", label: "Anna", exists: true };

  it.each([
    [true, "ben", "Files in it are shared with the family."],
    [false, "ben", "The library's owner, Anna, gets its documents instead of you."],
    [false, "anna", "Nothing changes for others while the folder isn't shared."],
  ])("says what removing a mark does (shared %s, I am %s)", (shared, myId, sentence) => {
    const text = removeMarkQuestion("Diary", {
      missing: true,
      shared,
      owner: anna,
      myId,
    }).description;
    expect(text).toContain(`Diary. ${sentence} If you renamed the folder`);
    expect(text.includes("its files are shared")).toBe(shared);
  });

  it("does not call files shared in the replaced and orphaned questions without sharing", () => {
    const own = { shared: false, owner: anna, myId: "anna" };
    expect(replacedQuestion(["Diary"], { ...own, shared: true })).toBe(
      "This counts for: Diary. If you renamed the old folder, cancel and mark that one first, or its files are shared.",
    );
    expect(replacedQuestion(["Diary"], own)).toBe(
      "This counts for: Diary. If you renamed the old folder, cancel and mark that one first. Nothing changes for others while the folder isn't shared.",
    );
    expect(orphanedQuestion(["Old"], own)).not.toContain("are shared");
    expect(orphanedQuestion(["Old"], { ...own, myId: "ben" })).toContain(
      "The library's owner, Anna, gets their documents.",
    );
  });

  it("keeps stored marks as full paths and makes new ones relative to the folder", () => {
    expect(
      onlyMeToSave(
        ["/data/Old/Taxes", "/data/New/Diary", "/data/Elsewhere", "/data/New"],
        ["/data/Old/Taxes"],
        "/data/New",
      ),
    ).toEqual(["/data/Old/Taxes", "Diary"]);
  });
});
