"""GET /api/me: the verified identity, guest flag and today's usage and limits."""

from fastapi import APIRouter, Request

from app.auth import CurrentUser
from app.config import Settings
from app.schemas.me import MeResponse, UsageToday

router = APIRouter()


@router.get("/me")
def get_me(user: CurrentUser, request: Request) -> MeResponse:
    settings: Settings = request.app.state.settings
    if user.is_anonymous:
        questions_limit, uploads_limit = settings.daily_questions_guest, 0
    else:
        questions_limit, uploads_limit = settings.daily_questions_registered, settings.daily_uploads
    # Used counts are placeholders until the usage module exists (TD-013).
    usage = UsageToday(
        questions_used=0,
        questions_limit=questions_limit,
        uploads_used=0,
        uploads_limit=uploads_limit,
    )
    return MeResponse(user_id=user.id, is_anonymous=user.is_anonymous, usage=usage)
