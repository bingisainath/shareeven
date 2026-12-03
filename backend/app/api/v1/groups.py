# backend/app/api/v1/groups.py

"""
Conversation details and group management: rename, photo, description,
add/remove members, roles, leaving, and deleting/restoring a group.

A deleted group works like WhatsApp/Signal: members keep its history, read-only, and can each
remove it from their list (by leaving). An admin can restore it within RESTORE_GROUP_DAYS.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.conversation import Conversation
from app.models.conversation_member import ConversationMember, MemberRole
from app.models.user import User
from app.services import expense_service, media_storage
from app.services.message_service import MessageService
from app.services.money import format_minor
from app.websocket.routes import publish_users
from app.services import safety
from app.schemas.groups import (
    UpdateGroupRequest, AddMembersRequest, UpdateMemberRequest, PinRequest, MuteRequest, ArchiveRequest,
)

router = APIRouter(prefix="/conversations", tags=["Groups"])


MUTE_FOR = {"8h": timedelta(hours=8), "1w": timedelta(weeks=1), "always": timedelta(days=365 * 100)}


def muted_until_view(me: ConversationMember) -> Optional[str]:
    """When the mute ends (None if not muted or it has run out)."""
    if me.muted_until is None or me.muted_until <= datetime.now(timezone.utc):
        return None
    return me.muted_until.isoformat()


MAX_PINNED_CONVERSATIONS = 3

# How long after deleting a group an admin can still bring it back
RESTORE_GROUP_DAYS = 30


def deleted_view(conversation: Conversation) -> Optional[str]:
    return conversation.deleted_at.isoformat() if conversation.deleted_at else None


def can_restore(conversation: Conversation, member: ConversationMember) -> bool:
    return (
        conversation.deleted_at is not None
        and member.role == MemberRole.ADMIN
        and datetime.now(timezone.utc) - conversation.deleted_at < timedelta(days=RESTORE_GROUP_DAYS)
    )


async def _load(db: AsyncSession, conversation_id: UUID, user: User) -> tuple[Conversation, ConversationMember]:
    conversation = await db.get(Conversation, conversation_id)
    member = (await db.execute(
        select(ConversationMember).where(
            ConversationMember.conversation_id == conversation_id,
            ConversationMember.user_id == user.id,
        )
    )).scalar_one_or_none()
    if conversation is None or member is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation, member


def _require_group_admin(conversation: Conversation, member: ConversationMember) -> None:
    if conversation.kind != "group":
        raise HTTPException(status_code=400, detail="Only groups can be changed")
    if member.role != MemberRole.ADMIN:
        raise HTTPException(status_code=403, detail="Only group admins can do this")
    if conversation.deleted_at is not None:
        raise HTTPException(status_code=400, detail=safety.GROUP_DELETED)


async def _notify(db: AsyncSession, conversation_id: UUID, system_payloads: list[dict]) -> None:
    """Send system messages and a conversation_updated event to current members"""
    member_ids = await MessageService.member_ids(db, conversation_id)
    for payload in system_payloads:
        await publish_users(member_ids, payload)
    await publish_users(member_ids, {"type": "conversation_updated", "conversationId": str(conversation_id)})


def _names(users: list[User]) -> str:
    names = [u.username for u in users]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


@router.get("/{conversation_id}")
async def get_conversation(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Conversation details with its members (used by the group/contact info panel)"""
    conversation, me = await _load(db, conversation_id, current_user)

    rows = (await db.execute(
        select(ConversationMember, User)
        .join(User, User.id == ConversationMember.user_id)
        .where(ConversationMember.conversation_id == conversation_id)
        .order_by(ConversationMember.joined_at)
    )).all()

    role_order = {MemberRole.ADMIN: 0, MemberRole.MODERATOR: 1, MemberRole.MEMBER: 2, MemberRole.VIEWER: 3}
    members = sorted(
        (
            {
                "id": str(user.id),
                "username": user.username,
                "name": user.name,
                "avatar": media_storage.sign_url(user.avatar),
                "bio": user.bio,
                "role": member.role.value,
                "joined_at": member.joined_at.isoformat() if member.joined_at else None,
                "is_me": user.id == current_user.id,
            }
            for member, user in rows
        ),
        key=lambda m: (not m["is_me"], role_order.get(MemberRole(m["role"]), 9), m["username"].lower()),
    )

    return {
        "success": True,
        "message": "Conversation fetched successfully",
        "data": {
            "id": str(conversation.id),
            "kind": conversation.kind,
            "title": conversation.title,
            "description": conversation.description,
            "avatar_url": media_storage.sign_url(conversation.avatar_url) or None,
            "created_by": str(conversation.created_by) if conversation.created_by else None,
            "created_at": conversation.created_at.isoformat(),
            "my_role": me.role.value,
            "members": members,
            "deleted_at": deleted_view(conversation),
            "deleted_by_name": (await db.get(User, conversation.deleted_by)).username
            if conversation.deleted_by else None,
            "can_restore": can_restore(conversation, me),
        },
    }


