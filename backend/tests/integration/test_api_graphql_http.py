"""`POST /graphql` as HTTP: authentication, methods, bodies, limits and error codes."""

from typing import Any

import pytest
from test_api_graphql_support import GqlEnv, gql_env

from digital_mailroom.api.auth import AUTH_COOKIE_NAME
from digital_mailroom.api.graphql import types as graphql_types

__all__ = ["gql_env"]

ALLOWED_ORIGIN = "http://localhost:8080"


async def test_without_a_session_no_graphql_runs(gql_env: GqlEnv) -> None:
    response = await gql_env.post(None, "{ me { id } }")
    assert response.status_code == 401
    assert response.json() == {"code": "not_authenticated"}

    bad_token = await gql_env.client.post(
        "/graphql",
        json={"query": "{ me { id } }"},
        headers={"Authorization": "Bearer not-a-token"},
    )
    assert bad_token.status_code == 401
    assert bad_token.json() == {"code": "not_authenticated"}


async def test_the_session_cookie_works_with_an_allowed_origin(gql_env: GqlEnv) -> None:
    cookies = {AUTH_COOKIE_NAME: gql_env.accounting.token}
    gql_env.client.cookies.update(cookies)
    try:
        ok = await gql_env.client.post(
            "/graphql", json={"query": "{ me { role } }"}, headers={"Origin": ALLOWED_ORIGIN}
        )
        cross_site = await gql_env.client.post(
            "/graphql",
            json={"query": "{ me { role } }"},
            headers={"Origin": "http://evil.example"},
        )
        no_origin = await gql_env.client.post("/graphql", json={"query": "{ me { role } }"})
    finally:
        gql_env.client.cookies.clear()

    assert ok.status_code == 200
    assert ok.json() == {"data": {"me": {"role": "reviewer"}}}
    assert cross_site.status_code == 403
    assert cross_site.json() == {"code": "origin_not_allowed"}
    assert no_origin.status_code == 403


async def test_only_post_with_json(gql_env: GqlEnv) -> None:
    get = await gql_env.client.get(
        "/graphql", params={"query": "{ me { id } }"}, headers=gql_env.admin.headers
    )
    assert get.status_code == 405
    assert get.json() == {"code": "method_not_allowed"}

    plain = await gql_env.client.post(
        "/graphql",
        content=b"{ me { id } }",
        headers={**gql_env.admin.headers, "Content-Type": "text/plain"},
    )
    assert plain.status_code == 400
    assert plain.json() == {"code": "invalid_request"}

    broken = await gql_env.client.post(
        "/graphql",
        content=b'{"query": ',
        headers={**gql_env.admin.headers, "Content-Type": "application/json"},
    )
    assert broken.status_code == 400
    assert broken.json() == {"code": "invalid_request"}


async def test_no_graphiql_page(gql_env: GqlEnv) -> None:
    response = await gql_env.client.get(
        "/graphql", headers={**gql_env.admin.headers, "Accept": "text/html"}
    )
    assert response.status_code == 405
    assert "graphiql" not in response.text.lower()


async def test_introspection_is_off_but_typename_works(gql_env: GqlEnv) -> None:
    errors = await gql_env.errors(gql_env.admin, "{ __schema { types { name } } }")
    assert errors[0]["extensions"]["code"] == "invalid_request"
    errors = await gql_env.errors(gql_env.admin, '{ __type(name: "Document") { name } }')
    assert errors[0]["extensions"]["code"] == "invalid_request"

    data = await gql_env.query(gql_env.admin, "{ __typename me { __typename } }")
    assert data == {"__typename": "Query", "me": {"__typename": "User"}}


@pytest.mark.parametrize(
    "query",
    [
        "{ me { id ",  # syntax
        "{ me { nope } }",  # unknown field
        '{ documents(page: { first: "x" }) { totalCount } }',  # wrong literal type
        "query($id: ID!) { document(id: $id) { id } }",  # missing variable
    ],
)
async def test_client_errors_are_invalid_request(gql_env: GqlEnv, query: str) -> None:
    errors = await gql_env.errors(gql_env.admin, query)
    assert all(error["extensions"]["code"] == "invalid_request" for error in errors)


async def test_the_deepest_queries_the_schema_allows_pass_the_depth_limit(
    gql_env: GqlEnv,
) -> None:
    # The schema has no cycles, so no valid query is deeper than these (5 levels); the
    # depth limit is a second line behind the token, alias and cost limits.
    query = (
        "fragment F on Document { review { reviewer { id } } fieldStates { findings { code } }"
        " extracted { ... on Invoice { seller { name } } } } "
        "{ documents { nodes { ...F } } failedDocuments { nodes { ...F } } }"
    )
    assert await gql_env.query(gql_env.admin, query)


async def test_alias_and_cost_limits(gql_env: GqlEnv) -> None:
    many_aliases = "{ " + " ".join(f"a{i}: me {{ id }}" for i in range(20)) + " }"
    errors = await gql_env.errors(gql_env.admin, many_aliases)
    assert errors[0]["extensions"]["code"] == "invalid_request"

    # Ten full pages of 100 documents with every nested list: refused before running.
    page = (
        "documents(page: { first: 100 }) { nodes { id version status docType department "
        "findings { code kind field passed params stage } fieldStates { path state basis "
        "start end rule findings { code kind field passed params stage } } stageRuns { id "
        "stage attempt outcome startedAt finishedAt durationMs errorCode errorMessage model }"
        " } }"
    )
    expensive = "{ " + " ".join(f"p{i}: {page}" for i in range(10)) + " }"
    errors = await gql_env.errors(gql_env.admin, expensive)
    assert errors[0]["extensions"]["code"] == "invalid_request"
    assert "expensive" in errors[0]["message"]

    # One such page is allowed.
    assert await gql_env.query(gql_env.admin, "{ " + page + " }")


async def test_a_failing_resolver_is_masked_internal_error(
    gql_env: GqlEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = await gql_env.add_document()

    def explode(*_: Any, **__: Any) -> list[Any]:
        raise RuntimeError("secret detail /data/documents/xyz")

    monkeypatch.setattr(graphql_types, "available_actions", explode)

    response = await gql_env.post(
        gql_env.admin,
        "query($id: ID!) { document(id: $id) { id availableActions } }",
        {"id": str(document.id)},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["data"] == {"document": None}
    (error,) = payload["errors"]
    assert error["message"] == "Internal error."
    assert error["path"] == ["document", "availableActions"]
    assert error["extensions"]["code"] == "internal_error"
    assert "secret" not in response.text
