// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// LUM-978 — an Android share, from the service worker's POST to a note on this device. The real
// worker in a real browser is covered by hand (see the pull request); here the two halves run on
// fake-indexeddb.

import { del, delMany, get, keys, set } from "idb-keyval";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  __resetCaptureNotesForTests,
  CAPTURE_NOTES_PREFIX,
  getDeviceAttachmentBlob,
  getDeviceNote,
  listDeviceNotes,
  MAX_LOCAL_MEDIA_BYTES_TOTAL,
} from "../../src/pwa/captureOutbox";
import { listWaitingShares, refusedPhotosCopy, saveShare, whereIsShare } from "../../src/pwa/receiveShares";
import { deleteShare, listShareIds, readShare, setShareOwner, storeShare } from "../../src/pwa/shareInbox";
import { answerShare } from "../../src/pwa/swShare";

const notifyInfo = vi.hoisted(() => vi.fn());
vi.mock("../../src/copy/feedback", () => ({ notifyInfo }));

const ORIGIN = "https://lumogis.test";

function photo(type = "image/jpeg", size = 3): File {
  const bytes = new Uint8Array(size).fill(7);
  const f = new File([bytes], "photo", { type });
  // jsdom's File has no arrayBuffer(); the service worker's does.
  return Object.assign(f, { arrayBuffer: () => Promise.resolve(bytes.buffer) });
}

function form(fields: Record<string, string>, photos: File[] = []): FormData {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.append(k, v);
  // Read back as the same object, so the arrayBuffer() above survives jsdom's FormData.
  fd.getAll = ((name: string) => (name === "photos" ? photos : [])) as FormData["getAll"];
  return fd;
}

const post = (body: FormData): Request =>
  ({ method: "POST", url: `${ORIGIN}/capture/share`, formData: () => Promise.resolve(body) }) as unknown as Request;
const visit = (path: string, mode = "navigate"): Request =>
  ({ method: "GET", url: ORIGIN + path, mode }) as unknown as Request;

beforeEach(async () => {
  notifyInfo.mockClear();
  vi.unstubAllGlobals();
  __resetCaptureNotesForTests();
  await delMany(await keys());
});

describe("the service worker's half", () => {
  it("keeps the share and opens the notes page with its id", async () => {
    await setShareOwner("alice");
    const res = await answerShare(post(form({ title: "T", text: "words", url: "" }, [photo()])))!;
    expect(res.status).toBe(303);
    const [id] = await listShareIds();
    expect(res.headers.get("location")).toBe(`${ORIGIN}/capture?share=${id}`);
    expect(await readShare(id!)).toMatchObject({ title: "T", text: "words", owner_user_id: "alice", refused: 0 });
  });

  it("leaves out what notes don't take, and counts it", async () => {
    const id = await storeShare(form({}, [photo("image/heic"), photo("image/png", 0), photo("image/png", 10 * 1024 * 1024 + 1), photo()]));
    const share = await readShare(id);
    expect(share?.photos.map((p) => p.type)).toEqual(["image/jpeg"]);
    expect(share?.refused).toBe(3);
  });

  it("says the share couldn't be saved when the phone can't store it", async () => {
    const res = await answerShare({ method: "POST", url: `${ORIGIN}/capture/share`, formData: () => Promise.reject(new Error("x")) } as unknown as Request)!;
    expect(res.status).toBe(500);
    expect(await res.text()).toContain("couldn’t be saved");
  });

  it.each([
    ["the connection fails", () => Promise.reject(new TypeError("offline"))],
    ["Lumogis is starting", () => Promise.resolve(new Response("", { status: 502 }))],
  ])("says the share is kept when %s", async (_name, reply) => {
    vi.stubGlobal("fetch", vi.fn(reply));
    const res = await answerShare(visit("/capture?share=abc"))!;
    expect(res.status).toBe(200);
    const text = await res.text();
    expect(text).toContain("Saved on this phone");
    expect(text).toContain('href="/capture?share=abc"');
  });

  it("escapes the id it puts back in the page", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("offline"))));
    const res = await answerShare(visit(`/capture?share=${encodeURIComponent('"><script>x</script>')}`))!;
    expect(await res.text()).not.toContain("<script>");
  });

  it("passes the page through when Lumogis answers", async () => {
    const page = new Response("app", { status: 200 });
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(page)));
    expect(await answerShare(visit("/capture?share=abc"))!).toBe(page);
  });

  it("leaves every other request to the browser", () => {
    expect(answerShare(visit("/capture"))).toBeNull();
    expect(answerShare(visit("/chat?share=abc"))).toBeNull();
    expect(answerShare(visit("/capture?share=abc", "cors"))).toBeNull();
    expect(answerShare({ method: "POST", url: `${ORIGIN}/api/v1/captures` } as Request)).toBeNull();
  });
});

