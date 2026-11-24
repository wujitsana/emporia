"""The one router of the session routes; every route module of the package registers on it."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()
