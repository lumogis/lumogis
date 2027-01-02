// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Camera pictures in chat, in a real browser at desktop and phone width: an answer made on this
// computer shows the picture; an online one shows a link to Frigate and asks for no picture.
//
// Every `/api` route is MOCKED, sign-in included, so this needs only the web app served. It
// claims nothing about which events Core picks or what it refuses (pytest does); only what the
// page shows for a step with `pictures` and which requests it sends. The picture is the test
// house's drawn cartoon.

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { test, expect, type Page, type Route } from "@playwright/test";

const VIEWPORTS = [
  { label: "1280", size: { width: 1280, height: 800 } },
  { label: "390", size: { width: 390, height: 844 } },
] as const;

const here = dirname(fileURLToPath(import.meta.url));
const DOOR_JPEG = readFileSync(resolve(here, "../../../../docker/test-env/house/pictures/per03c.jpg"));
const DOOR = { event_id: "1766455200.000000-per03c", caption: "02:14 Front door camera: person (porch)", person: true, at: 1766455200 };
const LINK = `https://10.0.0.6:8971/explore?event_id=${DOOR.event_id}`;
const MODELS = [
  { id: "llama", label: "Llama", enabled: true, is_local: true, provider: "ollama", accepts_images: true },
  { id: "mock-cloud", label: "Claude", enabled: true, is_local: false, provider: "anthropic", accepts_images: true },
];

const json = (route: Route, body: unknown, status = 200): Promise<void> =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

type Asked = { method: string; path: string; body: unknown };

/** Returns the camera requests the page made. */
async function setup(page: Page): Promise<Asked[]> {
  const asked: Asked[] = [];
  // Registered first, so every route below wins over it.
  // Anchored to the host, so the app's own modules (`/src/api/…` under a dev server) pass.
  await page.route(/^https?:\/\/[^/]+\/(api|events)(\/|\?|$)/, (r) => json(r, { detail: "not mocked" }, 404));
  await page.route("**/api/v1/auth/refresh", (r) =>
    json(r, {
      access_token: "e2e",
      token_type: "bearer",
      expires_in: 900,
      user: { id: "u1", email: "alice@home.lan", role: "user" },
    }),
  );
  await page.route("**/api/v1/auth/me", (r) => json(r, { id: "u1", email: "alice@home.lan", role: "user" }));
  await page.route("**/api/v1/me/wow-state", (r) =>
    json(r, { entities_ready: false, top_entities: [], wow_dismissed_at: null, onboarding_completed_at: "2026-01-01T00:00:00Z" }),
  );
  await page.route("**/api/v1/me/onboarding", (r) => json(r, { completed_at: "2026-01-01T00:00:00Z" }));
  await page.route("**/api/v1/models", (r) => json(r, { models: MODELS, default_model_id: "llama" }));
  await page.route(/\/api\/v1\/conversations(\?.*)?$/, (r) => json(r, { conversations: [], next_cursor: null }));
  await page.route("**/api/v1/chat/completions", (r) => {
    const { model } = r.request().postDataJSON() as { model: string };
    const path = model === "llama" ? "local" : "cloud";
    const base = { id: "e2e", object: "chat.completion.chunk", created: 0, model };
    const events = [
      {
        ...base,
        choices: [{ index: 0, delta: { role: "assistant", content: "" }, finish_reason: null }],
        lumogis: { route: { path, auto: false, model, reasons: [], kept_local_sent: false } },
      },
      {
        ...base,
        choices: [{ index: 0, delta: {}, finish_reason: null }],
        lumogis: { step: { kind: "tool", label: "Read what happened at home", ran: true, pictures: [DOOR] } },
      },
      { ...base, choices: [{ index: 0, delta: { content: "A person came to the front door at 02:14." }, finish_reason: null }] },
      { ...base, choices: [{ index: 0, delta: {}, finish_reason: "stop" }] },
    ];
    const sse = [...events.map((e) => `data: ${JSON.stringify(e)}\n\n`), "data: [DONE]\n\n"].join("");
    return r.fulfill({ status: 200, contentType: "text/event-stream", body: sse });
  });
  await page.route("**/api/v1/house/camera-events/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    asked.push({ method: r.request().method(), path, body: r.request().postDataJSON() });
    return path.endsWith("/link")
      ? json(r, { url: LINK })
      : r.fulfill({ status: 200, contentType: "image/jpeg", body: DOOR_JPEG });
  });
  return asked;
}

async function ask(page: Page, model: string): Promise<void> {
  await page.goto("/chat/temporary");
  await expect(page.getByTestId("temporary-chat-banner")).toBeVisible({ timeout: 30_000 });
  // A phone shows the model chip only once the message box is in use.
  await page.getByLabel("Message", { exact: true }).fill("Who came to the door?");
  await page.getByRole("combobox", { name: "Model" }).selectOption(model);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByLabel("assistant message")).toContainText("A person came to the front door", { timeout: 15_000 });
}

for (const vp of VIEWPORTS) {
  test.describe(`camera pictures (${vp.label})`, () => {
    test.use({ viewport: vp.size });

    test("P1: an answer made on this computer shows the picture", async ({ page }) => {
      const asked = await setup(page);
      await ask(page, "llama");
      const picture = page.getByRole("img", { name: DOOR.caption });
      await expect(picture).toBeVisible();
      await expect.poll(() => picture.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(640);
      expect((await picture.boundingBox())!.width).toBeLessThanOrEqual(vp.size.width);
      expect(asked).toEqual([{ method: "POST", path: "/api/v1/house/camera-events/picture", body: { event_id: DOOR.event_id } }]);
      await page.screenshot({ path: test.info().outputPath(`local-${vp.label}.png`) });
    });

    test("P2: an online answer shows the link and asks for no picture", async ({ page }) => {
      const asked = await setup(page);
      await ask(page, "mock-cloud");
      const link = page.getByRole("link", { name: `Open in Frigate: ${DOOR.caption}` });
      await expect(link).toHaveAttribute("href", LINK);
      await expect(link).toHaveAttribute("target", "_blank");
      await expect(page.getByRole("img", { name: DOOR.caption })).toHaveCount(0);
      expect(asked).toEqual([{ method: "POST", path: "/api/v1/house/camera-events/link", body: { event_id: DOOR.event_id } }]);
      await page.screenshot({ path: test.info().outputPath(`online-${vp.label}.png`) });
    });
  });
}
