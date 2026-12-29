// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
// Whether a page is a sign-in page, a robot check or a block. Any of them ends the run.

export type PageState = {
  address: string;
  status: number;
  password: boolean;
  check: boolean;
  text: string;
  length: number;
};

export type StopSign = "sign_in" | "robot_check" | "blocked";

const CHECK_SENTENCES =
  /confirm you('re| are) (a )?human|verify (that )?you('re| are) (a )?human|unusual traffic|pardon our interruption|i('m| am) not a robot|dass sie ein mensch sind|ungewöhnlichen? datenverkehr|ich bin kein roboter|sicherheitsabfrage/;
const BLOCK_SENTENCES = /temporarily blocked|vorübergehend gesperrt/;
const SHORT_PAGE = 1500;

export function isPageState(value: unknown): value is PageState {
  const s = value as PageState | null;
  return (
    !!s && typeof s.address === "string" && typeof s.status === "number" && typeof s.password === "boolean" &&
    typeof s.check === "boolean" && typeof s.text === "string" && typeof s.length === "number"
  );
}

export function stopSign(state: PageState, path: string): StopSign | null {
  const parts = path.toLowerCase().split(/[/.]/);
  const has = (...words: string[]): boolean => words.some((w) => parts.includes(w));
  if (state.status === 401 || state.password || has("login", "signin")) return "sign_in";
  if (state.check || has("checkpoint", "captcha", "challenge")) return "robot_check";
  if (state.length < SHORT_PAGE) {
    const text = state.text.toLowerCase().replace(/’/g, "'");
    if (CHECK_SENTENCES.test(text)) return "robot_check";
    if (BLOCK_SENTENCES.test(text)) return "blocked";
  }
  if (state.status === 403 || state.status === 429 || state.status >= 500) return "blocked";
  return null;
}
