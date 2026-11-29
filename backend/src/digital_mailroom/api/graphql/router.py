"""`POST /graphql`: the panel's read API (Strawberry on FastAPI).

- POST with `application/json` only: no GET queries, no GraphiQL page, no multipart, no
  WebSocket subscriptions (the live channel is `/ws`). A GET is `405 method_not_allowed`;
  a body Strawberry cannot read (another content type, broken JSON, no query) is
  `400 invalid_request` in the contract's error shape.
- Authentication runs first, as a FastAPI dependency (`api/deps.current_user`): without a
  valid cookie or bearer token the answer is HTTP 401 `{"code": "not_authenticated"}`
  and no GraphQL runs. The Origin check of POST requests is the app's middleware.
- Every error in a response has `extensions.code` (`errors.normalise_error`).
"""

from typing import overload

from cross_web import HTTPException
from fastapi import Request, Response, WebSocket
from fastapi.routing import APIRoute
from strawberry.fastapi import GraphQLRouter
from strawberry.http import GraphQLHTTPResponse, process_result
from strawberry.types import ExecutionResult
from strawberry.types.unset import UNSET

from digital_mailroom.api.deps import CurrentUserDep, SessionDep, SettingsDep
from digital_mailroom.api.errors import ErrorCode, error_response
from digital_mailroom.api.graphql.context import GraphQLContext
from digital_mailroom.api.graphql.errors import normalise_error
from digital_mailroom.api.graphql.schema import schema

GRAPHQL_PATH = "/graphql"


async def get_context(
    user: CurrentUserDep, session: SessionDep, settings: SettingsDep
) -> GraphQLContext:
    return GraphQLContext(user=user, session=session, settings=settings)


class MailroomGraphQLRouter(GraphQLRouter[GraphQLContext, None]):
    async def process_result(
        self, request: Request, result: ExecutionResult
    ) -> GraphQLHTTPResponse:
        if result.errors:
            result.errors = [normalise_error(error) for error in result.errors]
        return process_result(result)

    @overload
    async def run(
        self, request: Request, context: GraphQLContext = UNSET, root_value: None = UNSET
    ) -> Response: ...

    @overload
    async def run(
        self, request: WebSocket, context: GraphQLContext = UNSET, root_value: None = UNSET
    ) -> WebSocket: ...

    async def run(
        self,
        request: Request | WebSocket,
        context: GraphQLContext = UNSET,
        root_value: None = UNSET,
    ) -> Response | WebSocket:
        try:
            return await super().run(request, context=context, root_value=root_value)
        except HTTPException as error:
            # Strawberry answers these in plain text; the contract wants its error body.
            return error_response(error.status_code, ErrorCode.INVALID_REQUEST)


def create_graphql_router() -> GraphQLRouter[GraphQLContext, None]:
    router = MailroomGraphQLRouter(
        schema,
        path=GRAPHQL_PATH,
        graphql_ide=None,
        allow_queries_via_get=False,
        multipart_uploads_enabled=False,
        context_getter=get_context,
        include_in_schema=False,
    )
    # Keep only `POST /graphql`: Strawberry also registers GET (GraphiQL, queries via
    # GET) and a WebSocket route for subscriptions, neither of which the API offers.
    router.routes = [
        route
        for route in router.routes
        if isinstance(route, APIRoute) and route.methods == {"POST"}
    ]
    return router
