"""ASGI entrypoint: uv run uvicorn app.main:app. The factory lives in app/factory.py."""

from app.factory import create_app

app = create_app()
