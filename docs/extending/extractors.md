# How to write a new extractor

An extractor turns one file type into text that Lumogis can search. It is the smallest change you can make to Core: one module and one test. No Protocol, factory branch or configuration is involved.

## The extractor

Add a module under `orchestrator/adapters/` and register your function with `@extractor(".ext")` from `config`. The simplest model is [`orchestrator/adapters/text_extractor.py`](../../orchestrator/adapters/text_extractor.py).

```python
# orchestrator/adapters/log_extractor.py

from config import extractor


@extractor(".log")
def extract_log(path: str) -> str:
    """Return the text of a log file."""
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()
```

The function takes a file path and returns one of:

- `str`: plain text. Start here.
- `list[DocElement]`: headings, paragraphs, list items and tables in reading order (`models/ingest.py`). See `adapters/docx_extractor.py`.
- `ExtractResult`: elements plus OCR page counts.

## Things that catch people out

- **Write the extension in lower case, with the dot** (`".epub"`, not `"EPUB"`). Lumogis looks up the file's suffix in lower case, so anything else is never matched.
- **Registering an extension twice silently replaces the earlier extractor.** Check that no other module claims your extension.
- **Modules are discovered, not listed.** `get_extractors()` in `config.py` imports every module in `adapters/`. If the import raises `ImportError` (for example a missing library), the module is skipped with only a debug message; run with `LOG_LEVEL=debug` to see it. Any other error raised while importing is not caught.
- **Dependencies:** ask in the issue or a Discussion before adding one. Lumogis is AGPL-3.0-only, so a new library needs a licence check. Add it to `orchestrator/requirements.txt`.

## The test

Put a test next to the existing ones; `orchestrator/tests/test_docx_extractor.py` is a fuller example. Build the sample file inside the test.

```python
# orchestrator/tests/test_log_extractor.py

from adapters.log_extractor import extract_log


def test_extract_log_returns_the_text(tmp_path):
    sample = tmp_path / "sample.log"
    sample.write_text("boiler serviced", encoding="utf-8")

    assert extract_log(str(sample)) == "boiler serviced"
```

Run it, then the full checks:

```bash
cd orchestrator && AUTH_ENABLED=false python -m pytest tests/test_log_extractor.py -q
cd .. && make lint && make test
```

Add the extension to the **Documents** row in `README.md` (a test checks that the row matches the extractors) and a line to `CHANGELOG.md` under `[Unreleased]`, then open a pull request. See [CONTRIBUTING.md](../../CONTRIBUTING.md).
