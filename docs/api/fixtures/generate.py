"""Generate the API contract fixtures (docs/api/fixtures) from the committed examples.

Invoice data comes from `datasets/examples/manifest.jsonl` (the generator's expected
records); findings and field states come from the backend's own validate-stage functions
(`rule_findings`, `field_state_findings`), so they are exactly what the pipeline writes.
The scenarios around them (statuses, stage runs, reviews, misreadings) are defined below.

Needs the backend package (stage 2 or later) and its dependencies. From the repository
root, with the backend test image (one command, split here for reading):

    docker run --rm --entrypoint python -e JWT_SECRET=x
      -v ./backend/src:/app/src:ro -v ./datasets/examples:/examples:ro
      -v ./docs/api/fixtures:/out -w /out
      digital-mailroom-test-tests generate.py /examples /out

Output is deterministic. Then run `node docs/api/fixtures/check.mjs`.
"""

import copy
import json
import random
import re
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.registry import spec_for
from digital_mailroom.domain.rules.customer_email import customer_email_problems
from digital_mailroom.domain.rules.trainee_request import (
    TraineeEnrolment,
    trainee_request_problems,
)
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.pipeline.contracts import NEW_SUPPLIER_ACCOUNT, Finding
from digital_mailroom.pipeline.stages import validate_records
from digital_mailroom.pipeline.stages.text import email_header_values, read_content
from digital_mailroom.pipeline.stages.validate import (
    field_state_findings,
    leaf_paths,
    rule_findings,
)

EXAMPLES = Path(sys.argv[1])
OUT = Path(sys.argv[2])
WARSAW = ZoneInfo("Europe/Warsaw")
NS = uuid.UUID("6f1c2a52-8d0e-4b8a-9a43-2f6f0f9a1c10")


def uid(name: str) -> str:
    return str(uuid.uuid5(NS, name))


def camel(key: str) -> str:
    return re.sub(r"_([a-z0-9])", lambda m: m.group(1).upper(), key)


def camel_keys(value):
    if isinstance(value, dict):
        return {camel(k): camel_keys(v) for k, v in value.items()}
    if isinstance(value, list):
        return [camel_keys(v) for v in value]
    return value


def camel_path(path: str | None) -> str | None:
    if path is None:
        return None
    return ".".join(
        re.sub(r"^[a-z0-9_]+", lambda m: camel(m.group(0)), part) for part in path.split(".")
    )


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


manifest = [
    json.loads(line)
    for line in (EXAMPLES / "manifest.jsonl").read_text("utf-8").splitlines()
    if line.strip()
]
by_path = {entry["path"]: entry for entry in manifest}


def expected(path: str) -> dict:
    data = copy.deepcopy(by_path[path]["expected"])
    data.pop("defects", None)
    return Invoice.model_validate(data).model_dump(mode="json")


def page_count(path: str) -> int:
    if path.endswith(".pdf"):
        import pypdfium2

        pdf = pypdfium2.PdfDocument(str(EXAMPLES / path))
        try:
            return len(pdf)
        finally:
            pdf.close()
    return 1


USERS = {
    "admin": {
        "id": uid("user:admin"),
        "email": "admin@wektra.example",
        "displayName": "Tomasz Lewandowski",
        "role": "admin",
        "department": None,
    },
    "accounting": {
        "id": uid("user:accounting"),
        "email": "accounting@wektra.example",
        "displayName": "Anna Nowak",
        "role": "reviewer",
        "department": "accounting",
    },
}

STAGE_ORDER = ["text", "classify", "extract", "validate", "export"]
PROCESSING = ("RECEIVED", "TEXT_READY", "CLASSIFIED", "EXTRACTED")
# The moment the fixtures show (the `hello` of events/hello.json): what "now" is for the
# admin's `retry` of a document stuck in processing (README, "Roles and department scope").
FIXTURE_NOW = datetime(2026, 11, 23, 11, 0, 0, tzinfo=UTC)
STUCK_AFTER = timedelta(minutes=15)
LLM_MODEL = "google/gemma-4-12b-qat"


class Clock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def run(
        self,
        stage,
        ms,
        *,
        outcome="ok",
        attempt=1,
        error=None,
        message=None,
        model=None,
        corr=None,
        wait_ms=15,
    ):
        self.now += timedelta(milliseconds=wait_ms)
        started = self.now
        self.now += timedelta(milliseconds=ms)
        return {
            "id": None,
            "stage": stage,
            "attempt": attempt,
            "outcome": outcome,
            "startedAt": iso(started),
            "finishedAt": iso(self.now),
            "durationMs": ms,
            "errorCode": error,
            "errorMessage": message,
            "model": model,
            "correlationId": corr,
        }


def api_finding(f, stage):
    return {
        "code": f.code,
        "kind": f.kind,
        "field": camel_path(f.field),
        "passed": f.passed,
        "params": dict(f.params),
        "stage": stage,
    }


def evidence(params) -> dict:
    """The grounding evidence of a field-state row (contract 1.2, `FieldStateEntry`):
    `basis` (`xml`, `source_text`, `rule`), the evidence's offsets in the source text and
    the rule that vouched for (or failed) the value, from the row's `params`."""
    return {
        "basis": params.get("basis"),
        "start": int(params["start"]) if "start" in params else None,
        "end": int(params["end"]) if "end" in params else None,
        "rule": params.get("rule"),
    }


