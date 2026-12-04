"""The GraphQL schema: `Query`, the limits, and the Strawberry `Schema` itself.

The schema is `docs/api/schema.graphql`; `test_api_graphql_schema.py` prints this one
and compares the two (descriptions and definition order aside).

Limits (a single panel query stays far below each):

- no introspection: the panel and its codegen read `docs/api/schema.graphql`, so
  `__schema`/`__type` are refused (`__typename` stays);
- depth at most `MAX_DEPTH`, at most `MAX_ALIASES` aliases and `MAX_TOKENS` tokens;
- an estimated cost at most `MAX_COST` (`cost.QueryCostLimit`: a field costs 1, and the
  selection under a list root such as `documents` counts once per requested node).

Every root field reads through `scope_documents` (`api/scope.py`).
"""

import uuid
from typing import Any, Final

import strawberry
from graphql import GraphQLError
from strawberry.extensions import (
    AddValidationRules,
    DisableIntrospection,
    MaxAliasesLimiter,
    MaxTokensLimiter,
    QueryDepthLimiter,
)
from strawberry.schema.config import StrawberryConfig
from strawberry.types import ExecutionContext

from digital_mailroom.api.graphql import enums
from digital_mailroom.api.graphql.cost import QueryCostLimit
from digital_mailroom.api.graphql.documents import (
    DocumentConnection,
    DocumentFilterInput,
    PageInput,
    documents_connection,
    documents_statement,
    failed_documents_connection,
)
from digital_mailroom.api.graphql.review_history import ReviewHistoryPage, review_history_page
from digital_mailroom.api.graphql.scalars import SCALAR_MAP
from digital_mailroom.api.graphql.stats import DateRangeInput, Stats, compute_stats
from digital_mailroom.api.graphql.types import DocumentNode, GraphQLInfo, UserNode
from digital_mailroom.db.models import Document

MAX_DEPTH: Final = 8
MAX_ALIASES: Final = 15
MAX_TOKENS: Final = 2000


@strawberry.type(name="Query")
class Query:
    @strawberry.field
    def me(self, info: GraphQLInfo) -> UserNode:
        user = info.context.user
        return UserNode.build(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            department=user.department,
        )

    @strawberry.field
    def documents(
        self,
        info: GraphQLInfo,
        filter: DocumentFilterInput | None = strawberry.UNSET,
        page: PageInput | None = strawberry.UNSET,
        order: enums.DocumentOrder | None = enums.DocumentOrder.received_at_desc,
    ) -> DocumentConnection:
        return documents_connection(
            info.context.db,
            info.context.user,
            filter or None,
            page or None,
            order or enums.DocumentOrder.received_at_desc,
            today=info.context.review_day,
        )

    @strawberry.field
    async def document(self, info: GraphQLInfo, id: strawberry.ID) -> DocumentNode | None:
        try:
            document_id = uuid.UUID(str(id))
        except ValueError:
            return None  # indistinguishable from a missing or out-of-scope document
        row: Document | None = await info.context.db.scalar(
            documents_statement(info.context.user).where(Document.id == document_id)
        )
        return DocumentNode(row=row) if row is not None else None

    @strawberry.field
    async def review_history(
        self,
        info: GraphQLInfo,
        document_id: strawberry.ID,
        before_sequence: int | None = strawberry.UNSET,
    ) -> ReviewHistoryPage:
        return await review_history_page(
            info.context.db,
            info.context.user,
            str(document_id),
            None if before_sequence is strawberry.UNSET else before_sequence,
        )

    @strawberry.field
    def failed_documents(
        self, info: GraphQLInfo, page: PageInput | None = strawberry.UNSET
    ) -> DocumentConnection:
        return failed_documents_connection(info.context.db, info.context.user, page or None)

    @strawberry.field
    async def stats(self, info: GraphQLInfo, range: DateRangeInput) -> Stats:
        return await compute_stats(info.context.db, info.context.user, range.from_, range.to)


class MailroomSchema(strawberry.Schema):
    def process_errors(
        self, errors: list[GraphQLError], execution_context: ExecutionContext | None = None
    ) -> None:
        """Strawberry logs every error by default; client errors are not worth a log line,
        and resolver failures are logged once, with a correlation id, by
        `errors.normalise_error`."""


def create_schema() -> strawberry.Schema:
    # Factories: Strawberry builds fresh extension instances for each request.
    extensions: list[Any] = [
        DisableIntrospection,
        lambda: QueryDepthLimiter(max_depth=MAX_DEPTH),
        lambda: MaxAliasesLimiter(max_alias_count=MAX_ALIASES),
        lambda: MaxTokensLimiter(max_token_count=MAX_TOKENS),
        lambda: AddValidationRules([QueryCostLimit]),
    ]
    return MailroomSchema(
        query=Query,
        config=StrawberryConfig(auto_camel_case=True, scalar_map=SCALAR_MAP),
        extensions=extensions,
    )


schema: Final = create_schema()
