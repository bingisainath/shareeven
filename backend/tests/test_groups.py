async def _details(client, user, conversation_id):
    r = await client.get(f"/api/v1/conversations/{conversation_id}", headers=user.headers)
    return r


async def _system_messages(client, user, conversation_id):
    r = await client.get(f"/api/v1/conversations/{conversation_id}/messages", headers=user.headers)
    return [m["text"] for m in r.json()["data"] if m["message_type"] == "system"]


async def test_only_admins_can_change_group(client, make_user, make_group):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    r = await client.patch(f"/api/v1/conversations/{group}", json={"title": "Hacked"}, headers=member.headers)
    assert r.status_code == 403
    r = await client.post(f"/api/v1/conversations/{group}/members", json={"user_ids": [owner.id]}, headers=member.headers)
    assert r.status_code == 403


async def test_rename_posts_system_message(client, make_user, make_group, events):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    r = await client.patch(f"/api/v1/conversations/{group}", json={"title": "New name"}, headers=owner.headers)
    assert r.status_code == 200
    assert (await _details(client, member, group)).json()["data"]["title"] == "New name"
    assert any("renamed the group" in t for t in await _system_messages(client, member, group))
    assert any(p["type"] == "conversation_updated" for _, p in events)


async def test_added_member_is_notified(client, make_user, make_group, events):
    owner, member, newcomer = await make_user(), await make_user(), await make_user()
    group = await make_group(owner, [member])
    events.clear()
    r = await client.post(f"/api/v1/conversations/{group}/members", json={"user_ids": [newcomer.id]}, headers=owner.headers)
    assert r.status_code == 200
    created = [ids for ids, p in events if p["type"] == "conversation_created"]
    assert created == [[newcomer.id]]
    assert (await _details(client, newcomer, group)).status_code == 200


async def test_removed_member_loses_access(client, make_user, make_group, events):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    r = await client.delete(f"/api/v1/conversations/{group}/members/{member.id}", headers=owner.headers)
    assert r.status_code == 200
    assert (await _details(client, member, group)).status_code == 404
    assert any(p["type"] == "conversation_removed" and ids == [member.id] for ids, p in events)


async def test_last_admin_leaving_promotes_someone(client, make_user, make_group):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    assert (await client.delete(f"/api/v1/conversations/{group}/members/{owner.id}", headers=owner.headers)).status_code == 200
    members = (await _details(client, member, group)).json()["data"]["members"]
    assert [(m["id"], m["role"]) for m in members] == [(member.id, "admin")]


async def test_group_needs_at_least_one_admin(client, make_user, make_group):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    r = await client.patch(f"/api/v1/conversations/{group}/members/{owner.id}", json={"role": "member"}, headers=owner.headers)
    assert r.status_code == 400


async def test_cannot_leave_a_dm(client, make_user, make_dm):
    a, b = await make_user(), await make_user()
    dm = await make_dm(a, b)
    r = await client.delete(f"/api/v1/conversations/{dm}/members/{a.id}", headers=a.headers)
    assert r.status_code == 400


async def _delete(client, user, conversation_id, **params):
    return await client.delete(f"/api/v1/conversations/{conversation_id}", params=params, headers=user.headers)


async def test_only_admins_can_delete_a_group(client, make_user, make_group, make_dm):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    assert (await _delete(client, member, group)).status_code == 403
    dm = await make_dm(owner, member)
    assert (await _delete(client, owner, dm)).status_code == 400


