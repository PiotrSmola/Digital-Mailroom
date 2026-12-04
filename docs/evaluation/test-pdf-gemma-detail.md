<!-- Read-only query (docs/evaluation/diag.py) of the evaluation database of the run in test-pdf-gemma.md, before `down --volumes`. Documents that are correct and approved are left out. -->

# Per-document detail (test, pdf)

## invoice/pdf/0002.pdf (layout date_grid, defects ['bank_account_changed'])
- status NEEDS_REVIEW, approved False
- field `seller.address_line1`: expected `al. Glówna 406`, extracted `al. Główna 406`
- failed findings: bank_account_changed/None
- uncertain fields: seller.address_line1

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

## invoice/pdf/0073.pdf (layout party_columns, defects -)
- status NEEDS_REVIEW, approved False
- field `payment.bank_account`: expected `98857001691197979084149807`, extracted `98857001691197908414980700`
- failed findings: bank_account/checksum

## trainee_request/pdf/0004.pdf (layout form, defects ['trainee_course_mismatch'])
- status NEEDS_REVIEW, approved False
- field `request_kind`: expected `date_change`, extracted `other`
- failed findings: trainee_registry/not_enrolled