def validate(extracted_snake: dict, *, reference: date, from_xml: bool, first_account=False):
    """The validate stage on an invoice. `first_account`: no invoice of this seller has been
    approved yet (trust on first use, `review/bank_history.py`), so the stage adds the
    supplier-account finding `new_supplier_account` (passed, informational), after the
    rules as the stage does."""
    invoice = Invoice.model_validate(extracted_snake)
    rules = rule_findings(invoice, reference_date=reference, duplicates=())
    if first_account:
        rules.append(
            Finding(
                code=NEW_SUPPLIER_ACCOUNT,
                passed=True,
                field="payment.bank_account",
                params={"account": extracted_snake["payment"]["bank_account"]},
            )
        )
    fields = field_state_findings(invoice.model_dump(mode="json"), rules, from_xml=from_xml)
    findings = [api_finding(f, "validate") for f in rules]
    failed_by_field: dict[str, list] = {}
    for f in findings:
        if not f["passed"] and f["field"]:
            failed_by_field.setdefault(f["field"], []).append(f)
    states = [
        {
            "path": camel_path(f.field),
            "state": f.field_state.value,
            **evidence(f.params),
            "findings": failed_by_field.get(camel_path(f.field), []),
        }
        for f in fields
    ]
    approved = all(f.passed for f in (*rules, *fields))
    return findings, states, approved


def validate_final(
    final_snake: dict, *, reference: date, additional_findings: Sequence[Finding] = ()
):
    """`finalFindings` and `finalFieldStates` of data a person approved (or `POST /validate`):
    the same rules; a leaf is rule_failed when a failed finding points at it, else confirmed."""
    invoice = Invoice.model_validate(final_snake)
    rules = rule_findings(invoice, reference_date=reference, duplicates=())
    rules.extend(additional_findings)
    findings = [api_finding(f, "validate") for f in rules]
    failed_by_field: dict[str, list] = {}
    for f in findings:
        if not f["passed"] and f["field"]:
            failed_by_field.setdefault(f["field"], []).append(f)
    states = []
    for path in leaf_paths(invoice.model_dump(mode="json")):
        api_path = camel_path(path)
        failed = failed_by_field.get(api_path, [])
        states.append(
            {
                "path": api_path,
                "state": "rule_failed" if failed else "confirmed",
                # A person typed or checked every value: only a failed rule is evidence.
                "basis": "rule" if failed else None,
                "start": None,
                "end": None,
                "rule": failed[0]["code"] if failed else None,
                "findings": failed,
            }
        )
    return findings, states


TYPENAMES = {
    "invoice": "Invoice",
    "trainee_request": "TraineeRequest",
    "customer_email": "CustomerEmail",
}


def validate_record(doc_type: str, record_snake: dict, problems, *, source_text, headers=None):
    """`findings` and `fieldStates` of a trainee request or customer e-mail, from the
    backend's record validation (`pipeline/stages/validate_records.py`)."""
    spec = spec_for(DocType(doc_type))
    record = spec.model.model_validate(record_snake)
    rules = validate_records.rule_findings(problems(record), spec.rule_codes)
    fields = validate_records.field_state_findings(
        record.model_dump(mode="json"), rules, spec, source_text, email_headers=headers
    )
    findings = [api_finding(f, "validate") for f in rules]
    failed_by_field: dict[str, list] = {}
    for f in findings:
        if not f["passed"] and f["field"]:
            failed_by_field.setdefault(f["field"], []).append(f)
    states = [
        {
            "path": camel_path(f.field),
            "state": f.field_state.value,
            **evidence(f.params),
            "findings": failed_by_field.get(camel_path(f.field), []),
        }
        for f in fields
    ]
    return findings, states, record.model_dump(mode="json")


def pdf_text(path: str) -> str:
    """The text layer of an example PDF, page after page (what the text stage reads)."""
    import pypdfium2

    pdf = pypdfium2.PdfDocument(str(EXAMPLES / path))
    try:
        return "\n".join(page.get_textpage().get_text_range() for page in pdf)
    finally:
        pdf.close()


def invoice_data(snake: dict | None, doc_type: str | None = "invoice"):
    """`DocumentData` of a document: the union member of its type, camelCase keys."""
    if snake is None:
        return None
    return {"__typename": TYPENAMES[doc_type or "invoice"], **camel_keys(snake)}


def summary(snake: dict | None, doc_type: str | None = "invoice"):
    """`Document.summary` as the backend builds it per type (`api/graphql/types.py`)."""
    if snake is None:
        return None
    if doc_type == "trainee_request":
        return {
            "reference": snake["trainee_number"],
            "counterpartyName": snake["full_name"],
            "counterpartyNip": None,
            "totalGross": None,
            "currency": None,
            "issueDate": snake.get("request_date"),
        }
    if doc_type == "customer_email":
        return {
            "reference": snake.get("subject"),
            "counterpartyName": snake["sender"],
            "counterpartyNip": None,
            "totalGross": None,
            "currency": None,
            "issueDate": None,
        }
    return {
        "reference": snake["number"],
        "counterpartyName": snake["seller"]["name"],
        "counterpartyNip": snake["seller"]["nip"],
        "totalGross": snake["total_gross"],
        "currency": snake["currency"],
        "issueDate": snake["issue_date"],
    }


