"""GET /api/staff/llm/status (spec 6.1.1, 18.2): the provider chain for the
dashboard's AI model status strip. Any staff role. Never keys or URLs."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.staff_auth import StaffDep
from backend.db.connection import get_db
from backend.services import llm_status_service

router = APIRouter(prefix="/api/staff/llm", tags=["staff-llm"])


class ProviderStatusOut(BaseModel):
    position: int
    name: str
    model: str
    tier: str
    state: str
    reason: str | None
    available_again_at: datetime | None
    requests_today: int
    failures_today: int


class LlmStatusOut(BaseModel):
    providers: list[ProviderStatusOut]


@router.get("/status")
async def llm_status(staff: StaffDep, db: Annotated[AsyncSession, Depends(get_db)]) -> LlmStatusOut:
    statuses = await llm_status_service.chain_status(db)
    return LlmStatusOut(providers=[ProviderStatusOut(**vars(s)) for s in statuses])
