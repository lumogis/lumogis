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
});
