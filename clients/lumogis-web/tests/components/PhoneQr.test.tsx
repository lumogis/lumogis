// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// LUM-988 — the locally drawn QR code.

import { render, screen } from "@testing-library/react";
import { encodeQR } from "qr";
import decodeQR from "qr/decode.js";
import { describe, expect, it, vi } from "vitest";

import PhoneQr from "../../src/components/PhoneQr";
import { LazyPhoneQr } from "../../src/components/PhoneQrLazy";
import { qrPath, qrPixelSize } from "../../src/components/qrPath";

const URL_ = "http://192.168.1.50";

describe("qrPath / qrPixelSize", () => {
  it("draws one run per row of consecutive dark modules (the geometry can fail)", () => {
    const m = [
      [true, true, false],
      [false, true, false],
      [true, false, true],
    ];
    expect(qrPath(m)).toEqual({ d: "M0 0h2v1h-2zM1 1h1v1h-1zM0 2h1v1h-1zM2 2h1v1h-1z", dimension: 3 });
  });

  it("an integer number of pixels per module, at least 4", () => {
    expect(qrPixelSize(49, 256)).toBe(294);
    expect(qrPixelSize(29, 192)).toBe(203);
    expect(qrPixelSize(100, 100)).toBe(400);
  });
});

describe("the drawn code scans", () => {
  // The path string and sizing are ours; the matrix is the library's. Draw the svg's own path into a
  // bitmap and read it back with the library's decoder: if the geometry were off, this would not decode.
  function rasterise(url: string): { width: number; height: number; data: Uint8ClampedArray } {
    const { container } = render(<PhoneQr url={url} />);
    const svg = container.querySelector("svg") as SVGSVGElement;
    const n = Number(svg.getAttribute("viewBox")?.split(" ")[2]);
    const scale = 4;
    const size = n * scale;
    const data = new Uint8ClampedArray(size * size * 4).fill(255);
    const d = container.querySelector("path")?.getAttribute("d") ?? "";
    for (const m of d.matchAll(/M(\d+) (\d+)h(\d+)v1/g)) {
      const [x, y, len] = [Number(m[1]), Number(m[2]), Number(m[3])];
      for (let py = y * scale; py < (y + 1) * scale; py++) {
        for (let px = x * scale; px < (x + len) * scale; px++) {
          const i = (py * size + px) * 4;
          data[i] = data[i + 1] = data[i + 2] = 0;
        }
      }
    }
    return { width: size, height: size, data };
  }

  it.each([URL_, "https://kq7f3r2abcdefghijklmnopqrs.homes.lumogis.app", "http://192.168.1.50/invite?token=" + "a".repeat(60)])(
    "%s decodes back to itself",
    (url) => {
      expect(decodeQR(rasterise(url))).toBe(url);
    },
  );
});

