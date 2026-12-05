// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Save a Blob as a file through a temporary `<a download>` (LUM-1014). One home for the
// sequence the account export, the admin backup, an email attachment, an integrity file and
// the chat export each ran inline: create an object URL, click, revoke it.

export function downloadBlob(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = objectUrl;
    a.download = filename;
    a.click();
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}
