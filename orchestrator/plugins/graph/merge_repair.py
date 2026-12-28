# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Compatibility shim: puts the graph package on the path (see ``writer``)."""

import plugins.graph.writer  # noqa: F401
from graph.merge_repair import repair_merge_links  # noqa: F401
