"""The served GraphQL schema is the contract, and its enums are the backend's codes.

- The Strawberry schema, printed, equals `docs/api/schema.graphql` after normalising
  both sides the same way: descriptions dropped and type definitions sorted by name.
  Field, argument and enum value order, nullability, default values and the union are
  compared as they are.
- Each backend code registry equals (or, for the families with stage-3 codes, is a
  subset of) the matching GraphQL enum, so a new code cannot ship without the contract.
"""

import os
import re
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Final

import pytest
from graphql import (
    GraphQLEnumType,
    GraphQLInputObjectType,
    GraphQLInterfaceType,
    GraphQLObjectType,
    GraphQLSchema,
    build_schema,
    print_schema,
)

from digital_mailroom.api.graphql import enums
from digital_mailroom.api.graphql.schema import schema as served_schema
from digital_mailroom.db import models
from digital_mailroom.domain import document as domain_document
from digital_mailroom.domain import status as domain_status
from digital_mailroom.domain.rules.consistency import ConsistencyCheck, ProblemKind
from digital_mailroom.domain.rules.customer_email import CustomerEmailRule, CustomerEmailRuleKind
from digital_mailroom.domain.rules.invoice import InvoiceRule, InvoiceRuleKind
from digital_mailroom.domain.rules.trainee_request import TraineeRequestRule, TraineeRequestRuleKind
from digital_mailroom.export import webhook
from digital_mailroom.extraction.ksef.variants import UnsupportedVariant
from digital_mailroom.llm.provider import INVALID_MODEL_ANSWER, LLM_REQUEST_REJECTED
from digital_mailroom.pipeline import contracts
from digital_mailroom.pipeline.stages import codes as stage_codes
from digital_mailroom.pipeline.stages import export as export_stage
from digital_mailroom.pipeline.stages import extract as extract_stage
from digital_mailroom.review import codes as review_codes

# compose.test.yaml mounts docs/api at CONTRACT_DIR; on a host checkout it is two levels
# above the backend.
CONTRACT_CANDIDATES: Final = tuple(
    Path(directory) / "schema.graphql"
    for directory in (
        os.environ.get("CONTRACT_DIR", ""),
        str(Path(__file__).resolve().parents[3] / "docs" / "api"),
    )
    if directory
)


def _contract_source() -> str:
    for candidate in CONTRACT_CANDIDATES:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    pytest.skip("docs/api/schema.graphql is not available in this container")


def _strip_descriptions(schema: GraphQLSchema) -> GraphQLSchema:
    schema.description = None
    for graphql_type in schema.type_map.values():
        if graphql_type.name.startswith("__"):
            continue
        graphql_type.description = None
        if isinstance(graphql_type, GraphQLObjectType | GraphQLInterfaceType):
            for graphql_field in graphql_type.fields.values():
                graphql_field.description = None
                for argument in graphql_field.args.values():
                    argument.description = None
        elif isinstance(graphql_type, GraphQLInputObjectType):
            for input_field in graphql_type.fields.values():
                input_field.description = None
        elif isinstance(graphql_type, GraphQLEnumType):
            for value in graphql_type.values.values():
                value.description = None
    return schema


def normalised_sdl(sdl: str) -> str:
    """SDL without descriptions, one definition per block, blocks sorted by name."""
    printed = print_schema(_strip_descriptions(build_schema(sdl)))
    blocks = [block.strip() for block in re.split(r"\n\n(?=\S)", printed) if block.strip()]
    return "\n\n".join(sorted(blocks, key=lambda block: block.split()[1])) + "\n"


def test_served_schema_matches_the_contract() -> None:
    contract = normalised_sdl(_contract_source())
    served = normalised_sdl(served_schema.as_str())
    assert served == contract


def test_normalising_keeps_meaningful_differences() -> None:
    query = "type Query { a(x: Int = 1): [String!]! }"
    base = normalised_sdl(query + ' enum E { "d" B A }')
    assert base == normalised_sdl("enum E { B A } " + query)
    assert base != normalised_sdl("type Query { a(x: Int = 2): [String!]! } enum E { B A }")
    assert base != normalised_sdl("type Query { a(x: Int = 1): [String!] } enum E { B A }")
    assert base != normalised_sdl(query + " enum E { A B }")


def _values(enum_class: type[StrEnum]) -> list[str]:
    return [member.value for member in enum_class]


def _names_are_values(enum_class: type[StrEnum]) -> bool:
    return all(member.name == member.value for member in enum_class)


