# Evaluation report: test split, pdf, fake

Raw output of `python -m digital_mailroom.tools.eval`, unchanged below the line.

- Commit: `0cdc514bed218fd502332ab09212ada17f6c8df8` (branch `feat/08-review-fixes`); code changes in the working tree: none
- Run: 2026-12-04T15:49:05Z to 2026-12-04T15:50:06Z
- Hardware: AMD Ryzen 7 9800X3D; Docker Desktop 29.6.2 on Windows 11 (WSL 2 VM, 16 vCPUs, 15 GB RAM); NVIDIA GeForce RTX 5070 Ti 16 GB, driver 621.24
- Corpus: `datasets/generated/manifest.jsonl`, SHA-256 `d89f5c8143049327c4bf91872fbbfab180eebdf901213620012d94e2f1bd7c54` (seed 20261115, `--count 80`)
- Per-document detail: [test-pdf-fake-detail.md](test-pdf-fake-detail.md)
- Commands (repository root, `.env` from `scripts/setup`):

```bash
export RABBITMQ_MANAGEMENT_PORT=25672 ACCOUNTING_PORT=28081
compose=(docker compose -p dm-docs-eval-test-pdf-fake -f compose.yaml -f compose.eval.yaml --profile tools)
"${compose[@]}" build tools worker-io worker-llm relay migrate
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm
"${compose[@]}" run --rm --no-deps --user 10001:10001 tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --split test --form pdf \
  --output datasets/generated/evaluation-test-pdf-fake.md
"${compose[@]}" down --volumes
```

---

# Digital Mailroom evaluation

Language model provider `fake`, models `fake`. Documents evaluated **21**.

Supplier account history: 5 earlier (dev) invoices of the evaluated sellers went through the pipeline before the run, not scored: 5 approved automatically, 0 approved by a reviewer after review, 0 not approved.

A document needs attention when it has a deliberate defect, the classification is wrong, or an extracted field differs from the manifest after normalization.

| Document type | Form | Field accuracy | Failures before export |
| --- | --- | ---: | ---: |
| invoice | pdf | 828/828 (100.0%) | 0 |
| trainee_request | pdf | 6/6 (100.0%) | 0 |

The first two policies are comparisons on the same run. They use the observed extraction and rule results. The full pipeline row shows actual approvals.

| Policy | Accurate approvals | Documents needing attention withheld | Correct documents withheld |
| --- | ---: | ---: | ---: |
| Extraction only | 16/21 (76.2%) | 0/5 (0.0%) | 0/16 (0.0%) |
| Extraction + rules | 16/16 (100.0%) | 5/5 (100.0%) | 0/16 (0.0%) |
| Extraction + rules + grounding (full pipeline) | 15/15 (100.0%) | 5/5 (100.0%) | 1/16 (6.2%) |

Deliberate defects. Withheld: the pipeline did not approve the document. Rule failed: the rule the defect breaks reported it.

| Defect | Rule | Documents | Withheld | Rule failed |
| --- | --- | ---: | ---: | ---: |
| bank_account_changed | `bank_account_changed` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| duplicate_number | `duplicate` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| future_issue_date | `issue_date` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| totals | `totals` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| trainee_course_mismatch | `trainee_registry` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |

| Stage | Documents | Mean seconds per document |
| --- | ---: | ---: |
| text | 21 | 0.158 |
| classify | 21 | 0.009 |
| extract | 21 | 0.009 |
| validate | 21 | 0.019 |

| Seconds per document (all stages) | Mean | p50 | p95 | Max |
| --- | ---: | ---: | ---: | ---: |
| 21 documents | 0.194 | 0.078 | 0.098 | 2.473 |
