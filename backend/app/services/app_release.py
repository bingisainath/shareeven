# backend/app/services/app_release.py

"""
The Android app's release policy, set by app admins (Admin → App updates):

- latest: the versionCode now on Google Play. Phones below it are "out of date": the app offers
  Google Play's in-app update, and admins can send them a one-time reminder to update.
- minimum: the oldest versionCode the server still works with. Below it the app shows only an
  "Update required" screen (for changes old apps can't handle). 0: no minimum.

Phones report their versionCode when they register for notifications (DeviceToken.app_version).
Apps from before that (0.9.11 and older) report nothing, so they count as out of date.
"""

import json
import logging
import uuid
from datetime import datetime, timezone

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import async_session_maker
from app.models.ai import AppSetting
from app.models.device import DeviceToken
from app.models.safety import AccountNotice
from app.services import notices as notices_service
from app.services import push
from app.websocket.routes import publish_users

logger = logging.getLogger(__name__)

RELEASE_KEY = "android_release"
PACKAGE = "com.shareeven.app"
STORE_URL = f"https://play.google.com/store/apps/details?id={PACKAGE}"
UPDATE_TITLE = "Update ShareEven"
DEFAULT_MESSAGE = "A new version of ShareEven is ready. Update from Google Play to get the latest fixes and features."
CHANNEL = "updates"  # Android notification channel (MainApplication.kt); older apps fall back to the default one


class AndroidRelease(BaseModel):
    latest_version_code: int = Field(0, ge=0, le=2_100_000_000)
    latest_version_name: str = Field("", max_length=40)
    min_version_code: int = Field(0, ge=0, le=2_100_000_000)

    @model_validator(mode="after")
    def _minimum_not_above_latest(self):
        if self.min_version_code > self.latest_version_code:
            raise ValueError("The minimum version can't be newer than the latest version")
        return self


async def get_release(db: AsyncSession) -> AndroidRelease:
    row = await db.get(AppSetting, RELEASE_KEY)
    if row is None:
        return AndroidRelease()
    try:
        return AndroidRelease.model_validate(json.loads(row.value))
    except (ValueError, TypeError):
        return AndroidRelease()  # a broken saved value never blocks the apps


async def save_release(db: AsyncSession, release: AndroidRelease) -> None:
    value = release.model_dump_json()
    row = await db.get(AppSetting, RELEASE_KEY)
    if row is None:
        db.add(AppSetting(key=RELEASE_KEY, value=value))
    else:
        row.value = value


def public(release: AndroidRelease) -> dict:
    return {**release.model_dump(), "store_url": STORE_URL, "package": PACKAGE}


def _outdated(latest: int):
    """Android phones below `latest` (or that never said which version they run)."""
    return (DeviceToken.platform == "android") & or_(DeviceToken.app_version.is_(None), DeviceToken.app_version < latest)


async def outdated_counts(db: AsyncSession, latest: int) -> dict:
    """How many phones (and people) a reminder for `latest` would reach, and which versions they run."""
    if latest <= 0:
        return {"phones": 0, "people": 0, "versions": []}
    phones, people = (await db.execute(
        select(func.count(), func.count(func.distinct(DeviceToken.user_id))).where(_outdated(latest))
    )).one()
    versions = (await db.execute(
        select(DeviceToken.app_version, func.count()).where(_outdated(latest))
        .group_by(DeviceToken.app_version).order_by(DeviceToken.app_version.desc().nulls_last())
    )).all()
    return {"phones": phones, "people": people, "versions": [{"version_code": v, "phones": n} for v, n in versions]}


async def send_reminder(latest: int, message: str) -> None:
    """
    Background task: a notice for each person with an out-of-date phone (Settings → Notices), and a
    notification to those phones only. Runs in its own session (the request has finished).
    """
    async with async_session_maker() as db:
        rows = (await db.execute(select(DeviceToken.user_id, DeviceToken.token).where(_outdated(latest)))).all()
        user_ids = sorted({u for u, _ in rows}, key=str)
        now = datetime.now(timezone.utc)
        notices = [AccountNotice(id=uuid.uuid4(), user_id=u, kind="app_update", title=UPDATE_TITLE, body=message, created_at=now)
                   for u in user_ids]
        db.add_all(notices)
        await db.commit()
        for n in notices:
            try:
                await publish_users([str(n.user_id)], {"type": "account_notice", "notice": notices_service.view(n)})
            except Exception:
                logger.warning("Couldn't send the update notice live to %s", n.user_id, exc_info=True)
        sent = await push.send_to_tokens(db, [t for _, t in rows], UPDATE_TITLE, message,
                                         {"type": "app_update", "url": STORE_URL}, CHANNEL)
        logger.info("Update reminder for versionCode %s: %s people, %s of %s phones accepted", latest, len(user_ids), sent, len(rows))
