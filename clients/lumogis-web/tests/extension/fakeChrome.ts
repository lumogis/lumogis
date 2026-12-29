// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// The parts of chrome.* the panel uses. `calls` records the permission questions in order.

import { vi } from "vitest";

export function fakeChrome(options: { grant?: boolean; origins?: string[]; local?: Record<string, unknown> } = {}) {
  const calls: string[] = [];
  const origins = new Set(options.origins ?? []);
  const area = (data: Record<string, unknown>) => ({
    get: vi.fn(async (key: string) => (key in data ? { [key]: data[key] } : {})),
    set: vi.fn(async (values: Record<string, unknown>) => {
      calls.push(`store ${Object.keys(values).join()}`);
      Object.assign(data, values);
    }),
    remove: vi.fn(async (key: string) => void delete data[key]),
  });
  const local = { ...options.local };
  const session: Record<string, unknown> = {};
  const alarms = new Map<string, unknown>();
  const chrome = {
    alarms: {
      create: vi.fn(async (name: string, info: unknown) => void alarms.set(name, info)),
      get: vi.fn(async (name: string) => (alarms.has(name) ? { name } : undefined)),
      clear: vi.fn(async (name: string) => alarms.delete(name)),
    },
    permissions: {
      // As Chrome: what is held at the moment of the call.
      contains: vi.fn(({ origins: asked }: { origins: string[] }) => Promise.resolve(asked.every((o) => origins.has(o)))),
      request: vi.fn(({ origins: asked }: { origins: string[] }) => {
        calls.push(`ask ${asked.join()}`);
        if (options.grant !== false) asked.forEach((o) => origins.add(o));
        return Promise.resolve(options.grant !== false);
      }),
      remove: vi.fn(async ({ origins: given }: { origins: string[] }) => {
        calls.push(`give back ${given.join()}`);
        given.forEach((o) => origins.delete(o));
        return true;
      }),
      getAll: vi.fn(async () => ({ origins: [...origins] })),
    },
    storage: { local: area(local), session: area(session) },
  };
  vi.stubGlobal("chrome", chrome);
  return { chrome, calls, local, session, alarms };
}

export const KEY = `lmcp_${"a2".repeat(22)}b`;

export const codeFor = (value: unknown): string =>
  `lumogis1.${btoa(String.fromCharCode(...new TextEncoder().encode(JSON.stringify(value)))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")}`;