def actions(status, doc_type, has_extracted, updated_at):
    """`availableActions` for the admin (the fixtures' point of view)."""
    if status in PROCESSING:
        updated = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
        return ["retry"] if FIXTURE_NOW - updated > STUCK_AFTER else []
    if status == "NEEDS_REVIEW":
        result = []
        if doc_type not in (None, "unknown"):
            if has_extracted or doc_type != "invoice":
                result.append("approve")
            if doc_type == "invoice":
                result.append("approve_with_corrections")
        result += ["reject", "reclassify"]
        return result
    if status == "FAILED":
        return ["retry", "reject"]
    return []


def leaf_diff(a, b, prefix=""):
    paths = []
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(set(a) | set(b)):
            paths += leaf_diff(a.get(key), b.get(key), f"{prefix}.{key}" if prefix else key)
    elif isinstance(a, list) and isinstance(b, list):
        for i in range(max(len(a), len(b))):
            paths += leaf_diff(
                a[i] if i < len(a) else None, b[i] if i < len(b) else None, f"{prefix}[{i}]"
            )
    elif a != b:
        paths.append(prefix)
    return paths


def can_see(user: dict, department: str | None, uploaded_by: dict | None) -> bool:
    """The README's scope rule: admins see everything; a reviewer their department, plus
    their own uploads that have no department yet."""
    if user["role"] == "admin":
        return True
    if department is None:
        return uploaded_by is not None and uploaded_by["id"] == user["id"]
    return department == user["department"]


def review_assignment(status, department, uploaded_by, assignee, due_on):
    """`Document.reviewAssignment` as the admin (the fixtures' point of view) receives it:
    set for a pending review (with the users who can take it) or a saved assignment."""
    pending = status == "NEEDS_REVIEW"
    if not pending and assignee is None and due_on is None:
        return None
    options = None
    if pending:
        options = sorted(
            (
                {"id": user["id"], "displayName": user["displayName"]}
                for user in USERS.values()
                if can_see(user, department, uploaded_by)
            ),
            key=lambda option: (option["displayName"], option["id"]),
        )
    today = FIXTURE_NOW.astimezone(WARSAW).date().isoformat()
    return {
        "pending": pending,
        "assignee": (
            {"id": assignee["id"], "displayName": assignee["displayName"]} if assignee else None
        ),
        "dueOn": due_on,
        "overdue": pending and due_on is not None and due_on < today,
        "assigneeOptions": options,
    }


def document(
    key,
    *,
    filename,
    content_type,
    size,
    sha256,
    status,
    received,
    doc_type=None,
    department=None,
    content_kind=None,
    pages=0,
    extracted=None,
    final=None,
    findings=(),
    field_states=(),
    final_findings=(),
    final_field_states=(),
    runs=(),
    review=None,
    uploaded_by=None,
    assignee=None,
    due_on=None,
):
    doc_id = uid(f"document:{key}")
    version = (
        1 + sum(1 for r in runs if r["outcome"] in ("ok", "retry", "failed")) + (1 if review else 0)
    )
    failed = [r for r in runs if r["outcome"] == "failed"]
    failure = None
    if status == "FAILED":
        last = failed[-1]
        failure = {
            "stage": last["stage"],
            "errorCode": last["errorCode"],
            "at": last["finishedAt"],
            "attempts": last["attempt"],
        }
    updated = runs[-1]["finishedAt"] if runs else iso(received)
    if review:
        updated = review["reviewedAt"]
    for run in runs:
        RUN_IDS[0] += 1
        run["id"] = str(RUN_IDS[0])
    return {
        "id": doc_id,
        "version": version,
        # The assignment's own counter (contract D3): 1, plus one for a saved assignment.
        "assignmentVersion": 2 if assignee is not None or due_on is not None else 1,
        "status": status,
        "docType": doc_type,
        "department": department,
        "contentKind": content_kind,
        "file": {
            "filename": filename,
            "contentType": content_type,
            "sizeBytes": size,
            "sha256": sha256,
            "url": f"/api/documents/{doc_id}/file",
            "downloadUrl": f"/api/documents/{doc_id}/file?download=1",
        },
        "pages": [
            {"number": n, "url": f"/api/documents/{doc_id}/pages/{n}.png"}
            for n in range(1, pages + 1)
        ],
        "receivedAt": iso(received),
        "updatedAt": updated,
        "referenceDate": received.astimezone(WARSAW).date().isoformat(),
        "reviewAssignment": review_assignment(status, department, uploaded_by, assignee, due_on),
        "uploadedBy": uploaded_by,
        "summary": summary(final or extracted, doc_type),
        "extracted": invoice_data(extracted, doc_type),
        "final": invoice_data(final, doc_type),
        "findings": list(findings),
        "fieldStates": list(field_states),
        "finalFindings": list(final_findings),
        "finalFieldStates": list(final_field_states),
        "stageRuns": list(runs),
        "failure": failure,
        "review": review,
        "availableActions": actions(status, doc_type, extracted is not None, updated),
    }


def example_file(path):
    entry = by_path[path]
    data = (EXAMPLES / path).read_bytes()
    kinds = {
        ".xml": "application/xml",
        ".pdf": "application/pdf",
        ".jpg": "image/jpeg",
        ".eml": "message/rfc822",
    }
    return {
        "filename": "-".join(Path(path).parts),
        "content_type": kinds[Path(path).suffix],
        "size": len(data),
        "sha256": entry["sha256"],
    }


