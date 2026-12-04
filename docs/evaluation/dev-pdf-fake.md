# Evaluation report: dev split, pdf, fake

Raw output of `python -m digital_mailroom.tools.eval`, unchanged below the line.

- Commit: `0cdc514bed218fd502332ab09212ada17f6c8df8` (branch `feat/08-review-fixes`); code changes in the working tree: none
- Run: 2026-12-04T15:54:08Z to 2026-12-04T15:55:46Z
- Hardware: AMD Ryzen 7 9800X3D; Docker Desktop 29.6.2 on Windows 11 (WSL 2 VM, 16 vCPUs, 15 GB RAM); NVIDIA GeForce RTX 5070 Ti 16 GB, driver 621.24
- Corpus: `datasets/generated/manifest.jsonl`, SHA-256 `d89f5c8143049327c4bf91872fbbfab180eebdf901213620012d94e2f1bd7c54` (seed 20261115, `--count 80`)
- Commands (repository root, `.env` from `scripts/setup`):

```bash
export RABBITMQ_MANAGEMENT_PORT=25672 ACCOUNTING_PORT=28081
compose=(docker compose -p dm-docs-eval-dev-pdf-fake -f compose.yaml -f compose.eval.yaml --profile tools)
"${compose[@]}" build tools worker-io worker-llm relay migrate
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm
"${compose[@]}" run --rm --no-deps --user 10001:10001 tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --split dev --form pdf \
  --output datasets/generated/evaluation-dev-pdf-fake.md
"${compose[@]}" down --volumes
```

---

# Digital Mailroom evaluation

Language model provider `fake`, models `fake`. Documents evaluated **67**.

A document needs attention when it has a deliberate defect, the classification is wrong, or an extracted field differs from the manifest after normalization.

| Document type | Form | Field accuracy | Failures before export |
| --- | --- | ---: | ---: |
| invoice | pdf | 2695/2695 (100.0%) | 0 |
| trainee_request | pdf | 42/42 (100.0%) | 0 |

The first two policies are comparisons on the same run. They use the observed extraction and rule results. The full pipeline row shows actual approvals.

| Policy | Accurate approvals | Documents needing attention withheld | Correct documents withheld |
| --- | ---: | ---: | ---: |
| Extraction only | 50/67 (74.6%) | 0/17 (0.0%) | 0/50 (0.0%) |
| Extraction + rules | 50/50 (100.0%) | 17/17 (100.0%) | 0/50 (0.0%) |
| Extraction + rules + grounding (full pipeline) | 50/50 (100.0%) | 17/17 (100.0%) | 0/50 (0.0%) |

Deliberate defects. Withheld: the pipeline did not approve the document. Rule failed: the rule the defect breaks reported it.

| Defect | Rule | Documents | Withheld | Rule failed |
| --- | --- | ---: | ---: | ---: |
| due_date | `due_date` | 2 | 2/2 (100.0%) | 2/2 (100.0%) |
| foreign_buyer_nip | `buyer_organization` | 2 | 2/2 (100.0%) | 2/2 (100.0%) |
| future_issue_date | `issue_date` | 2 | 2/2 (100.0%) | 2/2 (100.0%) |
| seller_nip | `seller_nip` | 3 | 3/3 (100.0%) | 3/3 (100.0%) |
| totals | `totals` | 3 | 3/3 (100.0%) | 3/3 (100.0%) |
| unknown_course | `trainee_registry` | 2 | 2/2 (100.0%) | 2/2 (100.0%) |
| unknown_trainee | `trainee_registry` | 3 | 3/3 (100.0%) | 3/3 (100.0%) |

| Stage | Documents | Mean seconds per document |
| --- | ---: | ---: |
| text | 67 | 0.056 |
| classify | 67 | 0.012 |
| extract | 67 | 0.009 |
| validate | 67 | 0.019 |

| Seconds per document (all stages) | Mean | p50 | p95 | Max |
| --- | ---: | ---: | ---: | ---: |
| 67 documents | 0.095 | 0.079 | 0.122 | 0.986 |
