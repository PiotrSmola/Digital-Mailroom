"""REST API mounted under `/api`.

Feature routers (auth, documents, exports) are included into `api_router` as they are
added in later stages. It is empty for now.
"""

from fastapi import APIRouter

API_PREFIX = "/api"

api_router = APIRouter(prefix=API_PREFIX)