def t(day, hh, mm, ss=0):
    """A moment in November 2026, given in Europe/Warsaw."""
    return datetime(2026, 11, day, hh, mm, ss, tzinfo=WARSAW)


docs = []
RUN_IDS = [4100]

# 1. KSeF XML 0000: approved automatically, then exported.
x0 = expected("invoice/ksef_xml/0000.xml")
c = Clock(t(16, 9, 12, 4))
corr = uid("corr:x0")
runs = [
    c.run("text", 38, corr=corr),
    c.run("classify", 4, corr=corr),
    c.run("extract", 71, corr=corr),
    c.run("validate", 29, corr=corr),
    c.run("export", 412, corr=corr, wait_ms=40),
]
findings, states, ok = validate(x0, reference=date(2026, 11, 16), from_xml=True)
assert ok
docs.append(
    (
        "ksef-0000-exported",
        document(
            "x0",
            **example_file("invoice/ksef_xml/0000.xml"),
            status="EXPORTED",
            received=t(16, 9, 12, 4),
            doc_type="invoice",
            department="accounting",
            content_kind="xml",
            extracted=x0,
            final=x0,
            findings=findings,
            field_states=states,
            runs=runs,
        ),
    )
)

# 2. KSeF XML 0001: approved automatically (export not run yet).
x1 = expected("invoice/ksef_xml/0001.xml")
c = Clock(t(20, 14, 2, 51))
corr = uid("corr:x1")
runs = [
    c.run("text", 41, corr=corr),
    c.run("classify", 5, corr=corr),
    c.run("extract", 66, corr=corr),
    c.run("validate", 31, corr=corr),
]
findings, states, ok = validate(x1, reference=date(2026, 11, 20), from_xml=True)
assert ok
docs.append(
    (
        "ksef-0001-approved",
        document(
            "x1",
            **example_file("invoice/ksef_xml/0001.xml"),
            status="APPROVED",
            received=t(20, 14, 2, 51),
            doc_type="invoice",
            department="accounting",
            content_kind="xml",
            extracted=x1,
            final=x1,
            findings=findings,
            field_states=states,
            runs=runs,
            uploaded_by=USERS["accounting"],
        ),
    )
)

# 3. KSeF XML 0002: extracted, validation pending.
x2 = expected("invoice/ksef_xml/0002.xml")
c = Clock(t(23, 10, 41, 7))
corr = uid("corr:x2")
runs = [
    c.run("text", 35, corr=corr),
    c.run("classify", 4, corr=corr),
    c.run("extract", 58, corr=corr),
]
docs.append(
    (
        "ksef-0002-extracted",
        document(
            "x2",
            **example_file("invoice/ksef_xml/0002.xml"),
            status="EXTRACTED",
            received=t(23, 10, 41, 7),
            doc_type="invoice",
            department="accounting",
            content_kind="xml",
            extracted=x2,
            runs=runs,
            uploaded_by=USERS["accounting"],
        ),
    )
)

# 4. PDF 0000: rules pass, fields not grounded -> NEEDS_REVIEW (uncertain).
p0 = expected("invoice/pdf/0000.pdf")
c = Clock(t(16, 9, 12, 5))
corr = uid("corr:p0")
runs = [
    c.run("text", 184, corr=corr),
    c.run("classify", 22, corr=corr, model="fake"),
    c.run("extract", 37, corr=corr, model="fake"),
    c.run("validate", 33, corr=corr),
]
# The seller's earlier invoice (1) was approved (automatically) with the same account:
# trust on first use, so no account finding.
findings, states, ok = validate(p0, reference=date(2026, 11, 16), from_xml=False)
assert not ok
docs.append(
    (
        "pdf-0000-needs-review-uncertain",
        document(
            "p0",
            **example_file("invoice/pdf/0000.pdf"),
            status="NEEDS_REVIEW",
            received=t(16, 9, 12, 5),
            doc_type="invoice",
            department="accounting",
            content_kind="text",
            pages=page_count("invoice/pdf/0000.pdf"),
            extracted=p0,
            findings=findings,
            field_states=states,
            runs=runs,
        ),
    )
)

# 5. PDF 0001: the model misread the due date; a reviewer corrected it and approved.
p1 = expected("invoice/pdf/0001.pdf")
p1_read = copy.deepcopy(p1)
due = date.fromisoformat(p1["payment"]["due_date"])
# Day and month swapped (07.10 read as 10.07), or 10 days off when they cannot swap.
misread = (
    date(due.year, due.day, due.month)
    if due.day <= 12 and due.day != due.month
    else due + timedelta(days=10)
)
p1_read["payment"]["due_date"] = misread.isoformat()
c = Clock(t(18, 11, 30, 12))
corr = uid("corr:p1")
runs = [
    c.run("text", 201, corr=corr),
    c.run("classify", 25, corr=corr, model="fake"),
    c.run("extract", 31, corr=corr, model="fake"),
    c.run("validate", 30, corr=corr),
]
findings, states, _ = validate(p1_read, reference=date(2026, 11, 18), from_xml=False)
# Approved with corrections: the rules ran again on what the reviewer approved.
final_findings, final_states = validate_final(p1, reference=date(2026, 11, 18))
review = {
    "decision": "approved",
    "reviewer": USERS["accounting"],
    "reviewedAt": iso(t(18, 13, 4, 40)),
    "rejectionReason": None,
    "note": None,
    "correctedFields": [camel_path(p) for p in leaf_diff(p1_read, p1)],
}
docs.append(
    (
        "pdf-0001-approved-corrected",
        document(
            "p1",
            **example_file("invoice/pdf/0001.pdf"),
            status="APPROVED",
            received=t(18, 11, 30, 12),
            doc_type="invoice",
            department="accounting",
            content_kind="text",
            pages=page_count("invoice/pdf/0001.pdf"),
            extracted=p1_read,
            final=p1,
            findings=findings,
            field_states=states,
            final_findings=final_findings,
            final_field_states=final_states,
            runs=runs,
            review=review,
        ),
    )
)