describe("the page's half", () => {
  const save = (id: string, owner = "alice"): ReturnType<typeof saveShare> => saveShare(id, owner);
  const waiting = async (owner: string): Promise<string[]> => (await listWaitingShares(owner)).map((s) => s.id);

  it("showing a share makes no note", async () => {
    await setShareOwner("alice");
    const id = await storeShare(form({ text: "from a website" }, [photo()]));
    expect(await waiting("alice")).toEqual([id]);
    expect(await listDeviceNotes("alice")).toEqual([]);
    expect(await listShareIds()).toEqual([id]);
  });

  it("saving makes a note with the words and the photos, and removes the share", async () => {
    await setShareOwner("alice");
    const id = await storeShare(form({ title: "T", text: "look", url: "https://x.example/a" }, [photo(), photo("image/png", 5)]));
    await save(id);
    const note = (await getDeviceNote(id, "alice"))!;
    expect(note.fields).toMatchObject({ title: "T", text: "look\nhttps://x.example/a" });
    expect(note.attachments.map((a) => [a.kind, a.mime_type, a.size_bytes, a.state])).toEqual([
      ["image", "image/jpeg", 3, "pending"],
      ["image", "image/png", 5, "pending"],
    ]);
    const blob = await getDeviceAttachmentBlob(id, "alice", note.attachments[1]!.local_attachment_id);
    expect([blob?.size, blob?.type]).toEqual([5, "image/png"]);
    expect(await listShareIds()).toEqual([]);
    expect(await whereIsShare(id, "alice")).toBe("note");
  });

  it("saving twice at once makes one note", async () => {
    const id = await storeShare(form({ text: "once" }, [photo()]));
    await Promise.all([save(id), save(id)]);
    expect(await listDeviceNotes("alice")).toHaveLength(1);
    expect((await getDeviceNote(id, "alice"))!.attachments).toHaveLength(1);
  });

  it("never shows or gives one member's share to another", async () => {
    await setShareOwner("alice");
    const id = await storeShare(form({ text: "alice's" }));
    expect(await waiting("bob")).toEqual([]);
    expect(await whereIsShare(id, "bob")).toBe("someone_else");
    await save(id, "bob");
    expect(await listDeviceNotes("bob")).toEqual([]);
    expect(await waiting("alice")).toEqual([id]);
  });

  it("a share made signed out is offered to whoever signs in", async () => {
    const id = await storeShare(form({ text: "mine" }));
    expect(await waiting("bob")).toEqual([id]);
    await save(id, "bob");
    expect((await getDeviceNote(id, "bob"))!.fields.text).toBe("mine");
  });

  it("an empty share is removed, and says which photos were left out", async () => {
    await storeShare(form({}, [photo("image/heic")]));
    expect(await waiting("bob")).toEqual([]);
    expect(await listShareIds()).toEqual([]);
    expect(notifyInfo).toHaveBeenCalledWith(refusedPhotosCopy(1));
  });

  const fillDevice = async (): Promise<void> => {
    await set(`${CAPTURE_NOTES_PREFIX}index`, ["full"]);
    await set(`${CAPTURE_NOTES_PREFIX}meta:full`, {
      v: 2,
      local_capture_id: "full",
      fields: {},
      attachments: [{ blob_key: "k", state: "pending", size_bytes: MAX_LOCAL_MEDIA_BYTES_TOTAL - 2, kind: "image" }],
      updated_at: "",
      rev: 1,
      acked_rev: 0,
    });
  };

  it("photos beyond this device's room are left out, the words are kept", async () => {
    await fillDevice();
    const id = await storeShare(form({ text: "words" }, [photo()]));
    expect(await save(id)).toBe("saved");
    expect((await getDeviceNote(id, "alice"))!.attachments).toEqual([]);
    expect(notifyInfo).toHaveBeenCalledWith(refusedPhotosCopy(1));
  });

  it("a share with only photos waits while this device has no room, and is saved later", async () => {
    await fillDevice();
    const id = await storeShare(form({}, [photo()]));
    expect(await save(id)).toBe("no_room");
    expect(await getDeviceNote(id, "alice")).toBeFalsy();
    expect(await waiting("alice")).toEqual([id]);
    await del(`${CAPTURE_NOTES_PREFIX}meta:full`);
    await set(`${CAPTURE_NOTES_PREFIX}index`, []);
    expect(await save(id)).toBe("saved");
    expect((await getDeviceNote(id, "alice"))!.attachments).toHaveLength(1);
    expect(await save(id)).toBe("saved");
  });

  it("saving what another tab discarded reports it", async () => {
    const id = await storeShare(form({ text: "x" }));
    await deleteShare(id);
    expect(await save(id)).toBe("gone");
  });

  it("an unknown id is reported as missing", async () => {
    expect(await whereIsShare("missing", "bob")).toBe("missing");
  });
});

describe("sign-out", () => {
  it("removes the member marker and keeps waiting shares", async () => {
    const { QueryClient } = await import("@tanstack/react-query");
    const { wipeMemberClientState } = await import("../../src/auth/clientStateBoundary");
    await setShareOwner("alice");
    const id = await storeShare(form({ text: "x" }));
    await wipeMemberClientState(new QueryClient());
    expect(await get("lumogis:share-owner")).toBeUndefined();
    expect(await listShareIds()).toEqual([id]);
  });
});
