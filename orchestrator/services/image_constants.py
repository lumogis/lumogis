# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Planning constants for photos sent to a model (LUM-1017).

One home for the numbers the LLM adapters (token estimate), ``chat_attachments.images_for_model``
(how many photos fit, how big a copy) and ``image_prepare`` (encoded ceiling) share. No imports,
so any of them can import it without a cycle.

``IMAGE_TOKENS`` are real-token planning figures per image part, by provider kind.

NOT MEASURED YET (LUM-1017 /verify-plan, 2026-11-24): the Pass 0 host had no vision model
pulled, so ``IMAGE_TOKENS["ollama"]`` and ``MODEL_IMAGE_LONG_EDGE_OLLAMA`` are the plan's
estimates. Whoever first pulls a vision model (``qwen2.5vl:3b`` / ``gemma3:4b``): send one
JPEG at 768, 1024 and 1568 px, read ``prompt_eval_count``, and set both here so one photo
fits 0.30 x 6144 tokens. The opt-in live check is
``tests/integration/test_chat_attachments_vision_live.py``.
"""

MAX_IMAGES_PER_REQUEST = 4
IMAGE_TOKENS: dict[str, int] = {"cloud": 1600, "ollama": 1300}
IMAGE_BUDGET_SHARE = 0.30
MODEL_IMAGE_LONG_EDGE_CLOUD = 1568
MODEL_IMAGE_LONG_EDGE_OLLAMA = 1024
# Encoded model copy ceiling: base64 adds a third, which keeps every part under Anthropic's
# 5 MB per-image limit.
MAX_IMAGE_PART_BYTES = 3_500_000
