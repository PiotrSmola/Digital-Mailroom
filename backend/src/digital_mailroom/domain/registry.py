"""The document types: schema, fields, rules, department and exporter of each, in one place.

A type is its Pydantic model (the extraction target), the kind of each of its fields (how
a value is found again in the source text, or `model_judgement` when it cannot be), the
codes of its rules, the department that handles it, whether a clean document is approved
without a person (`auto_approve`) and its exporter (`Exporter`; None: APPROVED is final).
The language-model prompt of a type joins this record when the providers of stage 3 use it.

The exporter here is the only record of which types are exported: `export.has_exporter`
(the runner, the review actions) and the `export` stage derive it from this registry.

Field paths are those of the model's JSON data (`trainee_number`, `lines[*].name` with
`[*]` for any list index). The field kinds mirror the grounding kinds of
`extraction.grounding` (stage 3): `text`, `name`, `identifier`, `date`, plus `email`
here; `model_judgement` fields are never grounded and show as `model_judgement`.

The invoice is listed for its model, department and exporter; its field kinds and rules
live with the invoice code (`domain.rules.consistency`, `domain.rules.invoice`, the
grounding registry of stage 3) and are not repeated here.
"""

import dataclasses
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel

from digital_mailroom.db.models import Department
from digital_mailroom.domain.document import DocType
from digital_mailroom.domain.rules.customer_email import CustomerEmailRule
from digital_mailroom.domain.rules.trainee_request import TraineeRequestRule
from digital_mailroom.domain.types.customer_email import CustomerEmail
from digital_mailroom.domain.types.invoice import Invoice
from digital_mailroom.domain.types.trainee_request import TraineeRequest


class FieldKind(StrEnum):
    TEXT = "text"  # free text: case, whitespace and dashes do not matter
    NAME = "name"  # a person's or company's name
    IDENTIFIER = "identifier"  # a number or code: a whole token, not part of a longer one
    DATE = "date"  # ISO in the data; 12.03.2026, 12 marca 2026 ... in the text
    EMAIL = "email"  # an e-mail address, without case
    MODEL_JUDGEMENT = "model_judgement"  # not in the text by nature: never grounded


class Exporter(StrEnum):
    """How the `export` stage delivers an APPROVED document (APPROVED -> EXPORTED)."""

    WEBHOOK = "webhook"  # the signed invoice webhook (`export.webhook`, docs/webhook.md)


@dataclasses.dataclass(frozen=True, slots=True)
class FieldSpec:
    kind: FieldKind
    # Printed labels the value usually follows (for short values and evidence).
    labels: tuple[str, ...] = ()

    @property
    def groundable(self) -> bool:
        """Can the value be found in the source text? False for `model_judgement`."""
        return self.kind is not FieldKind.MODEL_JUDGEMENT


@dataclasses.dataclass(frozen=True, slots=True)
class DocTypeSpec:
    doc_type: DocType
    model: type[BaseModel]
    department: Department
    # Field path -> spec; empty for the invoice (see the module documentation).
    fields: Mapping[str, FieldSpec]
    # Every rule code of the type, in report order: a code without a failed finding is
    # recorded as passed.
    rule_codes: tuple[str, ...]
    # Fields a passed rule vouches for although they are not grounded in the text: an
    # exact match against our own records is as good as reading the value again.
    rule_confirmed_fields: Mapping[str, tuple[str, ...]] = dataclasses.field(
        default_factory=lambda: MappingProxyType({})
    )
    # APPROVED without a person when every rule passed and no field is uncertain.
    auto_approve: bool = True
    # How an APPROVED document of the type is exported; None: APPROVED is final.
    exporter: Exporter | None = None

    @property
    def groundable_fields(self) -> tuple[str, ...]:
        return tuple(path for path, spec in self.fields.items() if spec.groundable)


def _fields(**specs: FieldSpec) -> Mapping[str, FieldSpec]:
    return MappingProxyType(dict(specs))


TRAINEE_REQUEST_SPEC: Final = DocTypeSpec(
    doc_type=DocType.TRAINEE_REQUEST,
    model=TraineeRequest,
    department=Department.TRAINEE_OFFICE,
    fields=_fields(
        full_name=FieldSpec(FieldKind.NAME, labels=("imię i nazwisko", "kursant")),
        trainee_number=FieldSpec(FieldKind.IDENTIFIER, labels=("numer kursanta", "nr kursanta")),
        course_code=FieldSpec(FieldKind.IDENTIFIER, labels=("kod kursu", "kurs")),
        request_kind=FieldSpec(FieldKind.MODEL_JUDGEMENT),
        justification=FieldSpec(FieldKind.TEXT, labels=("uzasadnienie",)),
        request_date=FieldSpec(FieldKind.DATE, labels=("data",)),
    ),
    rule_codes=tuple(rule.value for rule in TraineeRequestRule),
    rule_confirmed_fields=MappingProxyType(
        {TraineeRequestRule.TRAINEE_REGISTRY.value: ("full_name", "trainee_number", "course_code")}
    ),
)

CUSTOMER_EMAIL_SPEC: Final = DocTypeSpec(
    doc_type=DocType.CUSTOMER_EMAIL,
    model=CustomerEmail,
    department=Department.CUSTOMER_SERVICE,
    fields=_fields(
        sender=FieldSpec(FieldKind.EMAIL, labels=("from",)),
        subject=FieldSpec(FieldKind.TEXT, labels=("subject",)),
        category=FieldSpec(FieldKind.MODEL_JUDGEMENT),
        urgency=FieldSpec(FieldKind.MODEL_JUDGEMENT),
        summary=FieldSpec(FieldKind.MODEL_JUDGEMENT),
    ),
    rule_codes=tuple(rule.value for rule in CustomerEmailRule),
)

INVOICE_SPEC: Final = DocTypeSpec(
    doc_type=DocType.INVOICE,
    model=Invoice,
    department=Department.ACCOUNTING,
    fields=_fields(),
    rule_codes=(),
    exporter=Exporter.WEBHOOK,
)

REGISTRY: Final[Mapping[DocType, DocTypeSpec]] = MappingProxyType(
    {spec.doc_type: spec for spec in (INVOICE_SPEC, TRAINEE_REQUEST_SPEC, CUSTOMER_EMAIL_SPEC)}
)


def spec_for(doc_type: DocType | None) -> DocTypeSpec | None:
    """The registered type, or None (`unknown`, or no type yet)."""
    return REGISTRY.get(doc_type) if doc_type is not None else None
