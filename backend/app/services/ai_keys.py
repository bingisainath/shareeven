# backend/app/services/ai_keys.py

"""
The app's own AI keys (receipt scanning), set by app admins in Admin → Receipt AI instead of the
server's .env, so changing a key needs no redeploy.

- Stored encrypted (Fernet, app/services/secrets.py) under its own app setting. The encryption secret
  lives only in the server's environment (AI_KEY_ENCRYPTION_SECRET), so a copy of the database alone
  doesn't reveal the key.
- Write-only: nothing ever sends a saved key back. Admins see "…abcd" and when it was set.
- Checked with the provider before it's saved (listing models costs nothing), so a typo can't stop
  scanning.
- The .env key (ANTHROPIC_API_KEY / OPENAI_API_KEY) stays as the fallback: no console key, or one that
  can't be decrypted (the secret changed), means the server's key is used.
"""

import json
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import anthropic
import openai
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models.ai import AppSetting
from app.services import secrets

logger = logging.getLogger(__name__)

PROVIDERS = ("anthropic", "openai")
_FORMAT = {
    "anthropic": re.compile(r"^sk-ant-[A-Za-z0-9_\-]{20,300}$"),
    "openai": re.compile(r"^sk-[A-Za-z0-9_\-]{20,300}$"),
}


class KeyProblem(Exception):
    """Can't save this key. Safe to show (never contains the key)."""


def _setting_key(provider: str) -> str:
    return f"ai_key:{provider}"


def _env_key(provider: str) -> str:
    return (settings.ANTHROPIC_API_KEY if provider == "anthropic" else settings.OPENAI_API_KEY) or ""


async def _saved(db: AsyncSession, provider: str) -> Optional[dict]:
    row = await db.get(AppSetting, _setting_key(provider))
    if row is None:
        return None
    try:
        return json.loads(row.value)
    except ValueError:
        return None


async def app_key(db: AsyncSession, provider: str) -> str:
    """The key scans use: the admins' one if set and readable, else the server's ("" if neither)."""
    saved = await _saved(db, provider)
    if saved:
        key = secrets.decrypt(saved.get("encrypted"))
        if key:
            return key
        logger.error("The %s key saved in the admin console can't be decrypted (AI_KEY_ENCRYPTION_SECRET changed?); "
                     "using the server's key", provider)
    return _env_key(provider)


def is_server_key(api_key: str, provider: str = "anthropic") -> bool:
    """The .env key (the Anthropic workspace header only goes with that one)."""
    return bool(api_key) and api_key == _env_key(provider)


async def status(db: AsyncSession) -> dict:
    """What the admin console shows: where each provider's key comes from, never the key itself."""
    out = {}
    for provider in PROVIDERS:
        saved = await _saved(db, provider)
        readable = bool(saved and secrets.decrypt(saved.get("encrypted")))
        env = bool(_env_key(provider))
        out[provider] = {
            "source": "console" if readable else "server" if env else None,
            "console_key": {"masked": saved.get("masked"), "set_at": saved.get("set_at"), "readable": readable} if saved else None,
            "server_key": env,
        }
    return out


async def verify(provider: str, key: str) -> None:
    """Ask the provider whether the key works (listing models is free). Raises KeyProblem."""
    try:
        if provider == "anthropic":
            client = anthropic.AsyncAnthropic(api_key=key, timeout=15, max_retries=1)
            await client.models.list(limit=1)
        else:
            client = openai.AsyncOpenAI(api_key=key, timeout=15, max_retries=1)
            await client.models.list()
    except (anthropic.AuthenticationError, openai.AuthenticationError):
        raise KeyProblem("The provider rejected this key. Check you copied all of it")
    except (anthropic.PermissionDeniedError, openai.PermissionDeniedError):
        raise KeyProblem("This key isn't allowed to use the API (check its permissions)")
    except (anthropic.APIConnectionError, openai.APIConnectionError, anthropic.APITimeoutError, openai.APITimeoutError):
        raise KeyProblem("Couldn't reach the provider to check the key. Try again")
    except (anthropic.APIStatusError, openai.APIStatusError) as e:
        # Rate limited or overloaded: the key itself was accepted
        if e.status_code not in (429, 529):
            raise KeyProblem(f"The provider couldn't check this key (error {e.status_code}). Try again")


async def save(db: AsyncSession, provider: str, key: str) -> str:
    """Check, encrypt and store the key. Returns the masked form ("…abcd") for the log."""
    key = key.strip()
    if provider not in PROVIDERS:
        raise KeyProblem("Unknown provider")
    if not _FORMAT[provider].match(key):
        expected = "sk-ant-" if provider == "anthropic" else "sk-"
        raise KeyProblem(f"That doesn't look like a {provider.capitalize()} API key (it starts with {expected})")
    await verify(provider, key)
    masked = secrets.mask(key)
    value = json.dumps({"encrypted": secrets.encrypt(key), "masked": masked,
                        "set_at": datetime.now(timezone.utc).isoformat()})
    row = await db.get(AppSetting, _setting_key(provider))
    if row is None:
        db.add(AppSetting(key=_setting_key(provider), value=value))
    else:
        row.value = value
    return masked


async def remove(db: AsyncSession, provider: str) -> bool:
    """Back to the server's .env key. False if there was no console key."""
    row = await db.get(AppSetting, _setting_key(provider))
    if row is None:
        return False
    await db.delete(row)
    return True
