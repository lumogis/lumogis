// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Camera pictures under an answer: a picture when the answer was made on this computer, a link
// to Frigate otherwise, and the words for each way Core refuses. What Core puts on a step and
// what it refuses is pytest's (test_house_pictures*.py); this is what the page does with it.

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatRoute, MessageStep, StepPicture } from "../../../src/api/chat";
import { ApiClient } from "../../../src/api/client";
import { AccessTokenStore } from "../../../src/api/tokens";
import { CameraPictures } from "../../../src/features/chat/CameraPictures";
import { consumeChatStream } from "../../../src/features/chat/ChatStream";
import { picturesOf } from "../../../src/features/chat/picturesOf";

const auth = vi.hoisted(() => ({ client: null as unknown }));
vi.mock("../../../src/auth/AuthProvider", () => ({ useAuth: () => auth }));

const DOOR: StepPicture = { event_id: "1766455200.000000-per03c", caption: "02:14 Front door camera: person (porch)", person: true, at: 1766455200 };
const CAR: StepPicture = { event_id: "car01a", caption: "22:37 Driveway camera: car (driveway)", person: false, at: 1766443020 };
const LOCAL: ChatRoute = { path: "local", auto: true, model: "llama", reasons: [], kept_local_sent: false };
const CLOUD: ChatRoute = { ...LOCAL, path: "cloud", model: "claude" };
const CLEANED: ChatRoute = { ...LOCAL, path: "cleaned", model: "claude" };
const URL_OF_DOOR = "https://10.0.0.6:8971/explore?event_id=1766455200.000000-per03c";

const json = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const jpeg = (): Response => new Response(new Uint8Array([0xff, 0xd8, 0xff]), { status: 200, headers: { "Content-Type": "image/jpeg" } });

let asked: string[] = [];
/** The method and body of each request, beside `asked`. */
let sent: Array<{ method: string | undefined; body: unknown }> = [];
function server(answer: (path: string) => Response | Promise<Response>): void {
  auth.client = new ApiClient({
    tokens: new AccessTokenStore(),
    fetchImpl: (async (input: RequestInfo, init?: RequestInit) => {
      const path = String(input);
      asked.push(path);
      sent.push({ method: init?.method, body: JSON.parse(String(init?.body)) });
      return answer(path);
    }) as typeof fetch,
  });
}

/** jsdom has no IntersectionObserver: this one reports what a test says is near. */
class FakeObserver {
  static all: FakeObserver[] = [];
  seen: Element[] = [];
  constructor(
    public callback: (entries: Array<{ isIntersecting: boolean }>) => void,
    public options?: IntersectionObserverInit,
  ) {
    FakeObserver.all.push(this);
  }
  observe(el: Element): void {
    this.seen.push(el);
  }
  disconnect(): void {
    this.seen = [];
  }
}

const created: string[] = [];
const revoked: string[] = [];
beforeEach(() => {
  asked = [];
  sent = [];
  created.length = 0;
  revoked.length = 0;
  FakeObserver.all = [];
  URL.createObjectURL = () => {
    created.push(`blob:${created.length}`);
    return created[created.length - 1]!;
  };
  URL.revokeObjectURL = (u: string) => void revoked.push(u);
  server((path) => (path.endsWith("/link") ? json(200, { url: URL_OF_DOOR }) : jpeg()));
});
afterEach(() => vi.unstubAllGlobals());

describe("on this computer", () => {
  it("shows each picture with its line under it, one request each", async () => {
    render(<CameraPictures pictures={[DOOR, CAR]} route={LOCAL} />);
    const door = await screen.findByRole("img", { name: DOOR.caption });
    expect(door).toHaveAttribute("src", expect.stringContaining("blob:"));
    await screen.findByRole("img", { name: CAR.caption });
    expect(screen.getByText(DOOR.caption)).toBeInTheDocument();
    // The id goes in the body: access logs keep URLs.
    expect(asked).toEqual(["/api/v1/house/camera-events/picture", "/api/v1/house/camera-events/picture"]);
    expect(sent).toEqual(
      expect.arrayContaining([
        { method: "POST", body: { event_id: DOOR.event_id } },
        { method: "POST", body: { event_id: CAR.event_id } },
      ]),
    );
    expect(screen.queryByRole("link")).toBeNull();
  });

  it("renders nothing without pictures", () => {
    const { container } = render(<CameraPictures pictures={[]} route={LOCAL} />);
    expect(container).toBeEmptyDOMElement();
    expect(asked).toEqual([]);
  });

  it("takes the object URL back when the answer leaves the screen", async () => {
    const view = render(<CameraPictures pictures={[DOOR]} route={LOCAL} />);
    await screen.findByRole("img");
    view.unmount();
    expect(revoked).toEqual(created);
    expect(created).toHaveLength(1);
  });

  it("asks for nothing until it comes near the screen", async () => {
    vi.stubGlobal("IntersectionObserver", FakeObserver);
    render(<CameraPictures pictures={[DOOR]} route={LOCAL} />);
    expect(screen.getByText("Loading picture")).toBeInTheDocument();
    const [observer] = FakeObserver.all;
    expect(observer!.options?.rootMargin).toBe("200px");
    act(() => observer!.callback([{ isIntersecting: false }]));
    expect(asked).toEqual([]);
    act(() => observer!.callback([{ isIntersecting: true }]));
    await screen.findByRole("img");
    expect(asked).toHaveLength(1);
  });
});

