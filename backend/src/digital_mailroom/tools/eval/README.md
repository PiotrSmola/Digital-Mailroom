# Pipeline evaluation

The evaluator submits one split and one form of a generated corpus through normal intake,
waits for the relay and workers, and compares every document with its manifest entry. Use a
dedicated Compose project for each form, so the PDF, image and XML versions of an invoice
never share a database.

Before the first document the evaluator:

- refuses a database that already holds documents (users and the trainee roster are fine);
- checks the manifest file digests;
- loads the demo trainee roster (`tools/synth/trainees.py`), so trainee requests are
  checked against it as in the demo stack;
- for the test split, builds the supplier history the way production does: the clean
  dev-split invoices of the sellers that also appear in the test split go through the
  same pipeline first. One the pipeline approves counts as it is; one it sends to review
  is approved by an evaluation reviewer through the review `approve` action, with the
  manifest's values (a careful person's correction). The supplier checks
  (`review/bank_history.py`, trust on first use: every approved invoice counts) then let a
  returning supplier's known account pass and catch a changed one
  (`bank_account_changed`). These history invoices are not scored; the report says how
  many were approved automatically, after review, or not at all.

All documents are submitted at one fixed reference date. Use the same date as the
generator if you changed its default.

Approved invoices are exported to the evaluation project's own `accounting-mock` (the
overlay starts it with `worker-io`), never to a configured destination. A delivered
export keeps an invoice approved; a failing one would turn it `FAILED` after the retries
and take it out of the supplier history during the run (the report counts such losses).
Projects running side by side need their own `ACCOUNTING_PORT` and
`RABBITMQ_MANAGEMENT_PORT`, which `compose.yaml` publishes on 127.0.0.1.

## 1. Generate the corpus

The overlay mounts `datasets/generated` for the `fake` provider, so write the corpus there
(or set `EVAL_DATASET_DIR` to another directory under `datasets/` and change the manifest
path below). About 270 files: 80 invoice records in three forms, 15 trainee requests and
15 e-mails; images rotate through all three degradation profiles.

```bash
docker compose --profile tools run --rm tools python -m digital_mailroom.tools.synth \
  --out datasets/generated --clean --count 80 --trainee-requests 15 --emails 15 \
  --vary-invoice-layouts --invoice-defects --image-profiles scan,phone,phone_hard
```

`--invoice-defects` labels about one invoice in five of each split with a defect and lets
some test invoices come from a returning dev seller (see the generator README). Each defect
breaks one rule, and the report shows whether that rule caught it.

## 2. Evaluate with the `fake` provider

From the repository root with `.env` configured (the secrets; the overlay sets the
provider from `EVAL_LLM_PROVIDER`, default `fake`). For XML:

```bash
compose=(docker compose -p mailroom-eval-xml -f compose.yaml -f compose.eval.yaml --profile tools)
"${compose[@]}" build tools
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm
"${compose[@]}" run --rm --no-deps --user 10001:10001 tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --form ksef_xml \
  --output datasets/generated/evaluation-xml.md
"${compose[@]}" down --volumes
```

For the other forms choose a fresh project name and pass `--form pdf`, `--form image` or
`--form eml`. Build the `tools` image in its own step: `run --build` prints the build log
to standard output. The report goes to `--output`; progress and application logs go to
standard error. Without `--output` the report is printed on standard output, so
`> evaluation-xml.md` works too (use that on Linux when `./datasets` belongs to
`TOOLS_UID` and user 10001 cannot write it).

With `fake` the provider answers from the manifest, so the extraction accuracy only checks
the pipeline and the fixture wiring; validation, grounding and the rules run for real.

## 3. Evaluate with a model in Docker (Ollama, GPU)

`compose.eval.ollama.yaml` adds the `ollama` service (profile `ollama`, the GPU reservation
of `compose.yaml`) to the evaluation project, points the workers and the tools at
`http://ollama:11434/v1` and sets the model from `EVAL_MODEL`. It mounts an existing model
volume read-only, by default `digital-mailroom_ollama_models` of the main project, so
nothing is downloaded. Pull the model there once
(`docker compose --profile ollama exec ollama ollama pull gemma4:12b-it-qat`). The volume is
external, so `down --volumes` leaves it alone. Only one 12B model fits in 16 GB of GPU
memory: no other Ollama may have a model loaded during the run (`ollama ps` in it shows
none).

```bash
export EVAL_MODEL=gemma4:12b-it-qat            # an Ollama tag present in the volume
# export OLLAMA_MODELS_VOLUME=<volume>          # another volume holding the model
compose=(docker compose -p mailroom-eval-pdf-gemma -f compose.yaml -f compose.eval.yaml
         -f compose.eval.ollama.yaml --profile ollama --profile tools)
"${compose[@]}" build tools
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm ollama
"${compose[@]}" run --rm --no-deps --user 10001:10001 tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --form pdf --timeout 3600 \
  --output datasets/generated/evaluation-pdf-gemma.md
"${compose[@]}" down --volumes
```

The report names the provider and the models the classify and extract stages recorded.
Slow models may need more time per request or stage: set `LLM_REQUEST_TIMEOUT_SECONDS`,
`STAGE_TIMEOUT_CLASSIFY` or `STAGE_TIMEOUT_EXTRACT` (and the worker's
`stop_grace_period`, see `compose.yaml`) in the environment of the command. LM Studio on
the host works with the base overlay and `EVAL_LLM_PROVIDER=lmstudio`
(`LMSTUDIO_BASE_URL`, `LLM_TEXT_MODEL`, `LLM_VISION_MODEL` from `.env`).

## 4. Evidence comparison for images (`--compare-ocr`)

For each image the evaluator asks the model for one more plain transcription, then re-runs
the validate stage on the stored extraction with three kinds of evidence: the Tesseract
text the pipeline used (the full pipeline row), the model transcript alone, and both
combined. Classification and extraction stay the same for all three.

With a model in the pipeline, add `--compare-ocr` to the image command of section 3. To
hold the extraction fixed at the manifest values and vary only the evidence, run the
pipeline on `fake` and let Ollama transcribe:

```bash
export EVAL_MODEL=gemma4:12b-it-qat EVAL_LLM_PROVIDER=fake
compose=(docker compose -p mailroom-eval-image-evidence -f compose.yaml -f compose.eval.yaml
         -f compose.eval.ollama.yaml --profile ollama --profile tools)
"${compose[@]}" build tools
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm ollama
"${compose[@]}" run --rm --no-deps --user 10001:10001 tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --form image \
  --compare-ocr --transcription-provider ollama \
  --output datasets/generated/evaluation-image-evidence.md
"${compose[@]}" down --volumes
```

## The report

- Field accuracy by document type and form (matching fields over the union of expected
  and extracted fields; a misclassified document scores 0).
- Three approval policies on the same run, named as in the plan: extraction only (every
  extracted document approved), extraction + rules (every rule passed), and extraction +
  rules + grounding, the full pipeline's actual approvals. Each row gives accurate
  approvals, documents needing attention that were withheld, and correct documents
  withheld without need. A document needs attention when it carries a deliberate defect,
  is misclassified or has a wrong field.
- One row per deliberate defect: the rule it breaks, how many such documents were withheld
  and how many times that rule reported it.
- Seconds per stage (summed over retries) and per document: mean, p50, p95 and maximum.