# 6. PDF 0002: the model misread the gross total -> rule failure + uncertain fields.
p2 = expected("invoice/pdf/0002.pdf")
p2_read = copy.deepcopy(p2)
gross = p2["total_gross"]
# The last two digits before the decimal point transposed (3221.25 read as 3212.25).
whole, cents = gross.split(".")
assert len(whole) >= 2 and whole[-1] != whole[-2]
p2_read["total_gross"] = f"{whole[:-2]}{whole[-1]}{whole[-2]}.{cents}"
c = Clock(t(23, 8, 55, 30))
corr = uid("corr:p2")
runs = [
    c.run("text", 176, corr=corr),
    c.run("classify", 21, corr=corr, model="fake"),
    c.run("extract", 34, corr=corr, model="fake"),
    c.run("validate", 36, corr=corr),
]
findings, states, ok = validate(
    p2_read, reference=date(2026, 11, 23), from_xml=False, first_account=True
)
assert any(not f["passed"] and f["code"] == "totals" for f in findings)
# The invoice number is grounded in the PDF's text layer (the page opens with "Faktura
# <number>"), so it is confirmed with the evidence's offsets (contract 1.2); the other
# values stay uncertain.
number_state = next(entry for entry in states if entry["path"] == "number")
number_state.update(
    state="confirmed", basis="source_text", start=8, end=8 + len(p2_read["number"]), rule=None
)
docs.append(
    (
        "pdf-0002-needs-review-rule-failed",
        document(
            "p2",
            **example_file("invoice/pdf/0002.pdf"),
            status="NEEDS_REVIEW",
            received=t(23, 8, 55, 30),
            doc_type="invoice",
            department="accounting",
            content_kind="text",
            pages=page_count("invoice/pdf/0002.pdf"),
            extracted=p2_read,
            findings=findings,
            field_states=states,
            runs=runs,
            uploaded_by=USERS["accounting"],
        ),
    )
)
approve_request = {"version": docs[-1][1]["version"], "data": camel_keys(p2)}
# POST /validate of the reviewer's first try: the gross total fixed, but the net total
# mistyped (10 zl too much), so the totals rule still fails. No invoice of this seller has
# been approved yet: `new_supplier_account`, passed and informational.
p2_try = copy.deepcopy(p2)
p2_try["total_net"] = str(Decimal(p2["total_net"]) + Decimal("10.00"))
validate_request = {"data": camel_keys(p2_try)}
validate_findings, validate_states = validate_final(
    p2_try,
    reference=date(2026, 11, 23),
    additional_findings=(
        Finding(
            code=NEW_SUPPLIER_ACCOUNT,
            passed=True,
            field="payment.bank_account",
            params={"account": p2_try["payment"]["bank_account"]},
        ),
    ),
)
assert any(not f["passed"] for f in validate_findings)
validate_response = {"findings": validate_findings, "fieldStates": validate_states}

# 7. Scan 0000: classified, extraction queued.
c = Clock(t(23, 11, 2, 18))
corr = uid("corr:i0")
runs = [c.run("text", 1630, corr=corr), c.run("classify", 2870, corr=corr, model=LLM_MODEL)]
docs.append(
    (
        "scan-0000-classified",
        document(
            "i0",
            **example_file("invoice/image/0000-scan.jpg"),
            status="CLASSIFIED",
            received=t(23, 11, 2, 18),
            doc_type="invoice",
            department="accounting",
            content_kind="image",
            pages=1,
            runs=runs,
            uploaded_by=USERS["admin"],
        ),
    )
)

# 8. Phone photo 0001: the model server never answered during classification -> FAILED.
c = Clock(t(22, 16, 20, 0))
corr = uid("corr:i1")
err = "classify: model server http://host.docker.internal:1234/v1 did not answer (ConnectError)"
runs = [c.run("text", 1712, corr=corr)]
for attempt, wait in ((1, 10), (2, 5000), (3, 30000), (4, 120000)):
    outcome = "failed" if attempt == 4 else "retry"
    runs.append(
        c.run(
            "classify",
            3004,
            attempt=attempt,
            outcome=outcome,
            error="llm_provider_unavailable",
            message=err,
            model=LLM_MODEL,
            corr=corr,
            wait_ms=wait,
        )
    )
docs.append(
    (
        "phone-0001-failed-classify",
        document(
            "i1",
            **example_file("invoice/image/0001-phone.jpg"),
            status="FAILED",
            received=t(22, 16, 20, 0),
            content_kind="image",
            pages=1,
            runs=runs,
            uploaded_by=USERS["admin"],
        ),
    )
)

