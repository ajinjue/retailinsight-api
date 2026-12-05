"""GET /api/me: the verified identity, guest flag and today's usage and limits."""

from fastapi import APIRouter, Request

from app.auth import CurrentUser
from app.config import Settings
from app.db import Database
from app.schemas.me import MeResponse, UsageToday
from app.usage import usage_today

router = APIRouter()


@router.get("/me")
def get_me(user: CurrentUser, request: Request) -> MeResponse:
    settings: Settings = request.app.state.settings
    database: Database = request.app.state.database
    if user.is_anonymous:
        questions_limit, uploads_limit = settings.daily_questions_guest, 0
    else:
        questions_limit, uploads_limit = settings.daily_questions_registered, settings.daily_uploads
    with database.connection() as conn:
        counts = usage_today(conn, user_id=user.id)
    usage = UsageToday(
        questions_used=counts.questions,
        questions_limit=questions_limit,
        uploads_used=counts.uploads,
        uploads_limit=uploads_limit,
    )
    return MeResponse(user_id=user.id, is_anonymous=user.is_anonymous, usage=usage)
