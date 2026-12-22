# backend/app/api/v1/app_info.py
# What the phone apps check when they start: the latest Android version on Google Play and the
# oldest one the server still works with (set by app admins; app/services/app_release.py).

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_db
from app.services import app_release

router = APIRouter(prefix="/app", tags=["App"])


@router.get("/android")
async def android_release(db: AsyncSession = Depends(get_db)):
    """No sign-in needed: an app too old to sign in still has to learn that it must update."""
    return {"success": True, "data": app_release.public(await app_release.get_release(db))}
