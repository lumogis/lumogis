// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Plain sentences for the forgot / reset password pages (LUM-1016). The api
// module throws PasswordResetError (an Error carrying the server's machine
// code), not ApiError, so describeError cannot read the code itself.

import { ApiError } from "../../api/client";
import { PasswordResetError } from "../../api/passwordReset";
import { describeError, type DescribedError } from "@/copy/errors";

const RESET_CODE_COPY: Readonly<Record<string, string>> = {
  email_reset_disabled:
    "Password reset by email is not set up on this Lumogis. Ask an admin to reset your password.",
  altcha_invalid:
    "The verification check did not complete. Please reload the page and try again.",
  altcha_not_configured:
    "The verification check is not set up on this Lumogis. Ask an admin to reset your password.",
};

/** A sentence this page wrote itself (no server involved, nothing for admins to see). */
export function plainError(message: string): DescribedError {
  return { message, details: null, code: null, status: null };
}

/**
 * `serverAnsweredCopy` replaces the status sentence when the server refused the
 * link itself (a lapsed or unknown token: 400/404/410). Anything else keeps the
 * shared status sentence: a rate limit (429) or an outage (5xx) must not tell a
 * person their link is invalid, and a refused password (422, the redeem route's
 * policy check) says to check what they entered.
 */
export function describePasswordResetError(
  err: unknown,
  action: string,
  serverAnsweredCopy?: string,
): DescribedError {
  if (!(err instanceof PasswordResetError)) return describeError(err, { action });
  const described =
    err.status !== undefined
      ? describeError(new ApiError(err.status, err.message, err.code), { action })
      : describeError(err, { action });
  const code = err.code ?? null;
  const copy = err.code ? RESET_CODE_COPY[err.code] : undefined;
  if (copy) return { ...described, code, message: copy };
  const refusedLink = err.status === undefined || err.status === 400 || err.status === 404 || err.status === 410;
  if (serverAnsweredCopy && refusedLink) return { ...described, code, message: serverAnsweredCopy };
  return { ...described, code };
}
