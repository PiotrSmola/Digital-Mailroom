# Evaluation report: dev split, image, fake

Raw output of `python -m digital_mailroom.tools.eval`, unchanged below the line.

- Commit: `0cdc514bed218fd502332ab09212ada17f6c8df8` (branch `feat/08-review-fixes`); code changes in the working tree: none
- Run: 2026-12-04T15:55:46Z to 2026-12-04T16:01:03Z
- Hardware: AMD Ryzen 7 9800X3D; Docker Desktop 29.6.2 on Windows 11 (WSL 2 VM, 16 vCPUs, 15 GB RAM); NVIDIA GeForce RTX 5070 Ti 16 GB, driver 621.24
- Corpus: `datasets/generated/manifest.jsonl`, SHA-256 `d89f5c8143049327c4bf91872fbbfab180eebdf901213620012d94e2f1bd7c54` (seed 20261115, `--count 80`)
- Per-document detail: [dev-image-fake-detail.md](dev-image-fake-detail.md)
- Commands (repository root, `.env` from `scripts/setup`):

```bash
export RABBITMQ_MANAGEMENT_PORT=25672 ACCOUNTING_PORT=28081
compose=(docker compose -p dm-docs-eval-dev-image-fake -f compose.yaml -f compose.eval.yaml --profile tools)
"${compose[@]}" build tools worker-io worker-llm relay migrate
"${compose[@]}" up --detach --build --wait migrate relay worker-io worker-llm
"${compose[@]}" run --rm --no-deps --user 10001:10001 tools python -m digital_mailroom.tools.eval \
  --manifest datasets/generated/manifest.jsonl --split dev --form image \
  --output datasets/generated/evaluation-dev-image-fake.md
"${compose[@]}" down --volumes
```

---

# Digital Mailroom evaluation

Language model provider `fake`, models `fake`. Documents evaluated **65**.

A document needs attention when it has a deliberate defect, the classification is wrong, or an extracted field differs from the manifest after normalization.

| Document type | Form | Field accuracy | Failures before export |
| --- | --- | ---: | ---: |
| invoice | image | 2695/2695 (100.0%) | 0 |
| trainee_request | image | 30/30 (100.0%) | 0 |

The first two policies are comparisons on the same run. They use the observed extraction and rule results. The full pipeline row shows actual approvals.

| Policy | Accurate approvals | Documents needing attention withheld | Correct documents withheld |
| --- | ---: | ---: | ---: |
| Extraction only | 51/65 (78.5%) | 0/14 (0.0%) | 0/51 (0.0%) |
| Extraction + rules | 51/51 (100.0%) | 14/14 (100.0%) | 0/51 (0.0%) |
| Extraction + rules + grounding (full pipeline) | 38/38 (100.0%) | 14/14 (100.0%) | 13/51 (25.5%) |

Deliberate defects. Withheld: the pipeline did not approve the document. Rule failed: the rule the defect breaks reported it.

| Defect | Rule | Documents | Withheld | Rule failed |
| --- | --- | ---: | ---: | ---: |
| due_date | `due_date` | 2 | 2/2 (100.0%) | 2/2 (100.0%) |
| foreign_buyer_nip | `buyer_organization` | 2 | 2/2 (100.0%) | 2/2 (100.0%) |
| future_issue_date | `issue_date` | 2 | 2/2 (100.0%) | 2/2 (100.0%) |
| seller_nip | `seller_nip` | 3 | 3/3 (100.0%) | 3/3 (100.0%) |
| totals | `totals` | 3 | 3/3 (100.0%) | 3/3 (100.0%) |
| trainee_course_mismatch | `trainee_registry` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |
| unknown_course | `trainee_registry` | 1 | 1/1 (100.0%) | 1/1 (100.0%) |

| Stage | Documents | Mean seconds per document |
| --- | ---: | ---: |
| text | 65 | 3.051 |
| classify | 65 | 0.015 |
| extract | 65 | 0.012 |
| validate | 65 | 0.020 |

| Seconds per document (all stages) | Mean | p50 | p95 | Max |
| --- | ---: | ---: | ---: | ---: |
| 65 documents | 3.098 | 3.057 | 3.578 | 4.304 |
