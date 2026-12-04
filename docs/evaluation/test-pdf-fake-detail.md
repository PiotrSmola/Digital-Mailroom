<!-- Read-only query (docs/evaluation/diag.py) of the evaluation database of a repeat of the run in test-pdf-fake.md with the same commit and corpus, whose report tables were identical, before `down --volumes`. Documents that are correct and approved are left out. -->

# Per-document detail (test, pdf)

## invoice/pdf/0002.pdf (layout date_grid, defects ['bank_account_changed'])
- status NEEDS_REVIEW, approved False
- failed findings: bank_account_changed/None

## invoice/pdf/0017.pdf (layout itemized, defects ['duplicate_number'])
- status NEEDS_REVIEW, approved False
- failed findings: duplicate/already_received

## invoice/pdf/0036.pdf (layout party_columns, defects ['totals'])
- status NEEDS_REVIEW, approved False
- failed findings: totals/gross_mismatch

## invoice/pdf/0050.pdf (layout date_grid, defects ['future_issue_date'])
- status NEEDS_REVIEW, approved False
- failed findings: issue_date/after_reference_date

## invoice/pdf/0065.pdf (layout itemized, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].unit

## trainee_request/pdf/0004.pdf (layout form, defects ['trainee_course_mismatch'])
- status NEEDS_REVIEW, approved False
- failed findings: trainee_registry/not_enrolled

