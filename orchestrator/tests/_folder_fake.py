# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The folder side of the IMAP adapter, for the recording adapters of the mail tests."""

from __future__ import annotations


class FolderCalls:
    """A Gmail-like server with no folder of its own yet."""

    gmail = True

    def labels_need_folders(self, client):
        return self.gmail

    def folder_name(self, client, parts, parent=""):
        return "/".join([parent, *parts] if parent else parts)

    def in_namespace(self, client, path):
        return path

    def folder_exists(self, client, path):
        return False

    def is_special_folder(self, client, path):
        return False

    def ensure_folder(self, client, path):
        pass
