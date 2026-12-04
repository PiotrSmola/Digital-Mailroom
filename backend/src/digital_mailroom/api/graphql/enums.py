"""The enums of `docs/api/schema.graphql`.

GraphQL enum values are the backend codes themselves (`NEEDS_REVIEW`, `text`,
`rule_failed`), so every member's name equals its value. Strawberry names a GraphQL enum
value after the Python member *name*, and the backend enums use upper-case names
(`Stage.TEXT = "text"`), so these are separate classes, spelled out (mypy can check
them), and `tests/integration/test_api_graphql_schema.py` asserts that each one equals
its backend registry, value by value and in order:

- `DocumentStatus`, `Stage`, `StageOutcome` (`domain/status.py`), `DocType`,
  `ContentKind`, `FieldState` (`domain/document.py`), `Department`, `UserRole`
  (`db/models.py`): equal to the backend enum;
- `DocumentAction`, `RejectionReason`, `ReviewDecision` (`review/codes.py`): equal;
- `FindingCode`, `FindingKind`, `StageErrorCode`: the codes the backend can write are a
  subset (the contract also lists codes of stage 3, which lands on another branch);
- `FieldStateBasis`, `DocumentOrder`: API-only.

`from_backend` converts a stored code into the GraphQL member, and returns None for a
code the contract does not know (the caller logs it and degrades the field, so one
unexpected row never fails a whole document).
"""

from enum import StrEnum

import strawberry


def from_backend[E: StrEnum](enum_class: type[E], value: str | None) -> E | None:
    """`enum_class(value)`, or None for None and for a value the enum does not have."""
    if value is None:
        return None
    try:
        return enum_class(str(value))
    except ValueError:
        return None


@strawberry.enum(name="DocumentStatus")
class DocumentStatus(StrEnum):
    RECEIVED = "RECEIVED"
    TEXT_READY = "TEXT_READY"
    CLASSIFIED = "CLASSIFIED"
    EXTRACTED = "EXTRACTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPORTED = "EXPORTED"
    FAILED = "FAILED"


@strawberry.enum(name="Stage")
class Stage(StrEnum):
    text = "text"
    classify = "classify"
    extract = "extract"
    validate = "validate"
    export = "export"


@strawberry.enum(name="StageOutcome")
class StageOutcome(StrEnum):
    ok = "ok"
    retry = "retry"
    failed = "failed"
    skipped = "skipped"


@strawberry.enum(name="DocType")
class DocType(StrEnum):
    invoice = "invoice"
    trainee_request = "trainee_request"
    customer_email = "customer_email"
    unknown = "unknown"


@strawberry.enum(name="Department")
class Department(StrEnum):
    accounting = "accounting"
    trainee_office = "trainee_office"
    customer_service = "customer_service"


@strawberry.enum(name="ContentKind")
class ContentKind(StrEnum):
    xml = "xml"
    text = "text"
    image = "image"
    email = "email"


@strawberry.enum(name="FieldState")
class FieldState(StrEnum):
    confirmed = "confirmed"
    uncertain = "uncertain"
    rule_failed = "rule_failed"
    model_judgement = "model_judgement"


@strawberry.enum(name="FieldStateBasis")
class FieldStateBasis(StrEnum):
    xml = "xml"
    source_text = "source_text"
    rule = "rule"


@strawberry.enum(name="UserRole")
class UserRole(StrEnum):
    admin = "admin"
    reviewer = "reviewer"


@strawberry.enum(name="FindingCode")
class FindingCode(StrEnum):
    # consistency checks (stage validate)
    line_positions = "line_positions"
    line_net_value = "line_net_value"
    rate_totals = "rate_totals"
    totals = "totals"
    due_date = "due_date"
    payment = "payment"
    seller_nip = "seller_nip"
    buyer_nip = "buyer_nip"
    bank_account = "bank_account"
    bank_account_changed = "bank_account_changed"
    new_supplier_account = "new_supplier_account"
    bank_account_other_seller = "bank_account_other_seller"
    seller_name_other_nip = "seller_name_other_nip"
    exemption_basis = "exemption_basis"
    # invoice rules (stage validate)
    buyer_organization = "buyer_organization"
    seller_not_buyer = "seller_not_buyer"
    issue_date = "issue_date"
    duplicate = "duplicate"
    trainee_number_format = "trainee_number_format"
    request_kind = "request_kind"
    trainee_registry = "trainee_registry"
    request_date = "request_date"
    sender_address = "sender_address"
    email_category = "email_category"
    email_urgency = "email_urgency"
    # review reasons (stages classify and extract)
    unknown_doc_type = "unknown_doc_type"
    fake_provider_unknown_file = "fake_provider_unknown_file"
    unsupported_variant = "unsupported_variant"
    no_extractor_for_type = "no_extractor_for_type"
    ksef_schema_invalid = "ksef_schema_invalid"
    invalid_extraction = "invalid_extraction"
    invalid_model_answer = "invalid_model_answer"


