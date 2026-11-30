"""Database access: the lazily opened pool and the user-scoped repository layer."""

from app.db.pool import Database

__all__ = ["Database"]
