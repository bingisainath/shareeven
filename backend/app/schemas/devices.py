"""Request bodies for the devices routes (app/api/v1/devices.py)."""

from typing import Literal, Optional
from pydantic import BaseModel, Field


class DeviceRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=512)
    platform: Literal["android", "ios"]
    # Newer Android apps decrypt and show chat notifications themselves (data-only pushes)
    renders_messages: bool = False
    # The app's versionCode, for update reminders (app/services/app_release.py)
    app_version: Optional[int] = Field(None, ge=1, le=2_100_000_000)


class RemoveDeviceRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=512)
