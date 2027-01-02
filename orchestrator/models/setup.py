# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Request and response models for first-admin setup (LUM-981)."""

from typing import Literal

from pydantic import BaseModel
from pydantic import EmailStr
from pydantic import Field


class ModelDownloadItem(BaseModel):
    role: Literal["search", "chat"]
    state: Literal["waiting", "checking", "downloading", "ready", "failed"]
    bytes_done: int | None = Field(default=None, ge=0)
    bytes_total: int | None = Field(default=None, ge=0)


class ModelDownloadStatus(BaseModel):
    """Start-up model download (LUM-1009). Roles, bytes and a time only: never a model
    name, digest or error text (a custom ``OLLAMA_EXTRA_MODELS`` is household config)."""

    state: Literal["checking", "waiting_for_ollama", "downloading", "ready", "failed"]
    items: list[ModelDownloadItem] = []
    seconds_left: int | None = Field(default=None, ge=0)
    # Set only when state == "failed"; coarse, classified in Core, never the error text.
    reason: Literal["disk_full", "other"] | None = None


class SetupStatus(BaseModel):
    needs_setup: bool
    models: ModelDownloadStatus | None = None
    # Only before setup: why the home will have no local model. No hardware numbers.
    no_local_model: Literal["memory", "no_card", "ollama_elsewhere", "operator"] | None = None


class SetupClaimRequest(BaseModel):
    email: EmailStr
    # No min_length: the length policy comes from ``validate_password_policy``
    # (a string 422 detail, like the other auth routes), not from Pydantic.
    password: str = Field(max_length=256)
