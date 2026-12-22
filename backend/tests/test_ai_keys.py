"""The app's AI key set from the admin console: encrypted, write-only, password-confirmed, logged without the key."""

import uuid

import pytest
from sqlalchemy import delete, select, update

from app.config.settings import settings
from app.models.admin import AdminAction
from app.models.ai import AppSetting
from app.models.user import User
from app.services import ai_keys
from app.services.receipt_ai import pipeline
from tests.conftest import PASSWORD

KEY = "sk-ant-api03-" + "A1b2C3d4" * 10 + "wxyz"
BASE = "/api/v1/admin/ai/keys"


@pytest.fixture
async def admin(db, make_user):
    user = await make_user("admin")
    await db.execute(update(User).where(User.id == uuid.UUID(user.id)).values(is_app_admin=True))
    await db.commit()
    yield user
    await db.execute(delete(AppSetting).where(AppSetting.key.like("ai_key:%")))
    await db.commit()


@pytest.fixture
def provider_says(monkeypatch):
    """The provider's check, faked: accepts KEY, rejects anything else."""
    async def verify(provider, key):
        if key != KEY:
            raise ai_keys.KeyProblem("The provider rejected this key. Check you copied all of it")
    monkeypatch.setattr(ai_keys, "verify", verify)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-ant-server-env-key")


async def test_admin_sets_key_and_scans_use_it(client, db, admin, make_user, provider_says):
    someone = await make_user()
    body = {"key": KEY, "current_password": PASSWORD, "reason": "rotating the key"}
    assert (await client.put(f"{BASE}/anthropic", json=body, headers=someone.headers)).status_code == 403
    r = await client.put(f"{BASE}/anthropic", json={**body, "current_password": "wrong-password"}, headers=admin.headers)
    assert r.status_code == 403 and "password" in r.json()["message"]

    # Not a key, or one the provider rejects: refused, and the message never repeats what was typed
    r = await client.put(f"{BASE}/anthropic", json={**body, "key": "hello"}, headers=admin.headers)
    assert r.status_code == 400 and "starts with sk-ant-" in r.json()["message"] and "hello" not in r.text
    wrong = "sk-ant-api03-" + "Z" * 60
    r = await client.put(f"{BASE}/anthropic", json={**body, "key": wrong}, headers=admin.headers)
    assert r.status_code == 400 and "rejected" in r.json()["message"] and wrong not in r.text

    r = await client.put(f"{BASE}/anthropic", json={**body, "key": f"  {KEY}\n"}, headers=admin.headers)
    assert r.status_code == 200, r.text
    keys = r.json()["data"]["keys"]["anthropic"]
    assert keys["source"] == "console" and keys["console_key"]["masked"] == "…wxyz" and keys["server_key"] is True
    assert KEY not in r.text and KEY[:-4] not in r.text  # write-only
    assert KEY not in (await client.get("/api/v1/admin/ai", headers=admin.headers)).text

    # Stored encrypted; the admin log has only the last four characters
    stored = (await db.execute(select(AppSetting.value).where(AppSetting.key == "ai_key:anthropic"))).scalar_one()
    assert KEY not in stored and KEY[7:30] not in stored
    log = (await db.execute(select(AdminAction).where(AdminAction.action == "ai_key_set"))).scalars().all()
    assert log[-1].details == {"provider": "anthropic", "key": "…wxyz"} and log[-1].reason == "rotating the key"

    # Scans use it straight away, without the server's workspace header
    user = await db.get(User, uuid.UUID(someone.id))
    assert await pipeline.resolve_key(db, user, "anthropic") == ("app", KEY)
    assert not ai_keys.is_server_key(KEY)

    # Removed: back to the server's .env key
    r = await client.post(f"{BASE}/anthropic/remove", json={"current_password": PASSWORD, "reason": "back to env"}, headers=admin.headers)
    assert r.status_code == 200 and r.json()["data"]["keys"]["anthropic"]["source"] == "server"
    db.expire_all()
    assert await pipeline.resolve_key(db, user, "anthropic") == ("app", "sk-ant-server-env-key")
    r = await client.post(f"{BASE}/anthropic/remove", json={"current_password": PASSWORD, "reason": "again"}, headers=admin.headers)
    assert r.status_code == 404


async def test_unreadable_key_falls_back_to_the_server_key(client, db, admin, make_user, provider_says, monkeypatch):
    body = {"key": KEY, "current_password": PASSWORD, "reason": "rotating"}
    assert (await client.put(f"{BASE}/anthropic", json=body, headers=admin.headers)).status_code == 200
    # The encryption secret changed on the server: the saved key can't be read, scans keep working
    monkeypatch.setattr(settings, "AI_KEY_ENCRYPTION_SECRET", "a-different-secret")
    db.expire_all()
    user = await db.get(User, uuid.UUID(admin.id))
    assert await pipeline.resolve_key(db, user, "anthropic") == ("app", "sk-ant-server-env-key")
    keys = (await client.get("/api/v1/admin/ai", headers=admin.headers)).json()["data"]["keys"]["anthropic"]
    assert keys["source"] == "server" and keys["console_key"]["readable"] is False


async def test_unknown_provider(client, admin, provider_says):
    r = await client.put(f"{BASE}/gemini", json={"key": KEY, "current_password": PASSWORD, "reason": "test"}, headers=admin.headers)
    assert r.status_code == 404