describe("PhoneQr", () => {
  it("draws exactly one path whose runs add up to the dark modules, with a 4-module quiet zone", () => {
    const matrix = encodeQR(URL_, "raw", { ecc: "medium", border: 4 });
    const { container } = render(<PhoneQr url={URL_} />);
    expect(container.querySelectorAll("path")).toHaveLength(1);
    const d = container.querySelector("path")?.getAttribute("d") ?? "";
    const runs = [...d.matchAll(/h(\d+)v1/g)].reduce((n, m) => n + Number(m[1]), 0);
    expect(runs).toBe(matrix.flat().filter(Boolean).length);
    const n = matrix.length;
    expect(container.querySelector("svg")?.getAttribute("viewBox")).toBe(`0 0 ${n} ${n}`);
    for (let i = 0; i < 4; i++) {
      expect(matrix[i].every((c) => !c)).toBe(true);
      expect(matrix[n - 1 - i].every((c) => !c)).toBe(true);
      expect(matrix.every((row) => !row[i] && !row[n - 1 - i])).toBe(true);
    }
  });

  it("is sized to whole pixels per module, and the invite size gives at least 5 px per module", () => {
    const { container } = render(<PhoneQr url={URL_} />);
    const svg = container.querySelector("svg");
    const n = Number(svg?.getAttribute("viewBox")?.split(" ")[2]);
    const w = Number(svg?.getAttribute("width"));
    expect(w % n).toBe(0);
    expect(w).toBeGreaterThanOrEqual(4 * n);
    const invite = "http://192.168.1.50/invite?token=" + "a".repeat(64);
    const { container: c2 } = render(<PhoneQr url={invite} minSize={256} showUrl={false} />);
    const s2 = c2.querySelector("svg");
    const n2 = Number(s2?.getAttribute("viewBox")?.split(" ")[2]);
    expect(Number(s2?.getAttribute("width")) / n2).toBeGreaterThanOrEqual(5);
  });

  it("has an accessible name and visible URL text by default", () => {
    render(<PhoneQr url={URL_} />);
    expect(screen.getByRole("img", { name: `QR code for ${URL_}` })).toBeInTheDocument();
    expect(screen.getByText(URL_)).toBeInTheDocument();
  });

  it("with a label and showUrl={false} the URL is in no text node", () => {
    const { container } = render(<PhoneQr url={URL_} label="QR code for the invite link" showUrl={false} />);
    expect(screen.getByRole("img", { name: "QR code for the invite link" })).toBeInTheDocument();
    expect(container.textContent).not.toContain(URL_);
  });

  it("uses literal colours so a dark theme still scans", () => {
    const { container } = render(<PhoneQr url={URL_} />);
    expect(container.querySelector("rect")?.getAttribute("fill")).toBe("#fff");
    expect(container.querySelector("path")?.getAttribute("fill")).toBe("#000");
  });

  it("hostile text is escaped, never markup", () => {
    const evil = 'http://x"><script>alert(1)</script>';
    const { container } = render(<PhoneQr url={evil} />);
    // The label is an attribute value (React escapes it); what must never exist is an element.
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelectorAll("*:not(svg):not(rect):not(path):not(figure):not(p)")).toHaveLength(0);
    expect(container.textContent).toContain("<script>alert(1)</script>");
  });

  it("a 3 000-character URL is a note, not an svg; and with showUrl={false} no text holds it", () => {
    const long = "http://192.168.1.50/" + "a".repeat(3000);
    const { container, unmount } = render(<PhoneQr url={long} />);
    expect(screen.getByRole("note")).toHaveTextContent("This address is too long for a QR code.");
    expect(container.querySelector("svg")).toBeNull();
    unmount();
    const { container: c2 } = render(<PhoneQr url={long} showUrl={false} />);
    expect(c2.textContent).not.toContain("aaaa");
  });
});

describe("LazyPhoneQr", () => {
  it("shows the URL text first, then the code", async () => {
    render(<LazyPhoneQr url={URL_} />);
    expect(screen.getAllByText(URL_).length).toBeGreaterThan(0);
    expect(await screen.findByRole("img", { name: `QR code for ${URL_}` })).toBeInTheDocument();
  });

  it("with showUrl={false}: while loading it says so and holds no URL text; the code then appears", async () => {
    // A fresh module registry: React.lazy caches its import, so an earlier test would hide the fallback.
    vi.resetModules();
    const { LazyPhoneQr: Fresh } = await import("../../src/components/PhoneQrLazy");
    const token = "http://192.168.1.50/invite?token=SECRETTOKEN";
    const { container } = render(<Fresh url={token} showUrl={false} label="QR code for the invite link" />);
    expect(container.textContent).toBe("Loading the code…");
    expect(await screen.findByRole("img", { name: "QR code for the invite link" })).toBeInTheDocument();
    expect(container.textContent).not.toContain("SECRETTOKEN");
  });
});

describe("LazyPhoneQr when the chunk fails", () => {
  it("renders a note, does not throw, and holds no URL text for an invite", async () => {
    vi.resetModules();
    vi.doMock("../../src/components/PhoneQr", () => {
      throw new Error("chunk");
    });
    const { LazyPhoneQr: Fresh } = await import("../../src/components/PhoneQrLazy");
    const { container } = render(<Fresh url="http://192.168.1.50/invite?token=SECRETTOKEN" showUrl={false} />);
    expect(await screen.findByRole("note")).toHaveTextContent("The code couldn't be shown. Reload the page to try again.");
    expect(container.textContent).not.toContain("SECRETTOKEN");
    vi.doUnmock("../../src/components/PhoneQr");
  });
});
