"""HTTP routes split by domain."""

from __future__ import annotations

from fastapi import FastAPI
from slowapi import Limiter

from . import health, resources, sessions, skills, streams


def register_routes(app: FastAPI, limiter: Limiter) -> None:
    """Mount all route modules onto the app, sharing one rate limiter."""
    health.register(app, limiter)
    skills.register(app, limiter)
    sessions.register(app, limiter)
    resources.register(app, limiter)
    streams.register(app, limiter)