# 9. Scan 0002: extraction timed out, then the model server went away -> FAILED (accounting).
c = Clock(t(21, 12, 5, 33))
corr = uid("corr:i2")
runs = [c.run("text", 1544, corr=corr), c.run("classify", 2410, corr=corr, model=LLM_MODEL)]
runs.append(
    c.run(
        "extract",
        600000,
        attempt=1,
        outcome="retry",
        error="stage_timeout",
        message="extract: no result within 600 s",
        model=LLM_MODEL,
        corr=corr,
    )
)
err = "extract: model server http://host.docker.internal:1234/v1 did not answer (ConnectError)"
for attempt, wait in ((2, 5000), (3, 30000), (4, 120000)):
    outcome = "failed" if attempt == 4 else "retry"
    runs.append(
        c.run(
            "extract",
            3002,
            attempt=attempt,
            outcome=outcome,
            error="llm_provider_unavailable",
            message=err,
            model=LLM_MODEL,
            corr=corr,
            wait_ms=wait,
        )
    )
docs.append(
    (
        "scan-0002-failed-extract",
        document(
            "i2",
            **example_file("invoice/image/0002-scan.jpg"),
            status="FAILED",
            received=t(21, 12, 5, 33),
            doc_type="invoice",
            department="accounting",
            content_kind="image",
            pages=1,
            runs=runs,
        ),
    )
)

# 10. A KSeF correction invoice (KOR): unsupported variant -> NEEDS_REVIEW without data.
c = Clock(t(20, 9, 47, 2))
corr = uid("corr:kor")
runs = [
    c.run("text", 44, corr=corr),
    c.run("classify", 4, corr=corr),
    c.run("extract", 63, corr=corr),
]
kor_finding = {
    "code": "unsupported_variant",
    "kind": "correction",
    "field": None,
    "passed": False,
    "params": {"reason": "correction", "element": "Fa/RodzajFaktury", "value": "KOR"},
    "stage": "extract",
}
docs.append(
    (
        "ksef-correction-unsupported",
        document(
            "kor",
            filename="korekta-FK-12-11-2026.xml",
            content_type="application/xml",
            size=4187,
            sha256="5d0c7f3b9e2a41c88f6d2b7e0a9c3f51e4b6d8a0c2e4f6a8b0d2e4f6a8c0e2f4",
            status="NEEDS_REVIEW",
            received=t(20, 9, 47, 2),
            doc_type="invoice",
            department="accounting",
            content_kind="xml",
            findings=[kor_finding],
            runs=runs,
            uploaded_by=USERS["accounting"],
        ),
    )
)

# 11. A customer e-mail just uploaded by the accounting reviewer (no department yet, so
# visible to its uploader; classification will move it out of their scope).
docs.append(
    (
        "email-received",
        document(
            "eml",
            filename="zapytanie-o-termin-kursu.eml",
            content_type="message/rfc822",
            size=2911,
            sha256="a3f9e1c7b5d3f1e9c7a5b3d1f9e7c5a3b1d9f7e5c3a1b9d7f5e3c1a9b7d5f3e1",
            status="RECEIVED",
            received=t(23, 11, 58, 41),
            uploaded_by=USERS["accounting"],
        ),
    )
)

# 12. A scanned letter with a text layer: text read, waiting for classification.
c = Clock(t(23, 11, 57, 3))
corr = uid("corr:letter")
runs = [c.run("text", 233, corr=corr)]
docs.append(
    (
        "pdf-letter-text-ready",
        document(
            "letter",
            filename="pismo-kursant-K204518.pdf",
            content_type="application/pdf",
            size=88214,
            sha256="0e4c8a2f6d1b5e9a3c7f0b4d8e2a6c1f5b9d3e7a0c4f8b2d6e1a5c9f3b7d0e4a",
            status="TEXT_READY",
            received=t(23, 11, 57, 3),
            content_kind="text",
            pages=2,
            runs=runs,
            uploaded_by=USERS["admin"],
        ),
    )
)

# 13. An unknown file (fake provider): rejected by the admin.
c = Clock(t(17, 15, 10, 9))
corr = uid("corr:flyer")
runs = [c.run("text", 1490, corr=corr), c.run("classify", 12, corr=corr, model="fake")]
unknown = {
    "code": "fake_provider_unknown_file",
    "kind": None,
    "field": None,
    "passed": False,
    "params": {},
    "stage": "classify",
}
review = {
    "decision": "rejected",
    "reviewer": USERS["admin"],
    "reviewedAt": iso(t(17, 15, 31, 55)),
    "rejectionReason": "not_for_organization",
    "note": "Ulotka reklamowa, nie dokument do obsługi.",
    "correctedFields": [],
}
docs.append(
    (
        "unknown-rejected",
        document(
            "flyer",
            filename="ulotka-szkolenia-bhp.jpg",
            content_type="image/jpeg",
            size=412733,
            sha256="7b1d5f9c3e7a1b5d9f3c7e1a5b9d3f7c1e5a9b3d7f1c5e9a3b7d1f5c9e3a7b1d",
            status="REJECTED",
            received=t(17, 15, 10, 9),
            doc_type="unknown",
            content_kind="image",
            pages=1,
            findings=[unknown],
            runs=runs,
            review=review,
            uploaded_by=USERS["admin"],
        ),
    )
)