async def test_deleted_group_stays_readable_but_read_only(client, db, make_user, make_group, events):
    import uuid
    from app.services import safety

    owner, member, outsider = await make_user(), await make_user(), await make_user()
    group = await make_group(owner, [member])
    events.clear()
    r = await _delete(client, owner, group)
    assert r.status_code == 200, r.text
    assert any(p["type"] == "conversation_updated" for _, p in events)

    details = (await _details(client, member, group)).json()["data"]
    assert details["deleted_at"] and details["deleted_by_name"] == owner.username
    assert details["can_restore"] is False  # only admins
    assert (await _details(client, owner, group)).json()["data"]["can_restore"] is True
    assert any("deleted this group" in t for t in await _system_messages(client, member, group))
    listed = (await client.get("/api/v1/conversations", headers=member.headers)).json()["data"]
    assert next(c for c in listed if c["id"] == group)["deletedAt"]

    # No new messages, changes, members or expenses
    assert await safety.direct_message_refusal(db, uuid.UUID(group), uuid.UUID(member.id)) == safety.GROUP_DELETED
    r = await client.patch(f"/api/v1/conversations/{group}", json={"title": "Back"}, headers=owner.headers)
    assert r.status_code == 400
    r = await client.post(f"/api/v1/conversations/{group}/members", json={"user_ids": [outsider.id]}, headers=owner.headers)
    assert r.status_code == 400
    r = await client.post(f"/api/v1/conversations/{group}/expenses", headers=member.headers,
                          json={"description": "x", "currency": "EUR", "amount": "5", "split_mode": "equal"})
    assert r.status_code == 400
    assert (await _delete(client, owner, group)).status_code == 400  # already deleted


async def test_deleting_with_unsettled_money_asks_first(client, make_user, make_group):
    owner, member = await make_user("alice"), await make_user("bob")
    group = await make_group(owner, [member])
    r = await client.post(f"/api/v1/conversations/{group}/expenses", headers=owner.headers,
                          json={"description": "Taxi", "currency": "EUR", "amount": "20", "split_mode": "equal",
                                "splits": [{"user_id": owner.id}, {"user_id": member.id}]})
    assert r.status_code == 200, r.text

    r = await _delete(client, owner, group)
    assert r.status_code == 409
    assert r.json()["code"] == "unsettled"
    assert f"{member.username} owes {owner.username}" in r.json()["message"]
    assert (await _details(client, owner, group)).json()["data"]["deleted_at"] is None

    assert (await _delete(client, owner, group, confirm_unsettled="true")).status_code == 200
    # Money can still be cleared after the group is gone
    r = await client.post(f"/api/v1/conversations/{group}/settlements", headers=member.headers,
                          json={"from_user": member.id, "to_user": owner.id, "currency": "EUR", "amount": "10"})
    assert r.status_code == 200, r.text


async def test_admin_restores_a_deleted_group(client, make_user, make_group):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    await _delete(client, owner, group)
    assert (await client.post(f"/api/v1/conversations/{group}/restore", headers=member.headers)).status_code == 403
    assert (await client.post(f"/api/v1/conversations/{group}/restore", headers=owner.headers)).status_code == 200
    assert (await _details(client, member, group)).json()["data"]["deleted_at"] is None
    assert any("restored this group" in t for t in await _system_messages(client, member, group))
    r = await client.patch(f"/api/v1/conversations/{group}", json={"title": "Back"}, headers=owner.headers)
    assert r.status_code == 200


async def test_restore_window_runs_out(client, db, make_user, make_group):
    import uuid
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import update
    from app.api.v1.groups import RESTORE_GROUP_DAYS
    from app.models.conversation import Conversation

    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    await _delete(client, owner, group)
    await db.execute(update(Conversation).where(Conversation.id == uuid.UUID(group)).values(
        deleted_at=datetime.now(timezone.utc) - timedelta(days=RESTORE_GROUP_DAYS + 1)))
    await db.commit()
    assert (await client.post(f"/api/v1/conversations/{group}/restore", headers=owner.headers)).status_code == 400


async def test_removing_a_deleted_group_from_your_list_is_quiet(client, make_user, make_group, events):
    owner, member = await make_user(), await make_user()
    group = await make_group(owner, [member])
    await _delete(client, owner, group)
    before = await _system_messages(client, owner, group)
    events.clear()
    assert (await client.delete(f"/api/v1/conversations/{group}/members/{owner.id}", headers=owner.headers)).status_code == 200
    assert await _system_messages(client, member, group) == before  # no "left" message
    members = (await _details(client, member, group)).json()["data"]["members"]
    assert [(m["id"], m["role"]) for m in members] == [(member.id, "member")]  # nobody promoted
    assert (await client.delete(f"/api/v1/conversations/{group}/members/{member.id}", headers=member.headers)).status_code == 200
    assert (await _details(client, member, group)).status_code == 404
