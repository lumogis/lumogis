# ADR-316: Every image decode refuses a pixel bomb before decoding it (LUM-1053)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** claude-opus-5-5 (exploration (LUM-1053), planning, plan review)
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Linear:** LUM-1053
**Extends:** [ADR 291](291-lum-1017-chat-attachments.md) (chat attachments): its 40-megapixel cap and format rule, which only the chat upload path enforced, now hold at the decode point for every caller

## Context

LUM-1017 (ADR 291) added `services/image_prepare.py` and a 40-megapixel cap (`MAX_IMAGE_PIXELS`), enforced by `sniff_image` from the header alone. Only the chat upload path calls `sniff_image`. Library image OCR (`adapters/ocr_extractor.extract_ocr`) decoded through `ocr_copy(path, long_edge=None)` → `oriented()` with no cap except Pillow's own (about 179 MP). Measured in the test-runner image (Pillow 13.0.0): a 252 KB, 9000×9000 PNG peaked at 1162 MB in `ocr_copy`. An OOM leaves the batch job `running`, so it is reset, claimed again and can crash Core up to three times. The uncapped path was reachable by any signed-in member through Library upload, and also through the watch folder, inbox, library-folder Rescan and email image attachments. LUM-92 plans to reuse the same module for capture photos.

## Decision

`image_prepare.oriented()`, the only function in Core that decodes an image, checks the format and pixel count on the handle it already opened, before `load()`. It shares one private check (`_check`) with `sniff_image`, and both open with `Image.open(path, formats=("JPEG", "PNG", "WEBP"))` (`_OPEN_FORMATS`). Pillow has no `"MPO"` open ID: MPO files come back from the JPEG factory as `format == "MPO"`, and listing `"MPO"` makes every non-JPEG file raise `KeyError`. The post-open check against `ALLOWED_FORMATS` (which includes MPO) stays.

- An image over `MAX_IMAGE_PIXELS` raises `ImageTooLarge("image is W by H pixels, over the 40-megapixel limit")`; Pillow's own bomb guard at open raises `ImageTooLarge("image is too large to open safely")`.
- Content outside the allowed formats raises `UnsupportedImage("not a readable JPEG, PNG or WebP image")`.
- In `oriented`, only the open is guarded: a missing or unreadable file stays an `OSError` (`FileNotFoundError`), and a decode error after the checks pass is not relabelled.
- The messages carry dimensions and the limit only, never a path, so they survive the Library status sanitiser and are safe in the inbox quarantine reason.

Callers keep their existing failure handling: a failed batch job (after the queue's normal retries) with the message as status text, a counted Rescan error, an inbox quarantine, or an email attachment marked `no_text`. The chat upload path still calls `sniff_image` first (it picks the stored suffix from the content, ADR 291). Scanned-PDF OCR is unchanged; it is already capped at 6000 px per page side.

## Alternatives Considered

- **`sniff_image` at the top of `extract_ocr` only:** fixes today's Library paths but leaves `ocr_copy`, `model_copy` and the planned capture route unguarded.
- **Reduced-scale JPEG decode (`Image.draft`) to accept larger photos:** relaxes the 40 MP rule through a decode path with a recent critical CVE, for photos phones do not produce by default; PNG and WebP would still be refused.
- **Fewer full-size copies in `oriented()`:** worthwhile (peak is about 570 MB at the cap) but it rewrites the metadata strip behind ADR 291 and does not close the hole by itself; recorded at the code (`oriented` docstring).
- **Lowering Pillow's global `Image.MAX_IMAGE_PIXELS`:** process-wide side effects, and Pillow only raises at twice the value.
- **Skipping the queue's retries for a refused image:** rejected; each retry now costs a header read, and a special case in the generic queue is not worth it.

## Consequences

- Easier: one rule at one place; every current and future image path (Library upload, watch folder, inbox, Rescan, email attachments, chat, capture) is bounded at 40 MP without remembering to call `sniff_image`. A refused file costs a header read (measured after the change: about 10 MB process growth for the same 252 KB 81 MP PNG, against 1162 MB before), which also ends the crash-and-reclaim loop.
- Easier: Library and chat agree on which images they read; `GET /api/v1/ingest/limits` already says so.
- Harder: Library no longer OCRs GIF, BMP or TIFF content saved under a `.jpg`, `.png` or `.webp` name, and refuses photos over 40 MP (opt-in full-resolution phone modes).
- Harder: a refused Library upload reads `queued` for about 6 minutes (the queue's backoff between its 3 attempts) before it shows failed.
- Future chunks: an image path must decode through `image_prepare.oriented()` (or `ocr_copy` / `model_copy`); a feature that needs larger images must change `MAX_IMAGE_PIXELS` on purpose or add a reduced decode, not open images directly. `_OPEN_FORMATS` and `ALLOWED_FORMATS` move together.

## Revisit conditions

- Households report refused phone photos over 40 MP from Library → consider the reduced-scale JPEG decode on Pillow ≥ 13.0.0.
- A home-server memory profile shows ~570 MB per image at the cap is too much (for example two batch workers on a 4 GB box) → reduce the copies in `oriented()` while keeping the ADR 291 metadata strip.
- Core adds another image format (HEIC, AVIF) → extend `ALLOWED_FORMATS` and `_OPEN_FORMATS` together (the Pillow open ID and the `format` value can differ, as MPO shows).

## Status history

- 2026-12-07: Draft created in exploration
- 2026-12-07: Revised during plan review — the `formats=` allowlist is JPEG, PNG, WEBP (no MPO open ID in Pillow 13.0.0; plan D4, re-probed). Decision otherwise unchanged.
- 2026-12-07: Finalised by verification — implementation confirmed decision. The unreadable-content message reads "not a readable JPEG, PNG or WebP image" (plan wording omitted "readable"); no other deviation.
- 2026-12-07: References reworded for the public tree (no change to the decision).
