"""REST API mounted under `/api`.

Feature routers are included into `api_router` (conventions: `api/README.md`).
"""

from fastapi import APIRouter

from digital_mailroom.api.rest.auth import router as auth_router
from digital_mailroom.api.rest.documents import router as documents_router
from digital_mailroom.api.rest.exports import router as exports_router

API_PREFIX = "/api"

api_router = APIRouter(prefix=API_PREFIX)
api_router.include_router(auth_router)
api_router.include_router(documents_router)
api_router.include_router(exports_router)
