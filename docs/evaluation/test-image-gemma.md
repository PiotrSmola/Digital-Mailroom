# Evaluation report: test split, image, gemma

Raw output of `python -m digital_mailroom.tools.eval`, unchanged below the line.

- Commit: `0cdc514bed218fd502332ab09212ada17f6c8df8` (branch `feat/08-review-fixes`); code changes in the working tree: one: `tools/eval/vision.py` retries an HTTP 500 of the transcription request (`max_retries=2`), committed together with this report
- Run: 2026-12-04T16:44:36Z to 2026-12-04T16:53:39Z
- Hardware: AMD Ryzen 7 9800X3D; Docker Desktop 29.6.2 on Windows 11 (WSL 2 VM, 16 vCPUs, 15 GB RAM); NVIDIA GeForce RTX 5070 Ti 16 GB, driver 621.24
- Model: `gemma4:12b-it-qat` (Gemma 4 12B QAT) in Ollama 0.40.17 (`ollama/ollama:0.40.17`), in Docker on the GPU, context 32768
- Corpus: `datasets/generated/manifest.jsonl`, SHA-256 `d89f5c8143049327c4bf91872fbbfab180eebdf901213620012d94e2f1bd7c54` (seed 20261115, `--count 80`)
- Per-document detail: [test-image-gemma-detail.md](test-image-gemma-detail.md)
- Commands (repository root, `.env` from `scripts/setup`):

```bash
export RABBITMQ_MANAGEMENT_PORT=25672 ACCOUNTING_PORT=28081 EVAL_MODEL=gemma4:12b-it-qat
compose=(docker compose -p dm-docs-eval-test-image-gemma -f compose.yaml -f compose.eval.yaml -f compose.eval.ollama.yaml --profile tools --profile ollama)
"${compose[@]}" build tools worker-io worker-llm relay migrate
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm ollama
"${compose[@]}" run --rm --no-deps --user 10001:10001 tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --split test --form image --timeout 3600 \
  --output datasets/generated/evaluation-test-image-gemma.md
"${compose[@]}" down --volumes
```

---

# Digital Mailroom evaluation

Language model provider `ollama`, models `gemma4:12b-it-qat`. Documents evaluated **22**.

Supplier account history: 5 earlier (dev) invoices of the evaluated sellers went through the pipeline before the run, not scored: 3 approved automatically, 2 approved by a reviewer after review, 0 not approved.

A document needs attention when it has a deliberate defect, the classification is wrong, or an extracted field differs from the manifest after normalization.

| Document type | Form | Field accuracy | Failures before export |
| --- | --- | ---: | ---: |
| invoice | image | 821/828 (99.2%) | 0 |
| trainee_request | image | 12/12 (100.0%) | 0 |

The first two policies are comparisons on the same run. They use the observed extraction and rule results. The full pipeline row shows actual approvals.

| Policy | Accurate approvals | Documents needing attention withheld | Correct documents withheld |
| --- | ---: | ---: | ---: |
| Extraction only | 12/22 (54.5%) | 0/10 (0.0%) | 0/12 (0.0%) |
| Extraction + rules | 12/16 (75.0%) | 6/10 (60.0%) | 0/12 (0.0%) |
| Extraction + rules + grounding (full pipeline) | 9/13 (69.2%) | 6/10 (60.0%) | 3/12 (25.0%) |

Deliberate defects. Withheld: the pipeline did not approve the document. Rule failed: the rule the defect breaks reported it.

| Defect | Rule | Documents | Withheld | Rule failed |
| --- | --- | ---: | ---: | ---: |
| bank_account_changed | `bank_account_changed` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| duplicate_number | `duplicate` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| future_issue_date | `issue_date` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| totals | `totals` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| unknown_trainee | `trainee_registry` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |

| Stage | Documents | Mean seconds per document |
| --- | ---: | ---: |
| text | 22 | 2.983 |
| classify | 22 | 1.346 |
| extract | 22 | 9.215 |
| validate | 22 | 0.020 |

| Seconds per document (all stages) | Mean | p50 | p95 | Max |
| --- | ---: | ---: | ---: | ---: |
| 22 documents | 13.563 | 13.275 | 17.523 | 17.523 |