@router.put("/{conversation_id}/pin")
async def pin_conversation(
    conversation_id: UUID,
    payload: PinRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Pin a conversation to the top of your own chat list (or unpin it). Max 3 pinned."""
    _conversation, me = await _load(db, conversation_id, current_user)

    if payload.pinned and me.pinned_at is None:
        pinned_count = (await db.execute(
            select(func.count(ConversationMember.id)).where(
                ConversationMember.user_id == current_user.id,
                ConversationMember.pinned_at.is_not(None),
            )
        )).scalar_one()
        if pinned_count >= MAX_PINNED_CONVERSATIONS:
            raise HTTPException(
                status_code=400,
                detail=f"You can pin up to {MAX_PINNED_CONVERSATIONS} chats. Unpin one first.",
            )
        me.pinned_at = datetime.now(timezone.utc)
    elif not payload.pinned:
        me.pinned_at = None
    await db.commit()

    event = {
        "type": "conversation_pinned",
        "conversationId": str(conversation_id),
        "pinned": me.pinned_at is not None,
        "pinnedAt": me.pinned_at.isoformat() if me.pinned_at else None,
    }
    # Only this user's devices: pins are personal
    await publish_users([str(current_user.id)], event)
    return {"success": True, "message": "Pinned" if event["pinned"] else "Unpinned", "data": event}


@router.put("/{conversation_id}/mute")
async def mute_conversation(
    conversation_id: UUID,
    payload: MuteRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Mute a chat for yourself (no notifications) for 8 hours, a week or always; null unmutes."""
    _conversation, me = await _load(db, conversation_id, current_user)
    me.muted_until = datetime.now(timezone.utc) + MUTE_FOR[payload.duration] if payload.duration else None
    me.muted = me.muted_until is not None
    await db.commit()
    event = {"type": "conversation_prefs", "conversationId": str(conversation_id), "mutedUntil": muted_until_view(me)}
    await publish_users([str(current_user.id)], event)  # your other devices
    return {"success": True, "message": "Muted" if me.muted_until else "Unmuted", "data": event}


@router.put("/{conversation_id}/archive")
async def archive_conversation(
    conversation_id: UUID,
    payload: ArchiveRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Archive a chat for yourself (it leaves your main list), or bring it back."""
    _conversation, me = await _load(db, conversation_id, current_user)
    me.archived_at = datetime.now(timezone.utc) if payload.archived else None
    if payload.archived:
        me.pinned_at = None  # an archived chat can't stay pinned (like WhatsApp)
    await db.commit()
    event = {"type": "conversation_prefs", "conversationId": str(conversation_id), "isArchived": payload.archived,
             **({"isPinned": False} if payload.archived else {})}
    await publish_users([str(current_user.id)], event)
    return {"success": True, "message": "Archived" if payload.archived else "Unarchived", "data": event}


@router.patch("/{conversation_id}")
async def update_group(
    conversation_id: UUID,
    payload: UpdateGroupRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Rename the group, change its photo or description (admins only)"""
    conversation, me = await _load(db, conversation_id, current_user)
    _require_group_admin(conversation, me)

    changes: list[str] = []
    if payload.title is not None:
        title = payload.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="Group name can't be empty")
        if title != conversation.title:
            conversation.title = title
            changes.append(f'{current_user.username} renamed the group to "{title}"')

    if payload.description is not None:
        description = payload.description.strip() or None
        if description != conversation.description:
            conversation.description = description
            changes.append(f"{current_user.username} changed the group description")

    if payload.avatar_url is not None:
        if payload.avatar_url and not media_storage.is_stored_image_url(payload.avatar_url):
            raise HTTPException(status_code=400, detail="Group photo must be an uploaded image")
        new_avatar = media_storage.unsigned(payload.avatar_url) or ""
        if new_avatar != (conversation.avatar_url or ""):
            conversation.avatar_url = new_avatar
            changes.append(
                f"{current_user.username} changed the group photo" if payload.avatar_url
                else f"{current_user.username} removed the group photo"
            )

    await db.commit()

    system_payloads = [
        await MessageService.post_system_message(db, conversation_id, current_user, text) for text in changes
    ]
    await _notify(db, conversation_id, system_payloads)
    return {"success": True, "message": "Group updated", "data": {"changes": len(changes)}}


@router.post("/{conversation_id}/members")
async def add_members(
    conversation_id: UUID,
    payload: AddMembersRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Add people to the group (admins only)"""
    conversation, me = await _load(db, conversation_id, current_user)
    _require_group_admin(conversation, me)

    existing = set((await db.execute(
        select(ConversationMember.user_id).where(ConversationMember.conversation_id == conversation_id)
    )).scalars().all())
    new_ids = [uid for uid in dict.fromkeys(payload.user_ids) if uid not in existing]
    users = list((await db.execute(select(User).where(User.id.in_(new_ids)))).scalars().all()) if new_ids else []
    if not users:
        raise HTTPException(status_code=400, detail="Those users are already in the group")
    if await safety.who_blocked(db, current_user.id, [u.id for u in users]):
        raise HTTPException(status_code=403, detail="Some of these people can't be added to a group by you")

    for user in users:
        db.add(ConversationMember(conversation_id=conversation_id, user_id=user.id, role=MemberRole.MEMBER))
    await db.commit()

    # New members see the group appear (with an "added you" toast)
    await publish_users([str(u.id) for u in users], {
        "type": "conversation_created",
        "conversationId": str(conversation_id),
        "kind": "group",
        "title": conversation.title,
        "createdBy": str(current_user.id),
        "createdByName": current_user.username,
    })
    system = await MessageService.post_system_message(
        db, conversation_id, current_user, f"{current_user.username} added {_names(users)}"
    )
    await _notify(db, conversation_id, [system])
    return {"success": True, "message": "Members added", "data": {"added": [str(u.id) for u in users]}}


@router.patch("/{conversation_id}/members/{user_id}")
async def update_member(
    conversation_id: UUID,
    user_id: UUID,
    payload: UpdateMemberRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Make a member an admin, or dismiss an admin (admins only)"""
    conversation, me = await _load(db, conversation_id, current_user)
    _require_group_admin(conversation, me)
    if payload.role not in (MemberRole.ADMIN, MemberRole.MEMBER):
        raise HTTPException(status_code=400, detail="Role must be admin or member")

    target = (await db.execute(
        select(ConversationMember).where(
            ConversationMember.conversation_id == conversation_id,
            ConversationMember.user_id == user_id,
        )
    )).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Member not found")
    if target.role == payload.role:
        return {"success": True, "message": "No change", "data": None}

    if payload.role == MemberRole.MEMBER:
        admins = (await db.execute(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.role == MemberRole.ADMIN,
            )
        )).scalars().all()
        if len(admins) <= 1:
            raise HTTPException(status_code=400, detail="A group needs at least one admin")

    target.role = payload.role
    await db.commit()

    target_user = await db.get(User, user_id)
    text = (
        f"{current_user.username} made {target_user.username} an admin" if payload.role == MemberRole.ADMIN
        else f"{current_user.username} dismissed {target_user.username} as admin"
    )
    system = await MessageService.post_system_message(db, conversation_id, current_user, text)
    await _notify(db, conversation_id, [system])
    return {"success": True, "message": "Member updated", "data": None}


@router.delete("/{conversation_id}/members/{user_id}")
async def remove_member(
    conversation_id: UUID,
    user_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remove someone from the group (admins), or leave it yourself (anyone)"""
    conversation, me = await _load(db, conversation_id, current_user)
    leaving = user_id == current_user.id
    if conversation.kind != "group":
        raise HTTPException(status_code=400, detail="You can't leave a direct chat")
    if not leaving:
        _require_group_admin(conversation, me)

    target = (await db.execute(
        select(ConversationMember).where(
            ConversationMember.conversation_id == conversation_id,
            ConversationMember.user_id == user_id,
        )
    )).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Member not found")
    target_user = await db.get(User, user_id)

    await db.delete(target)
    await db.flush()

    remaining = list((await db.execute(
        select(ConversationMember)
        .where(ConversationMember.conversation_id == conversation_id)
        .order_by(ConversationMember.joined_at)
    )).scalars().all())

    if not remaining:
        # Last person left: nothing left to keep
        await db.delete(conversation)
        await db.commit()
    elif conversation.deleted_at is not None:
        # Removing a deleted group from your list: nobody else is told
        await db.commit()
    else:
        # Never leave a group without an admin
        if not any(m.role == MemberRole.ADMIN for m in remaining):
            remaining[0].role = MemberRole.ADMIN
        await db.commit()

    await publish_users([str(user_id)], {
        "type": "conversation_removed",
        "conversationId": str(conversation_id),
        "title": conversation.title,
        "removedBy": str(current_user.id),
        "removedByName": current_user.username,
        "left": leaving,
    })

    if remaining and conversation.deleted_at is None:
        text = (
            f"{target_user.username} left" if leaving
            else f"{current_user.username} removed {target_user.username}"
        )
        system = await MessageService.post_system_message(db, conversation_id, current_user, text)
        await _notify(db, conversation_id, [system])

    return {"success": True, "message": "Left the group" if leaving else "Member removed", "data": None}


@router.delete("/{conversation_id}")
async def delete_group(
    conversation_id: UUID,
    confirm_unsettled: bool = False,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Delete the group for everyone (admins only). Members keep the history, read-only.
    With money still owed it answers 409 and the reason, unless confirm_unsettled=true.
    """
    conversation, me = await _load(db, conversation_id, current_user)
    _require_group_admin(conversation, me)

    if not confirm_unsettled:
        _, _, debts = await expense_service.debts(db, conversation_id)
        if debts:
            names = {
                str(u.id): u.username for u in (await db.execute(
                    select(User).where(User.id.in_({UUID(d.from_user) for d in debts} | {UUID(d.to_user) for d in debts}))
                )).scalars().all()
            }
            owed = "; ".join(
                f"{names.get(d.from_user, 'Someone')} owes {names.get(d.to_user, 'someone')} {format_minor(d.amount, d.currency)}"
                for d in debts[:5]
            ) + (f" and {len(debts) - 5} more" if len(debts) > 5 else "")
            raise HTTPException(status_code=409, detail={
                "message": f"Money in this group isn't settled yet: {owed}.", "code": "unsettled",
            })

    conversation.deleted_at = datetime.now(timezone.utc)
    conversation.deleted_by = current_user.id
    await db.commit()

    system = await MessageService.post_system_message(
        db, conversation_id, current_user, f"{current_user.username} deleted this group"
    )
    await _notify(db, conversation_id, [system])
    return {"success": True, "message": "Group deleted", "data": {"deleted_at": deleted_view(conversation)}}


@router.post("/{conversation_id}/restore")
async def restore_group(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Bring back a deleted group (admins, within RESTORE_GROUP_DAYS of deleting it)"""
    conversation, me = await _load(db, conversation_id, current_user)
    if conversation.deleted_at is None:
        raise HTTPException(status_code=400, detail="This group isn't deleted")
    if me.role != MemberRole.ADMIN:
        raise HTTPException(status_code=403, detail="Only group admins can do this")
    if not can_restore(conversation, me):
        raise HTTPException(status_code=400, detail=f"Groups can only be restored within {RESTORE_GROUP_DAYS} days")

    conversation.deleted_at = None
    conversation.deleted_by = None
    await db.commit()

    system = await MessageService.post_system_message(
        db, conversation_id, current_user, f"{current_user.username} restored this group"
    )
    await _notify(db, conversation_id, [system])
    return {"success": True, "message": "Group restored", "data": None}
