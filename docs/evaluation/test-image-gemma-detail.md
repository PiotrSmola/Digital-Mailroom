<!-- Read-only query (docs/evaluation/diag.py) of the evaluation database of the run in test-image-gemma.md, before `down --volumes`. Documents that are correct and approved are left out. -->

# Per-document detail (test, image)

## invoice/image/0002-phone_hard.jpg (layout date_grid, defects ['bank_account_changed'])
- status NEEDS_REVIEW, approved False
- field `seller.address_line1`: expected `al. Glówna 406`, extracted `al. Główna 406`
- failed findings: bank_account_changed/None
- uncertain fields: issue_date, lines[1].name, lines[1].quantity, lines[1].unit, lines[1].vat_rate, place_of_issue

## invoice/image/0011-phone_hard.jpg (layout date_grid, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].name, lines[0].quantity, lines[0].unit, lines[0].vat_rate, payment.bank_account, payment.due_date, place_of_issue, seller.address_line1, seller.address_line2, seller.country_code, seller.name

## invoice/image/0017-phone_hard.jpg (layout itemized, defects ['duplicate_number'])
- status NEEDS_REVIEW, approved False
- field `lines[1].name`: expected `Roll-up reklamowy 85×200 cm z torbą`, extracted `Roll-up reklamowy 85x200 cm z torbą`
- failed findings: duplicate/already_received
- uncertain fields: seller.address_line1, seller.address_line2, seller.country_code, seller.nip

## invoice/image/0018-scan.jpg (layout date_grid, defects -)
- status EXPORTED, approved True
- field `lines[1].unit`: expected `m²`, extracted `m2`

## invoice/image/0019-phone.jpg (layout party_columns, defects -)
- status EXPORTED, approved True
- field `lines[2].name`: expected `Roll-up reklamowy 85×200 cm z torbą`, extracted `Roll-up reklamowy 85x200 cm z torbą`

## invoice/image/0020-phone_hard.jpg (layout itemized, defects -)
- status EXPORTED, approved True
- field `lines[1].unit`: expected `szt.`, extracted `szt`

## invoice/image/0025-phone.jpg (layout date_grid, defects -)
- status EXPORTED, approved True
- field `lines[2].name`: expected `Zbiór zadań egzaminacyjnych – kwalifikacje zawodowe`, extracted `Zbiór zadań egzaminacyjnych — kwalifikacje zawodowe`

## invoice/image/0036-scan.jpg (layout party_columns, defects ['totals'])
- status NEEDS_REVIEW, approved False
- failed findings: totals/gross_mismatch

## invoice/image/0043-phone.jpg (layout party_columns, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: number

## invoice/image/0050-phone_hard.jpg (layout date_grid, defects ['future_issue_date'])
- status NEEDS_REVIEW, approved False
- failed findings: issue_date/after_reference_date
- uncertain fields: sale_date

## invoice/image/0073-phone.jpg (layout party_columns, defects -)
- status NEEDS_REVIEW, approved False
- field `payment.bank_account`: expected `98857001691197979084149807`, extracted `98857001691197908414980700`
- failed findings: bank_account/checksum
- uncertain fields: lines[0].name, lines[0].quantity, lines[0].unit, lines[0].vat_rate

## trainee_request/image/0007-scan.jpg (layout form, defects ['unknown_trainee'])
- status NEEDS_REVIEW, approved False
- failed findings: trainee_registry/unknown_trainee

## trainee_request/image/0011-phone_hard.jpg (layout form, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: justification

