# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The two model-based finders. Both load from local folders and never look anything up online.

Both libraries can swallow a failure and go on with fewer finds: Presidio skips a pattern that ran
out of time, GLiNER2 replaces a text it can't prepare by an empty one. Each only logs a warning, so
``_loud`` turns those warnings into errors. A shorter list must never look like a complete one.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

os.environ.setdefault("REGEX_TIMEOUT_SECONDS", "2")  # read by Presidio when it is imported

from rules import Span  # noqa: E402

LANGUAGES = {"en": "en_core_web_lg", "de": "de_core_news_lg"}
# Not used by Presidio's finders or by the leftover-word step; the marks are the same without.
UNUSED_PIPES = ("parser", "lemmatizer", "senter")


class EngineError(RuntimeError):
    """A finder went on after an internal failure."""


class _Listener(logging.Handler):
    def __init__(self, only: str | None) -> None:
        super().__init__(logging.WARNING)
        self.only = only
        self.thread = threading.get_ident()
        self.heard = False

    def emit(self, record: logging.LogRecord) -> None:
        # The template, not the message: a message can hold text.
        if record.thread == self.thread and (self.only is None or self.only in str(record.msg)):
            self.heard = True


@contextmanager
def _loud(
    logger_name: str, only: str | None = None, error: type[Exception] = EngineError
) -> Iterator[None]:
    logger, listener = logging.getLogger(logger_name), _Listener(only)
    logger.addHandler(listener)
    try:
        yield
    finally:
        logger.removeHandler(listener)
    if listener.heard:
        raise error(logger_name)


class Presidio:
    """Presidio's own finders on spaCy's word models; also provides the tagged words."""

    IGNORE = frozenset({"DATE_TIME", "NRP", "URL"})
    THRESHOLD = 0.35

    def __init__(self) -> None:
        import tldextract.tldextract as tld
        from presidio_analyzer import AnalyzerEngine
        from presidio_analyzer import RecognizerRegistry
        from presidio_analyzer.nlp_engine import NlpEngineProvider

        # The list of domain endings that ships inside the package, instead of a download.
        tld.TLD_EXTRACTOR = tld.TLDExtract(suffix_list_urls=(), cache_dir=None)
        self.nlp = NlpEngineProvider(
            nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": c, "model_name": m} for c, m in LANGUAGES.items()],
            }
        ).create_engine()
        for model in self.nlp.nlp.values():
            for pipe in UNUSED_PIPES:
                if pipe in model.pipe_names:
                    model.remove_pipe(pipe)
        registry = RecognizerRegistry(supported_languages=list(LANGUAGES))
        registry.load_predefined_recognizers(languages=list(LANGUAGES), nlp_engine=self.nlp)
        self.engine = AnalyzerEngine(
            registry=registry, nlp_engine=self.nlp, supported_languages=list(LANGUAGES)
        )

    def __call__(self, text: str, language: str) -> tuple[list[Span], object]:
        """The finds, and spaCy's tagged words for the leftover-word step."""
        with _loud("presidio-analyzer", "timed out", TimeoutError):
            artifacts = self.nlp.process_text(text, language)
            found = self.engine.analyze(
                text, language=language, score_threshold=self.THRESHOLD, nlp_artifacts=artifacts
            )
        spans = [(r.start, r.end, r.entity_type) for r in found if r.entity_type not in self.IGNORE]
        return spans, artifacts.tokens


class Gliner2:
    """``fastino/gliner2-privacy-filter-PII-multi`` (Apache-2.0), read from ``folder``."""

    LABELS = [
        "person", "address", "street_address", "city", "phone_number", "email", "username",
        "date_of_birth", "passport_number", "drivers_license_number", "government_id", "tax_id",
        "bank_account", "iban", "card_number", "account_id",
    ]  # fmt: skip
    THRESHOLD = 0.3

    def __init__(self, folder: Path) -> None:
        from gliner2 import GLiNER2

        if not (folder / "model.safetensors").is_file():
            raise FileNotFoundError("model folder is incomplete")
        self.model = GLiNER2.from_pretrained(str(folder))

    def __call__(self, text: str, language: str) -> list[Span]:
        with _loud("gliner2"):
            result = self.model.extract_entities(
                text,
                self.LABELS,
                threshold=self.THRESHOLD,
                include_confidence=True,
                include_spans=True,
            )
        return [
            (e["start"], e["end"], label.upper())
            for label, found in result["entities"].items()
            for e in found
        ]
