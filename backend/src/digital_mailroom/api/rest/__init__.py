"""REST API mounted under `/api`.

Feature routers (documents now; auth and exports in later stages) are included into
`api_router`.
"""

from fastapi import APIRouter

from digital_mailroom.api.rest.documents import router as documents_router

API_PREFIX = "/api"

api_router = APIRouter(prefix=API_PREFIX)
api_router.include_router(documents_router)
