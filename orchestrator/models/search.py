# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
from pydantic import BaseModel


class SearchRequest(BaseModel):
    q: str
    limit: int = 5


class SearchResult(BaseModel):
    file_path: str
    score: float
    chunk_text: str
    metadata: dict = {}
    point_id: str | None = None
    rerank_score: float | None = None
