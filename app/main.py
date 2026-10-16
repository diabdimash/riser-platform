"""The web service: the JSON API and the pages, two front doors onto one core.

``uvicorn app.main:app``. Both doors call the same functions in the context
modules (ADR-0015); neither holds a rule of its own.
"""

from __future__ import annotations

from fastapi import FastAPI

from . import web
from .api import api

app = FastAPI(
    title="Riser inspection platform",
    version="0.1.0",
    description="Reads inspector shorthand off riser-joint photographs and "
    "produces the inspection spreadsheets.",
)


@app.get("/health")
def health():
    return {"status": "ok"}


app.include_router(api)
web.install(app)
