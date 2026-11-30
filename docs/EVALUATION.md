# Cloud evaluation

The November 30, 2026 run used synthetic documents on a shared four-vCPU Codex Cloud machine.
It exercised intake, PostgreSQL, the outbox, RabbitMQ, the workers and the validation rules.

## Corpus

The generator produced 150 files for 50 invoice records, with 50 examples of each form and 150
distinct invoice numbers. The test split contained 45 files. The generator inserted 30 deliberate
defects across the corpus. All file digests matched the manifest.

```bash
python -m digital_mailroom.tools.synth --count 50 --trainee-requests 0 --emails 0 \
  --vary-invoice-layouts --invoice-defects
```

## Held-out KSeF invoices

The XML parser matched all 626 fields across 15 invoices. The pipeline approved all 13 correct
invoices and sent both invoices with a deliberate defect for review. An extraction-only policy would
have approved all 15 because all 15 had structured data. The rules caught both defects.

## Held-out PDF layouts

With the expected extraction supplied by the fixture provider, all 15 PDFs reached validation.
The validator grounded and approved the 13 correct invoices and withheld both invoices with
deliberate defects. This run checks the visible PDF text, grounding and validation against the
date grid and labelled party columns. The live model results are below.

## Live model on CPU

Qwen3-VL 2B ran in llama.cpp from the Docker Model Runner `ai/qwen3-vl:2B-UD-Q4_K_XL`
weights. The run used an 8,192-token context and 1,280-pixel image size limit. The application used
the existing LM Studio provider against the OpenAI-compatible endpoint.

| Example | Correct fields | Pipeline outcome | Time across stages |
| --- | ---: | --- | ---: |
| `invoice/pdf/0000.pdf` | 0 / 47 | Review after the model returned data that failed schema validation | 574 s |
| `invoice/image/0000-scan.jpg` | 45 / 50 | Review after one model correction and business validation | 796 s |

The initial Gemma 4 12B Q4_K_M run hit the classification and extraction time limits. A second
run used an 8,192-token context with reasoning disabled and processed the PDF from its visible
text layer. Extraction matched all 47 fields and the pipeline approved the invoice. The measured
stages took 1,352 seconds, including 117 seconds for classification and 1,232 for extraction.
These results cover individual samples under the available CPU load.

In a separate evidence comparison, the extraction was held fixed at the scan's expected values.
Tesseract evidence, a fresh Qwen3-VL transcript, and the two sources combined each supported
approval of that invoice. The comparison checks the evaluator's transcription and validation paths.

## Delivery

An authenticated upload of an approved KSeF fixture reached the Laravel receiver over the signed
webhook. The worker recorded HTTP 201 and `EXPORTED`, and the invoice appeared in the receiver’s
list. The Laravel suite passed all 67 tests.

Two Chromium tests used the production panel through nginx. They covered login, upload, status
updates over WebSocket, logout and downloading approved invoices as CSV and XML.
The mock-backed Chromium suite passed 41 functional and accessibility tests. Twelve optional
screenshot scenarios were skipped. All 975 frontend tests passed.

[Run the evaluator](../backend/src/digital_mailroom/tools/eval/README.md)
