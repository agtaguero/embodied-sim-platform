"""Stable ASGI entry point; service composition lives in app.factory."""
from .app.factory import create_app

app = create_app()