@strawberry.enum(name="FindingKind")
class FindingKind(StrEnum):
    # ProblemKind (consistency)
    not_sequential = "not_sequential"
    mismatch = "mismatch"
    missing_rate = "missing_rate"
    unexpected_rate = "unexpected_rate"
    duplicate_rate = "duplicate_rate"
    net_mismatch = "net_mismatch"
    vat_mismatch = "vat_mismatch"
    gross_mismatch = "gross_mismatch"
    before_issue_date = "before_issue_date"
    checksum = "checksum"
    missing = "missing"
    unexpected = "unexpected"
    paid_without_date = "paid_without_date"
    date_without_paid = "date_without_paid"
    # InvoiceRuleKind
    not_organization = "not_organization"
    same_as_buyer = "same_as_buyer"
    organization_seller = "organization_seller"
    after_reference_date = "after_reference_date"
    already_received = "already_received"
    invalid_format = "invalid_format"
    not_allowed = "not_allowed"
    unknown_trainee = "unknown_trainee"
    name_mismatch = "name_mismatch"
    unknown_course = "unknown_course"
    not_enrolled = "not_enrolled"
    invalid_address = "invalid_address"
    # UnsupportedVariant (unsupported_variant)
    not_fa3 = "not_fa3"
    correction = "correction"
    advance = "advance"
    settlement = "settlement"
    simplified = "simplified"
    foreign_currency = "foreign_currency"
    margin_scheme = "margin_scheme"
    reverse_charge = "reverse_charge"
    split_payment = "split_payment"
    cash_accounting = "cash_accounting"
    self_billing = "self_billing"
    new_means_of_transport = "new_means_of_transport"
    triangular = "triangular"
    cross_border = "cross_border"
    special_procedure = "special_procedure"
    taxi_lump_sum = "taxi_lump_sum"
    buyer_without_nip = "buyer_without_nip"
    settlement_adjustment = "settlement_adjustment"
    gross_pricing = "gross_pricing"
    discount = "discount"
    historical_vat_rate = "historical_vat_rate"
    no_lines = "no_lines"
    incomplete_line = "incomplete_line"
    buyer_incomplete = "buyer_incomplete"
    partial_payment = "partial_payment"
    # invalid_extraction: where the refused data came from
    ksef_xml = "ksef_xml"
    model = "model"


@strawberry.enum(name="StageErrorCode")
class StageErrorCode(StrEnum):
    unexpected_error = "unexpected_error"
    stage_timeout = "stage_timeout"
    invalid_stage_result = "invalid_stage_result"
    file_not_found = "file_not_found"
    unsupported_file_type = "unsupported_file_type"
    corrupt_file = "corrupt_file"
    llm_provider_not_configured = "llm_provider_not_configured"
    llm_provider_unavailable = "llm_provider_unavailable"
    llm_request_rejected = "llm_request_rejected"
    invalid_stage_input = "invalid_stage_input"
    export_invalid_data = "export_invalid_data"
    no_exporter_for_type = "no_exporter_for_type"
    webhook_timeout = "webhook_timeout"
    webhook_unreachable = "webhook_unreachable"
    webhook_busy = "webhook_busy"
    webhook_server_error = "webhook_server_error"
    webhook_rejected = "webhook_rejected"
    webhook_unexpected_status = "webhook_unexpected_status"
    webhook_unexpected_response = "webhook_unexpected_response"


@strawberry.enum(name="RejectionReason")
class RejectionReason(StrEnum):
    duplicate = "duplicate"
    not_for_organization = "not_for_organization"
    illegible = "illegible"
    incorrect_content = "incorrect_content"
    unsupported_document = "unsupported_document"
    other = "other"


@strawberry.enum(name="DocumentAction")
class DocumentAction(StrEnum):
    approve = "approve"
    approve_with_corrections = "approve_with_corrections"
    reject = "reject"
    retry = "retry"
    reclassify = "reclassify"


@strawberry.enum(name="ReviewAction")
class ReviewAction(StrEnum):
    assign = "assign"
    approve = "approve"
    reject = "reject"
    retry = "retry"
    reclassify = "reclassify"


@strawberry.enum(name="ReviewDecision")
class ReviewDecision(StrEnum):
    approved = "approved"
    rejected = "rejected"


@strawberry.enum(name="DocumentOrder")
class DocumentOrder(StrEnum):
    received_at_desc = "received_at_desc"
    received_at_asc = "received_at_asc"
    updated_at_desc = "updated_at_desc"
