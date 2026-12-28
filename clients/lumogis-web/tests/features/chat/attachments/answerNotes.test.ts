import { describe, expect, it } from "vitest";

import { answerNotes } from "../../../../src/features/chat/attachments/copy";

const photo = { attachment_id: "a1", filename: "p.jpg", kind: "image", document_id: null, library: "filing" } as const;

describe("answerNotes", () => {
  it("says the model is blind only when the model cannot see images", () => {
    const info = [{ attachment_id: "a1", image_sent: false, text: "whole" }] as const;
    expect(answerNotes(info, [photo], false)[0]).toMatch(/can't see images/);
    expect(answerNotes(info, [photo])[0]).toMatch(/can't see images/);
  });

  it("does not call a vision model blind when a photo was left out by the limit", () => {
    const info = [{ attachment_id: "a1", image_sent: false, text: "whole" }] as const;
    const notes = answerNotes(info, [photo], true);
    expect(notes).toHaveLength(1);
    expect(notes[0]).toMatch(/Only some of the photos/);
    expect(notes[0]).not.toMatch(/can't see images/);
  });

  it("adds nothing for a photo the model saw", () => {
    const info = [{ attachment_id: "a1", image_sent: true, text: "whole" }] as const;
    expect(answerNotes(info, [photo], true)).toEqual([]);
  });

  // LUM-1030 W9: a Library document the reader lost reaches the model as nothing.
  it("says a Library document was not available when the model got none of it", () => {
    const lease = { attachment_id: "l1", filename: "Lease", kind: "document", document_id: null, library: "removed", source: "library" } as const;
    const info = [{ attachment_id: "l1", image_sent: false, text: "none" }] as const;
    expect(answerNotes(info, [lease])).toEqual(["Lease was not available to Lumogis for this answer, so it answered without it."]);
  });

  it("adds no photo note for a Library photo: it is read as text and never sent as an image", () => {
    const libPhoto = { attachment_id: "p1", filename: "Receipt", kind: "image", document_id: 3, library: "kept", source: "library" } as const;
    expect(answerNotes([{ attachment_id: "p1", image_sent: false, text: "whole" }], [libPhoto], true)).toEqual([]);
    expect(answerNotes([{ attachment_id: "p1", image_sent: false, text: "whole" }], [libPhoto], false)).toEqual([]);
  });

  it("adds no such note for an upload, or for a Library document the model did read", () => {
    const upload = { attachment_id: "u1", filename: "Lease", kind: "document", document_id: 3, library: "kept" } as const;
    const lib = { attachment_id: "l1", filename: "Lease", kind: "document", document_id: 3, library: "kept", source: "library" } as const;
    expect(answerNotes([{ attachment_id: "u1", image_sent: false, text: "none" }], [upload])).toEqual([]);
    expect(answerNotes([{ attachment_id: "l1", image_sent: false, text: "whole" }], [lib])).toEqual([]);
  });
});
