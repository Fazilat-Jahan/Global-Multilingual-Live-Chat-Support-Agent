"""Authenticated placeholders for staff routes built in later phases (spec
18.2): knowledge base (23), analytics (25), widget settings (24). They
enforce the final role (admin where the spec says so) and answer 501, so
the dashboard can be built against the real auth behaviour now."""

from fastapi import APIRouter

from backend.api.errors import ApiError
from backend.auth.staff_auth import AdminDep, StaffDep

router = APIRouter(prefix="/api/staff", tags=["staff-pending"])


def _not_yet(feature: str) -> ApiError:
    return ApiError(501, "NOT_IMPLEMENTED", f"{feature} is not available yet.")


# --- knowledge base (phase 23) [admin] ---------------------------------------------


@router.get("/knowledge-base/documents")
@router.post("/knowledge-base/documents")
@router.get("/knowledge-base/documents/{document_id}")
@router.put("/knowledge-base/documents/{document_id}")
@router.delete("/knowledge-base/documents/{document_id}")
@router.post("/knowledge-base/sync")
@router.post("/knowledge-base/test-query")
async def knowledge_base_pending(admin: AdminDep) -> None:
    raise _not_yet("Knowledge base management")


# --- analytics (phase 25) --------------------------------------------------------------


@router.get("/analytics/summary")
@router.get("/analytics/timeseries")
@router.get("/analytics/unanswered")
async def analytics_pending(staff: StaffDep) -> None:
    raise _not_yet("Analytics")


@router.get("/analytics/usage")
async def analytics_usage_pending(admin: AdminDep) -> None:
    raise _not_yet("Usage analytics")


# --- widget settings (phase 24) [admin] -------------------------------------------------


@router.get("/widget-settings")
@router.put("/widget-settings")
@router.post("/widget-settings/logo")
async def widget_settings_pending(admin: AdminDep) -> None:
    raise _not_yet("Widget settings")
