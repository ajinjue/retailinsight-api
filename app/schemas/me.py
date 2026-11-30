from uuid import UUID

from pydantic import BaseModel


class UsageToday(BaseModel):
    questions_used: int
    questions_limit: int
    uploads_used: int
    uploads_limit: int


class MeResponse(BaseModel):
    user_id: UUID
    is_anonymous: bool
    usage: UsageToday
