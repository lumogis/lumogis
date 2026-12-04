# ADR-286: Default local chat model: keep llama3.2:3b, 8B stays opt-in
**Status:** Finalised
**Created:** 2026-11-23
**Last updated:** 2026-12-03
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1008) as a recommendation; Thomas chose keep (exploration Option A, 2026-11-20); finalised by /verify-plan --headless
**Linear:** [LUM-1008](https://linear.app/lumogis/issue/LUM-1008/compare-the-default-local-model-llama323b-against-an-8b-model)
**Plan:** `.cursor/plans/LUM-1008-default-local-model-comparison.plan.md`
**Exploration:** `.cursor/explorations/LUM-1008-default_local_model.md`
**Draft mirror:** `.cursor/adrs/LUM-1008-default_local_model.md`
**Results:** `docs/private/benchmarks/lum-1008-default-model.md` (private; the measurement harness is `scripts/eval/default_model_eval.py`)

## Context
A Release install pulls one chat model, `llama3.2:3b` (`orchestrator/docker-entrypoint.sh` `OLLAMA_EXTRA_MODELS`; `config/models.yaml` `llama`). Every background task defaults to it (ADR 241). The 3B model showed quality problems in the 0.14 release work: a wrong answer from retrieved excerpts (LUM-1006) and unusable entity JSON (fixed in code in 0.14.2). The obvious alternative is `llama3.1:8b`, which Thomas's own machines run. The install promises an 8 GB minimum, and since ADR 283 Ollama runs every model at `OLLAMA_CONTEXT_LENGTH=8192`.

Measured in this run on `ollama/ollama:0.20.3`, CPU only, context 8192, from Ollama's own load-time check: `llama3.2:3b` needs **2.7 GiB**, and `llama3.1:8b` needs **5.3 GiB** (downloads 2.0 GB and 4.9 GB). With the stack, the embedder, the STT sidecar and an OS, an 8 GB machine leaves roughly 4–5 GiB, so Ollama refuses the 8B model (HTTP 500). The household-question accuracy, entity-extraction stability and CPU answer times were **not** measured (see the exploration's gap table).

## Decision
Keep `llama3.2:3b` as the default local chat model and keep the 8 GB minimum. `llama3.1:8b` (and `qwen2.5:7b`) stay **opt-in**: pulled from Settings → Models, and routed to chosen tasks with ADR 241's `tasks:` table. Do not choose the model by memory at install time. The outstanding household test compares three arms: 3B, `llama3.1:8b`, and one 4B-class model in the 3B memory class. The default changes only if a model in the 8 GB memory class clearly beats 3B, or Thomas raises the minimum.

## Alternatives Considered
- **Switch to `llama3.1:8b` and raise the minimum to ~12–16 GB:** it fails today's 8 GB promise with a hard load refusal, it is roughly 3–4× slower per token on CPU, and its quality gain is unmeasured.
- **Choose by memory at install:** memory at first start is not memory later (Docker Desktop limits, graph +2 GB, STT). It splits the product in two for support and release proof. An offer in Settings or the first run does the same job more simply.
- **A newer 4B-class model (Qwen3 / Qwen3.5 4B, Gemma 3/4 4B):** plausible inside the 8 GB class, but unmeasured, and Qwen3's thinking mode needs handling. It joins the test.
- **`qwen2.5:7b` as the default:** it is in the 8B memory class, so it is ruled out for the same reason.
Full detail: `.cursor/explorations/LUM-1008-default_local_model.md`.

## Consequences
- Easier: no change to installs, downloads, release smoke (LUM-997) or the ADR 151 judge's reference class (LUM-947). Households with more memory already have a path to a bigger model.
- Harder: answer quality on the default stays bounded by a 3B model. Quality work has to come from code: prompt shape (LUM-1006), structured output (LUM-975), extraction hygiene (LUM-1007).
- Open risk on the current default: ADR 283 projects about 230 s to first token for a ~7k-token prompt with 3B on a shared Ryzen VM, close to the 300 s Ollama timeout. That figure is unmeasured; the `prefill` mode of the runbook measures it (carried in LUM-352 since 2026-12-03).
- Docs can state the measured 2.7 GiB the chat model takes next to the 8 GB minimum.

## Revisit conditions
- The household test shows a model in the 3B memory class (≤ ~3.5 GiB at context 8192) answering the four household questions better and producing steadier extraction JSON than 3B. Switch to it under a new ADR amending ADR 241.
- Thomas raises the stated minimum to 16 GB, or GPU households become the main persona. Option B reopens.
- `OLLAMA_CONTEXT_LENGTH`'s default changes (ADR 283), or Ollama gains KV-cache quantisation on by default: re-measure both models' load requirements.
- Measured 3B time to first token on a ~7k-token prompt exceeds the 300 s timeout on the reference hardware.

## Status history
- 2026-11-23: Draft created by /explore --headless (LUM-1008)
- 2026-11-24: Finalised by /verify-plan — implementation confirmed the decision: no default changed (`docker-entrypoint.sh`, `.env.example`, `docker/release/example.env`, `docker-compose.yml` and the `models.yaml` keys are untouched); the quick start states the chat model's memory and the opt-in route to a bigger model; the measurement harness (`scripts/eval/default_model_eval.py`, plus `--max-tokens` and `strip_think` in `chat_injection_eval.py`) is built and unit-tested. **Not yet measured:** the implementing host had 3.85 GiB available (under the plan's 4.2 GiB floor for the 3B arm) with the dev stack running, so no arm ran. None of the revisit conditions below has been tested; the attended runbook in the results file does that, and LUM-1008 stays open until it has run.
- 2026-12-03: LUM-1008 closed by /verify-plan at Thomas's request. The decision stands (keep `llama3.2:3b`, 8B opt-in). Still unmeasured: the attended runbook was never run, so no revisit condition has been tested. Evidence posted on LUM-1008 instead: the load requirements above; 3B answered the four household questions 12/12 with the shipped LUM-1006 wording (injected text, CPU, context 4096, 3 runs each, 4.9–6.0 s mean); and in LUM-1054's live test `llama3.1:8b` copied an earlier answer less often than 3B when an unrelated block was present, but still did so with no block. The remaining runbook work moved to open issues: the quality arms (3B, a 4B-class model, 8B, plus a repeated-question row) to LUM-1045 (the models page that will recommend a model), and the 3B memory and long-prompt timing figures plus `OLLAMA_KV_CACHE_TYPE=q8_0` to LUM-352.