# 14. An unknown file (fake provider) waiting for a manual type choice.
c = Clock(t(22, 10, 3, 44))
corr = uid("corr:photo")
runs = [c.run("text", 1388, corr=corr), c.run("classify", 11, corr=corr, model="fake")]
docs.append(
    (
        "unknown-needs-review",
        document(
            "photo",
            filename="zdjecie-dokumentu.jpg",
            content_type="image/jpeg",
            size=1283551,
            sha256="c2e6a0d4f8b2c6e0a4d8f2b6c0e4a8d2f6b0c4e8a2d6f0b4c8e2a6d0f4b8c2e6",
            status="NEEDS_REVIEW",
            received=t(22, 10, 3, 44),
            doc_type="unknown",
            content_kind="image",
            pages=1,
            findings=[dict(unknown)],
            runs=runs,
            uploaded_by=USERS["admin"],
        ),
    )
)

# 15. A trainee request (PDF form): the trainee is not enrolled in the course they name,
# so the registry rule fails at `courseCode`; assigned to the admin, due date passed.
TRAINEE_PATH = "trainee_request/pdf/0002.pdf"
trainee = copy.deepcopy(by_path[TRAINEE_PATH]["expected"])
trainee.pop("defects", None)
c = Clock(t(23, 9, 14, 20))
corr = uid("corr:trainee")
runs = [
    c.run("text", 196, corr=corr),
    c.run("classify", 2210, corr=corr, model=LLM_MODEL),
    c.run("extract", 6480, corr=corr, model=LLM_MODEL),
    c.run("validate", 41, corr=corr),
]
# The registry knows the trainee, enrolled in another course; the named course exists.
enrolments = [TraineeEnrolment(trainee["trainee_number"], trainee["full_name"], "KSI-400")]
findings, states, trainee = validate_record(
    "trainee_request",
    trainee,
    lambda record: trainee_request_problems(
        record, reference_date=date(2026, 11, 23), enrolments=enrolments, course_known=True
    ),
    source_text=pdf_text(TRAINEE_PATH),
)
assert any(not f["passed"] and f["field"] == "courseCode" for f in findings)
docs.append(
    (
        "trainee-request-needs-review",
        document(
            "trainee",
            **example_file(TRAINEE_PATH),
            status="NEEDS_REVIEW",
            received=t(23, 9, 14, 20),
            doc_type="trainee_request",
            department="trainee_office",
            content_kind="text",
            pages=page_count(TRAINEE_PATH),
            extracted=trainee,
            findings=findings,
            field_states=states,
            runs=runs,
            assignee=USERS["admin"],
            due_on="2026-11-20",
        ),
    )
)

# 16. A customer e-mail: the sender address has no domain, so the address rule fails at
# `sender`; the category, urgency and summary are the model's judgement.
EMAIL_PATH = "customer_email/eml/0002.eml"
email_record = copy.deepcopy(by_path[EMAIL_PATH]["expected"])
email_record.pop("defects", None)
email_bytes = (EXAMPLES / EMAIL_PATH).read_bytes()
c = Clock(t(23, 10, 2, 45))
corr = uid("corr:email")
runs = [
    c.run("text", 12, corr=corr),
    c.run("classify", 1890, corr=corr, model=LLM_MODEL),
    c.run("extract", 3720, corr=corr, model=LLM_MODEL),
    c.run("validate", 9, corr=corr),
]
findings, states, email_record = validate_record(
    "customer_email",
    email_record,
    lambda record: customer_email_problems(record, reference_date=date(2026, 11, 23)),
    source_text=read_content(email_bytes, "message/rfc822")[1],
    headers=email_header_values(email_bytes),
)
assert any(not f["passed"] and f["field"] == "sender" for f in findings)
docs.append(
    (
        "customer-email-needs-review",
        document(
            "customer-email",
            **example_file(EMAIL_PATH),
            status="NEEDS_REVIEW",
            received=t(23, 10, 2, 45),
            doc_type="customer_email",
            department="customer_service",
            content_kind="email",
            extracted=email_record,
            findings=findings,
            field_states=states,
            runs=runs,
        ),
    )
)

# ------------------------------------------------------------------------ write
(OUT / "documents").mkdir(parents=True, exist_ok=True)
(OUT / "users").mkdir(parents=True, exist_ok=True)
(OUT / "rest").mkdir(parents=True, exist_ok=True)
(OUT / "events").mkdir(parents=True, exist_ok=True)


