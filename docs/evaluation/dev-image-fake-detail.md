<!-- Read-only query (docs/evaluation/diag.py) of the evaluation database of a repeat of the run in dev-image-fake.md with the same commit and corpus, whose report tables were identical, before `down --volumes`. Documents that are correct and approved are left out. -->

# Per-document detail (dev, image)

## invoice/image/0000-scan.jpg (layout basic, defects ['totals'])
- status NEEDS_REVIEW, approved False
- failed findings: totals/gross_mismatch

## invoice/image/0001-phone.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: issue_date

## invoice/image/0005-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].unit, lines[1].unit

## invoice/image/0006-scan.jpg (layout service, defects ['seller_nip'])
- status NEEDS_REVIEW, approved False
- failed findings: seller_nip/checksum

## invoice/image/0014-phone_hard.jpg (layout basic, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].unit, lines[2].unit, seller.address_line2, seller.country_code

## invoice/image/0015-scan.jpg (layout ledger, defects ['foreign_buyer_nip'])
- status NEEDS_REVIEW, approved False
- failed findings: buyer_organization/not_organization

## invoice/image/0023-phone_hard.jpg (layout service, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: buyer.name

## invoice/image/0024-scan.jpg (layout basic, defects ['future_issue_date'])
- status NEEDS_REVIEW, approved False
- failed findings: issue_date/after_reference_date

## invoice/image/0028-phone.jpg (layout basic, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].name, lines[0].quantity, lines[0].unit, lines[0].vat_rate, lines[1].name, lines[1].quantity, lines[1].vat_rate

## invoice/image/0029-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].unit, lines[1].unit

## invoice/image/0030-scan.jpg (layout service, defects ['due_date'])
- status NEEDS_REVIEW, approved False
- failed findings: due_date/before_issue_date

## invoice/image/0032-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].net_value, lines[0].quantity, lines[0].unit, lines[0].unit_net_price, lines[0].vat_rate, lines[2].unit, number, seller.name

## invoice/image/0035-phone_hard.jpg (layout ledger, defects ['totals'])
- status NEEDS_REVIEW, approved False
- failed findings: totals/gross_mismatch
- uncertain fields: issue_date, lines[2].net_value, lines[2].quantity, lines[2].unit, lines[2].unit_net_price, lines[2].vat_rate, place_of_issue, sale_date

## invoice/image/0041-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: seller.address_line2, seller.country_code

## invoice/image/0044-phone_hard.jpg (layout basic, defects ['seller_nip'])
- status NEEDS_REVIEW, approved False
- failed findings: seller_nip/checksum
- uncertain fields: lines[0].name, lines[0].quantity, lines[0].unit, lines[0].unit_net_price, lines[0].vat_rate

## invoice/image/0051-scan.jpg (layout service, defects ['foreign_buyer_nip'])
- status NEEDS_REVIEW, approved False
- failed findings: buyer_organization/not_organization

## invoice/image/0056-phone_hard.jpg (layout ledger, defects ['future_issue_date'])
- status NEEDS_REVIEW, approved False
- failed findings: issue_date/after_reference_date
- uncertain fields: place_of_issue

## invoice/image/0059-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: buyer.address_line1, buyer.address_line2, buyer.country_code, buyer.name, lines[0].name, lines[0].quantity, lines[0].unit, lines[0].vat_rate, lines[1].name, lines[1].quantity, lines[1].unit, lines[1].vat_rate, lines[2].name, lines[2].net_value, lines[2].quantity, lines[2].unit, lines[2].unit_net_price, lines[2].vat_rate, number, payment.form, place_of_issue, sale_date, seller.address_line1, seller.address_line2, seller.country_code, seller.name

## invoice/image/0061-phone.jpg (layout basic, defects ['due_date'])
- status NEEDS_REVIEW, approved False
- failed findings: due_date/before_issue_date

## invoice/image/0062-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: lines[0].unit, number

## invoice/image/0068-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: issue_date, number

## invoice/image/0069-scan.jpg (layout service, defects ['totals'])
- status NEEDS_REVIEW, approved False
- failed findings: totals/gross_mismatch

## invoice/image/0071-phone_hard.jpg (layout ledger, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: buyer.address_line1, buyer.address_line2, buyer.country_code, buyer.name, buyer.nip, lines[0].name, lines[0].net_value, lines[0].quantity, lines[0].unit, lines[0].unit_net_price, lines[0].vat_rate, lines[1].name, lines[1].quantity, lines[1].unit, lines[1].unit_net_price, lines[1].vat_rate, number, place_of_issue, sale_date, seller.address_line1, seller.address_line2, seller.country_code, seller.name

## invoice/image/0075-scan.jpg (layout ledger, defects ['seller_nip'])
- status NEEDS_REVIEW, approved False
- failed findings: seller_nip/checksum

## invoice/image/0077-phone_hard.jpg (layout basic, defects -)
- status NEEDS_REVIEW, approved False
- uncertain fields: buyer.address_line1, buyer.address_line2, buyer.country_code, buyer.name, buyer.nip, lines[1].name, lines[1].quantity, lines[1].unit, lines[1].vat_rate

## trainee_request/image/0001-scan.jpg (layout form, defects ['trainee_course_mismatch'])
- status NEEDS_REVIEW, approved False
- failed findings: trainee_registry/not_enrolled

## trainee_request/image/0009-phone.jpg (layout form, defects ['unknown_course'])
- status NEEDS_REVIEW, approved False
- failed findings: trainee_registry/unknown_course

