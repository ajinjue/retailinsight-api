from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class DatabaseHealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    database: Literal["ok"] = "ok"


class PurgeHealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    purge: Literal["ok"] = "ok"