describe("any other answer", () => {
  it.each([
    ["online", CLOUD],
    ["online with names hidden", CLEANED],
    ["of unknown place", null],
  ])("an answer made %s gets links and never asks for a picture", async (_label, route) => {
    render(<CameraPictures pictures={[DOOR]} route={route} />);
    const link = await screen.findByRole("link", { name: `Open in Frigate: ${DOOR.caption}` });
    expect(link).toHaveAttribute("href", URL_OF_DOOR);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(asked).toEqual(["/api/v1/house/camera-events/link"]);
    expect(sent).toEqual([{ method: "POST", body: { event_id: DOOR.event_id } }]);
    expect(screen.queryByRole("img")).toBeNull();
  });

  it.each([
    ["an address that is not a web page", "javascript:alert(1)"],
    ["no address a phone can open", null],
  ])("%s: the line and where to look, no link", async (_label, url) => {
    server(() => json(200, { url }));
    render(<CameraPictures pictures={[DOOR]} route={CLOUD} />);
    expect(await screen.findByText("Open Frigate to see it.")).toBeInTheDocument();
    expect(screen.getByText(DOOR.caption)).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
  });
});

describe("when Core refuses", () => {
  const cases: Array<[number, string, string, boolean]> = [
    [404, "picture_gone", "This picture is no longer available.", false],
    [404, "house_off", "The house connection is off.", false],
    [503, "cameras_busy", "The picture couldn't be loaded.", true],
    [503, "cameras_unavailable", "The picture couldn't be loaded.", true],
  ];
  it.each(cases)("%i %s, picture and link alike", async (status, code, words, retry) => {
    for (const route of [LOCAL, CLOUD]) {
      server(() => json(status, { detail: { code } }));
      const view = render(<CameraPictures pictures={[DOOR]} route={route} />);
      expect(await screen.findByText(words)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Try again" }) !== null).toBe(retry);
      expect(screen.queryByRole("img")).toBeNull();
      expect(screen.queryByRole("link")).toBeNull();
      view.unmount();
    }
  });

  it("Try again shows the loading text, then the picture", async () => {
    const user = userEvent.setup();
    let release: (r: Response) => void = () => {};
    let n = 0;
    server(() => {
      n += 1;
      if (n === 1) return json(503, { detail: { code: "cameras_unavailable" } });
      return new Promise<Response>((resolve) => (release = resolve));
    });
    render(<CameraPictures pictures={[DOOR]} route={LOCAL} />);
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    expect(screen.getByText("Loading picture")).toBeInTheDocument();
    expect(screen.queryByText("The picture couldn't be loaded.")).toBeNull();
    await waitFor(() => expect(asked).toHaveLength(2));
    act(() => release(jpeg()));
    expect(await screen.findByRole("img", { name: DOOR.caption })).toBeInTheDocument();
  });

  it("bytes the browser cannot decode get the same words, and Try again reads anew", async () => {
    const user = userEvent.setup();
    render(<CameraPictures pictures={[DOOR]} route={LOCAL} />);
    fireEvent.error(await screen.findByRole("img"));
    expect(screen.getByText("The picture couldn't be loaded.")).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("img", { name: DOOR.caption })).toHaveAttribute("src", "blob:1");
    expect(screen.queryByText("The picture couldn't be loaded.")).toBeNull();
    expect(asked).toHaveLength(2);
    expect(revoked).toEqual(["blob:0"]);
  });

  it("Try again works for a link too", async () => {
    const user = userEvent.setup();
    let n = 0;
    server(() => (++n === 1 ? json(503, { detail: { code: "cameras_busy" } }) : json(200, { url: URL_OF_DOOR })));
    render(<CameraPictures pictures={[DOOR]} route={CLOUD} />);
    await user.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("link")).toHaveAttribute("href", URL_OF_DOOR);
  });
});

describe("the references", () => {
  const step = (pictures?: StepPicture[] | null): MessageStep => ({ kind: "tool", label: "Read what happened at home", pictures });

  const shot = (id: string, at: number, person = false): StepPicture => ({ event_id: id, caption: id, person, at });
  const ids = (...lists: StepPicture[][]) => picturesOf(lists.map((l) => step(l))).map((p) => p.event_id);
  const CARS = [shot("a", 1), shot("b", 2), shot("c", 3), shot("d", 4)];

  it("show only the person when a later step found one after four cars", () => {
    const person = [shot("p", 0, true)];
    expect(ids(CARS, person)).toEqual(["p"]);
    expect(ids(person, CARS)).toEqual(["p"]);
  });

  it("are the newest four of all steps, oldest first, whatever the order of the steps", () => {
    const first = [shot("a", 1), shot("c", 3), shot("e", 5)];
    const second = [shot("b", 2), shot("d", 4)];
    expect(ids(first, second)).toEqual(["b", "c", "d", "e"]);
    expect(ids(second, first)).toEqual(["b", "c", "d", "e"]);
  });

  it("are one per event, and a step without a list adds none", () => {
    expect(picturesOf([step(CARS), step(null), step(), step(CARS)]).map((p) => p.event_id)).toEqual(["a", "b", "c", "d"]);
  });

  it("a step whose list is malformed is kept, without the list", async () => {
    const steps: MessageStep[] = [];
    const send = (pictures: unknown) => ({
      choices: [{ index: 0, delta: {}, finish_reason: null }],
      lumogis: { step: { kind: "tool", label: "Read what happened at home", pictures } },
    });
    const bad = ["nope", [{ event_id: 1, caption: "c" }], [null], [{ event_id: "a" }], [{ ...DOOR, person: undefined }], [{ ...DOOR, at: "1" }], [DOOR]];
    const body = bad.map((p) => `data: ${JSON.stringify(send(p))}\n\n`).join("") + "data: [DONE]\n\n";
    await consumeChatStream(new Response(body).body!, { onDelta: () => {}, onStep: (s) => steps.push(s) });
    expect(steps.map((s) => s.pictures)).toEqual([undefined, undefined, undefined, undefined, undefined, undefined, [DOOR]]);
  });
});