def dump(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")


for index, (name, doc) in enumerate(docs, start=1):
    dump(OUT / "documents" / f"{index:02d}-{name}.json", doc)

dump(OUT / "users" / "admin.json", USERS["admin"])
dump(OUT / "users" / "reviewer-accounting.json", USERS["accounting"])

dump(OUT / "rest" / "approve-with-corrections.request.json", approve_request)
dump(OUT / "rest" / "validate.request.json", validate_request)
dump(OUT / "rest" / "validate.response.json", validate_response)
target = docs[5][1]
dump(
    OUT / "rest" / "approve.response.json",
    {
        "id": target["id"],
        "status": "APPROVED",
        "version": target["version"] + 1,
        "assignmentVersion": target["assignmentVersion"],
        "department": "accounting",
        "resumedStage": None,
    },
)
dump(
    OUT / "rest" / "reject.request.json",
    {
        "version": docs[13][1]["version"],
        "reason": "not_for_organization",
        "note": "Oferta handlowa, nie faktura.",
    },
)
failed = docs[8][1]
dump(OUT / "rest" / "retry.request.json", {"version": failed["version"]})
dump(
    OUT / "rest" / "retry.response.json",
    {
        "id": failed["id"],
        "status": "CLASSIFIED",
        "version": failed["version"] + 1,
        "assignmentVersion": failed["assignmentVersion"],
        "department": "accounting",
        "resumedStage": "extract",
    },
)
dump(
    OUT / "rest" / "reclassify.request.json",
    {"version": docs[13][1]["version"], "docType": "invoice"},
)
dump(
    OUT / "rest" / "upload.response.json", {"id": uid("document:new-upload"), "status": "RECEIVED"}
)
dump(
    OUT / "rest" / "upload-duplicate.response.json",
    {"code": "duplicate_document", "id": docs[0][1]["id"]},
)
dump(
    OUT / "rest" / "version-conflict.response.json",
    {
        "code": "document_version_conflict",
        "details": {"status": "NEEDS_REVIEW", "version": approve_request["version"] + 2},
    },
)
dump(
    OUT / "rest" / "invalid-document-data.response.json",
    {
        "code": "invalid_document_data",
        "details": {
            "errors": [
                {"path": "payment.bankAccount", "type": "string_pattern_mismatch"},
                {"path": "lines[1].quantity", "type": "greater_than"},
            ]
        },
    },
)
dump(
    OUT / "rest" / "too-many-requests.response.json",
    {"code": "too_many_requests", "details": {"retryAfter": 840}},
)
dump(
    OUT / "rest" / "token.response.json",
    {
        "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJleGFtcGxlIn0.c2lnbmF0dXJl",
        "token_type": "bearer",
        "expires_in": 28800,
    },
)

# Events (WebSocket, server -> client and client -> server).
new = docs[10][1]
dump(
    OUT / "events" / "hello.json",
    {"type": "hello", "protocol": 1, "heartbeatSeconds": 25, "at": "2026-11-23T11:00:00.000Z"},
)
dump(OUT / "events" / "ping.json", {"type": "ping", "at": "2026-11-23T11:00:25.000Z"})
dump(OUT / "events" / "pong.json", {"type": "pong"})
dump(
    OUT / "events" / "document.created.json",
    {
        "type": "document.created",
        "id": new["id"],
        "status": "RECEIVED",
        "department": None,
        "at": new["receivedAt"],
        "version": 1,
        "assignmentVersion": 1,
    },
)
# The extracted KSeF invoice (3) passes validation 30 ms after extraction.
extracted_doc = docs[2][1]
validated_at = iso(
    datetime.fromisoformat(extracted_doc["stageRuns"][-1]["finishedAt"].replace("Z", "+00:00"))
    + timedelta(milliseconds=30)
)
dump(
    OUT / "events" / "document.status_changed.json",
    {
        "type": "document.status_changed",
        "id": extracted_doc["id"],
        "status": "APPROVED",
        "department": "accounting",
        "at": validated_at,
        "version": extracted_doc["version"] + 1,
        "assignmentVersion": extracted_doc["assignmentVersion"],
    },
)
# The e-mail the accounting reviewer uploaded (11) is classified as a customer e-mail
# (version 3: text, then classify) and leaves their scope: they get `document.removed`.
dump(
    OUT / "events" / "document.removed.json",
    {
        "type": "document.removed",
        "id": new["id"],
        "at": "2026-11-23T10:58:44.310Z",
        "version": 3,
        "assignmentVersion": 1,
    },
)

# Stats over 30 days, deterministic.
rng = random.Random(20261123)
start = date(2026, 10, 25)
days = []
tot = {"received": 0, "approved": 0, "rejected": 0, "failed": 0}
for offset in range(30):
    day = start + timedelta(days=offset)
    weekend = day.weekday() >= 5
    received = rng.randint(0, 3) if weekend else rng.randint(8, 24)
    failed_n = 1 if rng.random() < 0.12 and received else 0
    rejected = rng.randint(0, 1) if received > 10 else 0
    approved = max(received - failed_n - rejected - rng.randint(0, 2), 0)
    days.append(
        {
            "date": day.isoformat(),
            "received": received,
            "approved": approved,
            "rejected": rejected,
            "failed": failed_n,
        }
    )
    for k, v in (
        ("received", received),
        ("approved", approved),
        ("rejected", rejected),
        ("failed", failed_n),
    ):
        tot[k] += v
manual = int(tot["received"] * 0.37)
stats = {
    "range": {"from": start.isoformat(), "to": (start + timedelta(days=29)).isoformat()},
    "received": tot["received"],
    "throughput": days,
    "stageDurations": [
        {"stage": "text", "runs": tot["received"], "meanMs": 612},
        {"stage": "classify", "runs": tot["received"] - 2, "meanMs": 1874},
        {"stage": "extract", "runs": tot["received"] - 5, "meanMs": 9420},
        {"stage": "validate", "runs": tot["received"] - 7, "meanMs": 34},
        {"stage": "export", "runs": tot["approved"] - 3, "meanMs": 388},
    ],
    "failureRate": {"count": tot["failed"], "total": tot["received"]},
    "manualReviewRate": {"count": manual, "total": tot["received"] - tot["failed"] - 4},
    # About 2 h 41 min: automatic approvals take seconds, a person's decision hours.
    "meanTimeToDecisionMs": 9_663_412,
}
dump(OUT / "stats.json", stats)
for name, doc in docs:
    print(f"{doc['status']:<13} v{doc['version']:<3} {name}  actions={doc['availableActions']}")
