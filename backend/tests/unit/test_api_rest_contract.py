"""The REST document endpoints against `docs/api/openapi.yaml` (mounted at CONTRACT_DIR):
response and request members, enums, routes and their status codes."""

import os
import re
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel

from digital_mailroom.api.app import create_app
from digital_mailroom.api.rest.document_actions import (
    ActionResult,
    ApproveRequest,
    ReclassifyRequest,
    RejectRequest,
    RetryRequest,
    ReviewAssignmentRequest,
    RuleFieldState,
    RuleFinding,
    ValidateRequest,
    ValidationResult,
)
from digital_mailroom.config import get_settings
from digital_mailroom.review.codes import DocumentAction, RejectionReason

_CANDIDATES = (
    Path(os.environ.get("CONTRACT_DIR", "/contract")),
    Path(__file__).resolve().parents[3] / "docs" / "api",
)
CONTRACT_DIR = next((path for path in _CANDIDATES if (path / "openapi.yaml").is_file()), None)

pytestmark = pytest.mark.skipif(CONTRACT_DIR is None, reason="the API contract is not mounted")


@pytest.fixture(scope="module")
def openapi() -> dict[str, Any]:
    assert CONTRACT_DIR is not None
    loaded: dict[str, Any] = yaml.safe_load((CONTRACT_DIR / "openapi.yaml").read_text("utf-8"))
    return loaded


def _schema(openapi: dict[str, Any], name: str) -> dict[str, Any]:
    schema: dict[str, Any] = openapi["components"]["schemas"][name]
    return schema


def _aliases(model: type[BaseModel]) -> set[str]:
    return {field.alias or name for name, field in model.model_fields.items()}


@pytest.mark.parametrize(
    ("model", "name"),
    [
        (ActionResult, "ActionResult"),
        (ValidationResult, "ValidationResult"),
        (RuleFinding, "RuleFinding"),
        (RuleFieldState, "RuleFieldState"),
        (ApproveRequest, "ApproveRequest"),
        (ValidateRequest, "ValidateRequest"),
        (RejectRequest, "RejectRequest"),
        (RetryRequest, "RetryRequest"),
        (ReclassifyRequest, "ReclassifyRequest"),
        (ReviewAssignmentRequest, "ReviewAssignmentRequest"),
    ],
)
def test_models_have_the_contract_members(
    openapi: dict[str, Any], model: type[BaseModel], name: str
) -> None:
    schema = _schema(openapi, name)
    assert _aliases(model) == set(schema["properties"])
    required = {
        field.alias or field_name
        for field_name, field in model.model_fields.items()
        if field.is_required()
    }
    if name.endswith("Request"):
        assert required == set(schema.get("required", []))
    else:  # responses always send every required member
        assert set(schema.get("required", [])) <= _aliases(model)


def test_enums_match_the_contract(openapi: dict[str, Any]) -> None:
    assert [reason.value for reason in RejectionReason] == _schema(openapi, "RejectionReason")[
        "enum"
    ]
    assert CONTRACT_DIR is not None
    graphql = (CONTRACT_DIR / "schema.graphql").read_text("utf-8")
    block = re.search(r"enum DocumentAction \{(.*?)\}", graphql, re.DOTALL)
    assert block is not None
    values = re.findall(r"^\s+([a-z_]+)\s*$", block.group(1), re.MULTILINE)
    assert [action.value for action in DocumentAction] == values


def test_routes_and_status_codes_match_the_contract(openapi: dict[str, Any]) -> None:
    app = create_app(get_settings())
    ours = app.openapi()["paths"]
    for path in (
        "/api/documents/{id}/file",
        "/api/documents/{id}/pages/{n}.png",
        "/api/documents/{id}/approve",
        "/api/documents/{id}/validate",
        "/api/documents/{id}/reject",
        "/api/documents/{id}/retry",
        "/api/documents/{id}/reclassify",
        "/api/documents/{id}/assignment",
    ):
        assert path in ours, path
        for method, operation in openapi["paths"][path].items():
            success = {code for code in operation["responses"] if code.startswith("2")}
            assert success <= set(ours[path][method]["responses"]), (path, method)
            parameters = {p["name"] for p in ours[path][method].get("parameters", [])}
            contract = {
                p["name"] if "name" in p else p["$ref"].rsplit("/", 1)[-1]
                for p in operation.get("parameters", [])
            }
            expected = {"DocumentId": "id"}
            assert {expected.get(name, name) for name in contract} <= parameters, path
