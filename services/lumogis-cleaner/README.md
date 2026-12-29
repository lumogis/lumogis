# lumogis-cleaner

Finds names, numbers and addresses in a text and answers with their positions. Core will use it to
hide personal details before anything goes to an online AI. It changes nothing itself, keeps
nothing, and has no way to the internet.

It is optional: the privacy level Online AI, cleaned uses it to hide names and numbers before a question goes online. Admins turn it on as
described in [Turn on the text cleaner](../../docs/deployment/quickstart.md#turn-on-the-text-cleaner).

## What it runs

| File | Job |
| --- | --- |
| `main.py` | HTTP: size limits, one text at a time, one deadline, no text in any log or error |
| `detect.py` | Joins what every part found into one sorted list without overlaps |
| `rules.py` | Our own patterns: bank details, cards, plates, dates of birth, Australian and German numbers |
| `household.py` | The names and places the caller sends along, one typing mistake allowed |
| `engines.py` | Presidio with the large English and German spaCy models, and a GLiNER2 privacy model |

## HTTP

`GET /health`: 200 `{"status":"ok",…}`, or 503 with `loading` (up to three minutes after a start) or
`failed`.

`POST /v1/detect`:

```json
{"text": "Ring Anna on 0400 000 000", "language": "auto", "names": ["Anna Example"], "terms": []}
```

`text` holds 1 to 20,000 characters, `names` (people) and `terms` (places, organisations) up to 5,000
entries each. The answer is `{"items": [{"start", "end", "type", "unsure"}], "language", "detector"}`.
Positions count Unicode characters as Python does. `unsure` marks a word that no part recognised and
that is hidden only to be safe.

A 200 means that every part looked at the whole text. Anything else is a refusal with one `code`:
`invalid`, `too_long`, `loading`, `busy`, `timeout` or `detector_failed`. There is no partial answer.

There is no login. The service must stay on its own internal network (`cleaner`), which only Core
shares; never publish its port.

## Tests

```bash
make test-cleaner         # rules, merging, HTTP and logs, without the models
make test-cleaner-image   # the same inside the image
```

`orchestrator/tests/test_cleaner_container.py` checks a built image with its real models: it can't
reach the internet, its logs stay free of text, and it fits in its memory limit. Set
`LUMOGIS_CLEANER_IMAGE` to run it.

## Changing a package or a model

Edit `requirements.in`, then run `./lock.sh` (needs [uv](https://docs.astral.sh/uv/)). Models are
fetched in the `Dockerfile` at a fixed revision with a checksum each. After either change, measure
again before publishing. `lock.sh` also raises other packages that have no fixed version in
`requirements.in`, so look at the difference, and measure again when `regex` or a model package moved.
