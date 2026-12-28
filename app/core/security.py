import secrets
from fastapi import Header, HTTPException
from app.core.config import settings


async def verify_api_key(x_api_key: str = Header(default="")):
    if not settings.APP_API_KEY or not secrets.compare_digest(
        x_api_key, settings.APP_API_KEY
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing X-API-Key header",
        )