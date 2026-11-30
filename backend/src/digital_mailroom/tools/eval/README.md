# Pipeline evaluation

Use a dedicated Compose project for each document form so the PDF, image and XML versions of an
invoice never share a database. The evaluator requires an empty database. It checks the manifest
file digests, submits the selected split at one fixed reference date through normal intake, and
waits for the relay and workers. Use the same reference date as the generator if you changed its
default.

From the repository root with a local `.env` already configured, run the following for XML.
The generated dataset lives under `datasets/generated`. Set `EVAL_DATASET_DIR=examples` and change
the manifest path to smoke-test against the committed examples.

```bash
compose=(docker compose -p mailroom-eval-xml -f compose.yaml -f compose.eval.yaml)
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm
"${compose[@]}" --profile tools run --build --rm --no-deps --user 10001:10001 \
  tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --form ksef_xml > evaluation-xml.md
"${compose[@]}" down --volumes
```

For other forms, choose a fresh project name and pass `--form pdf`, `--form image`, or
`--form eml`. With a configured LM Studio or Ollama, use its regular environment settings. With
`LLM_PROVIDER=fake` the provider uses the manifest answers, so measured extraction accuracy is
only a check of the pipeline and fixture wiring.

The report compares extraction-only approvals, approvals based on the extracted values and
recorded rules, and actual pipeline approvals. It includes field accuracy by type and form,
attention withheld and unnecessary review counts, and elapsed time summed per document stage
including retries. The first two policies are comparisons using the same extraction. For an image corpus with
a real vision model, add `--compare-ocr` to make one extra transcription per extracted image.
The report compares the original Tesseract evidence with the model transcript alone and with
both sources combined. It keeps the same classification and extraction for all three policies.