EQUAL_TO_BACKEND: Final = [
    (enums.DocumentStatus, domain_status.DocumentStatus),
    (enums.Stage, domain_status.Stage),
    (enums.StageOutcome, domain_status.StageOutcome),
    (enums.DocType, domain_document.DocType),
    (enums.ContentKind, domain_document.ContentKind),
    (enums.FieldState, domain_document.FieldState),
    (enums.Department, models.Department),
    (enums.UserRole, models.UserRole),
    (enums.DocumentAction, review_codes.DocumentAction),
    (enums.RejectionReason, review_codes.RejectionReason),
    (enums.ReviewDecision, review_codes.ReviewDecision),
    (enums.ReviewAction, review_codes.ReviewAction),
]


@pytest.mark.parametrize(("graphql_enum", "backend_enum"), EQUAL_TO_BACKEND)
def test_enum_equals_its_backend_registry(
    graphql_enum: type[StrEnum], backend_enum: type[StrEnum]
) -> None:
    assert _values(graphql_enum) == _values(backend_enum)


@pytest.mark.parametrize(
    "graphql_enum",
    [graphql_enum for graphql_enum, _ in EQUAL_TO_BACKEND]
    + [
        enums.FindingCode,
        enums.FindingKind,
        enums.StageErrorCode,
        enums.FieldStateBasis,
        enums.DocumentOrder,
    ],
)
def test_graphql_enum_values_are_the_codes(graphql_enum: type[StrEnum]) -> None:
    # Strawberry names GraphQL values after member names; they must be the codes.
    assert _names_are_values(graphql_enum)


def _module_codes(module: object, names: list[str]) -> set[str]:
    return {getattr(module, name) for name in names}


def backend_finding_codes() -> set[str]:
    return (
        set(_values(ConsistencyCheck))
        | set(_values(InvoiceRule))
        | set(_values(TraineeRequestRule))
        | set(_values(CustomerEmailRule))
        | {INVALID_MODEL_ANSWER}
        | _module_codes(
            contracts,
            [
                "UNKNOWN_DOC_TYPE",
                "FAKE_PROVIDER_UNKNOWN_FILE",
                "UNSUPPORTED_VARIANT",
                "NO_EXTRACTOR_FOR_TYPE",
                "BANK_ACCOUNT_CHANGED",
                "NEW_SUPPLIER_ACCOUNT",
                "BANK_ACCOUNT_OTHER_SELLER",
                "SELLER_NAME_OTHER_NIP",
            ],
        )
        | _module_codes(stage_codes, ["KSEF_SCHEMA_INVALID", "INVALID_EXTRACTION"])
    )


def backend_finding_kinds() -> set[str]:
    return (
        set(_values(ProblemKind))
        | set(_values(InvoiceRuleKind))
        | set(_values(TraineeRequestRuleKind))
        | set(_values(CustomerEmailRuleKind))
        | set(_values(UnsupportedVariant))
        | {extract_stage.SOURCE_KSEF_XML, extract_stage.SOURCE_MODEL}
    )


def backend_stage_error_codes() -> set[str]:
    return (
        _module_codes(contracts, ["UNEXPECTED_ERROR", "STAGE_TIMEOUT", "INVALID_STAGE_RESULT"])
        | _module_codes(
            stage_codes,
            [
                "FILE_NOT_FOUND",
                "UNSUPPORTED_FILE_TYPE",
                "CORRUPT_FILE",
                "LLM_PROVIDER_NOT_CONFIGURED",
                "LLM_PROVIDER_UNAVAILABLE",
                "INVALID_STAGE_INPUT",
            ],
        )
        | {
            LLM_REQUEST_REJECTED,
            export_stage.EXPORT_INVALID_DATA,
            export_stage.NO_EXPORTER_FOR_TYPE,
        }
        | _module_codes(
            webhook,
            [
                "WEBHOOK_TIMEOUT",
                "WEBHOOK_UNREACHABLE",
                "WEBHOOK_BUSY",
                "WEBHOOK_SERVER_ERROR",
                "WEBHOOK_REJECTED",
                "WEBHOOK_UNEXPECTED_STATUS",
                "WEBHOOK_UNEXPECTED_RESPONSE",
            ],
        )
    )


@pytest.mark.parametrize(
    ("graphql_enum", "backend_codes"),
    [
        (enums.FindingCode, backend_finding_codes),
        (enums.FindingKind, backend_finding_kinds),
        (enums.StageErrorCode, backend_stage_error_codes),
    ],
)
def test_backend_codes_are_in_the_graphql_enum(
    graphql_enum: type[StrEnum], backend_codes: Callable[[], set[str]]
) -> None:
    codes = backend_codes()
    graphql_values = set(_values(graphql_enum))
    assert codes <= graphql_values, f"missing in the contract: {sorted(codes - graphql_values)}"
    assert graphql_values <= codes, sorted(graphql_values - codes)


def test_field_state_code_is_not_a_finding_code() -> None:
    # Field-state rows are `fieldStates`, never `findings`.
    assert contracts.FIELD_STATE not in set(_values(enums.FindingCode))
