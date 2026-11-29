"""GraphQL read API at `POST /graphql` (contract: `docs/api/schema.graphql`).

- `router`: the FastAPI router (POST only, auth first, contract error codes);
- `schema`: `Query`, the limits (depth, aliases, tokens, cost; no introspection);
- `documents`, `stats`: the list and statistics queries, all through `scope_documents`;
- `types`: object types and how a document maps onto them (DataLoaders for nesting);
- `enums`, `scalars`: the contract's enums (checked against the backend's) and scalars.
"""

from digital_mailroom.api.graphql.router import GRAPHQL_PATH, create_graphql_router

__all__ = ["GRAPHQL_PATH", "create_graphql_router"]
