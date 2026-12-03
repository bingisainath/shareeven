# backend/app/api/v1/expenses.py

"""
Expenses in a chat: add, edit, delete/restore, lock, history, settle up and balances.
Amounts come in as decimal strings in major units ("12.30") and are stored as integers.
"""

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_user
from app.db.session import get_db
from app.models.expense import Expense, ExpenseEvent, Settlement
from app.models.receipt import Receipt
from app.models.user import User
from app.services import expense_export
from app.services import expense_service as svc
from app.services import media_storage
from app.services.message_service import MessageService
from app.services.money import CURRENCIES, MoneyError, format_minor, is_supported, to_minor
from app.services.split_engine import split_manual, validate_payers
from app.websocket.routes import publish_users
from app.schemas.expenses import (
    ExpenseRequest, LockRequest, SettlementRequest, SettlementUpdate, SettingsRequest, RemindRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Expenses"])


def _ok(data, message: str = "OK") -> dict:
    return {"success": True, "message": message, "data": data}


def _money(value: str, currency: str, what: str = "Amount") -> int:
    try:
        return to_minor(value, currency)
    except MoneyError:
        raise HTTPException(status_code=400, detail=f"{what} isn't a valid number")


def _currency(code: str) -> str:
    code = code.upper()
    if not is_supported(code):
        raise HTTPException(status_code=400, detail=f"Unsupported currency: {code}")
    return code


def _payers(body: ExpenseRequest, total: int, currency: str, me: User, members: dict) -> dict[str, int]:
    if body.payers is None:
        return {str(me.id): total}
    payers: dict[str, int] = {}
    for p in body.payers:
        payers[str(p.user_id)] = payers.get(str(p.user_id), 0) + _money(p.amount, currency, "Paid amount")
    svc.require_members(payers, members, "Everyone who paid")
    try:
        validate_payers(total, payers)
    except MoneyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return payers


def _shares(body: ExpenseRequest, total: int, currency: str, members: dict) -> tuple[dict[str, int], dict[str, str]]:
    svc.require_members([s.user_id for s in body.splits], members, "Everyone in the split")
    entries = []
    for s in body.splits:
        value = s.value
        if body.split_mode == "exact":
            value = str(_money(s.value or "0", currency, "Split amount"))
        entries.append((str(s.user_id), value))
    try:
        shares = split_manual(total, body.split_mode, entries)
    except MoneyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    values = {str(s.user_id): s.value for s in body.splits if s.value is not None and body.split_mode != "equal"}
    return shares, values


async def _publish(db: AsyncSession, expense: Expense, action: str, card: tuple[list[str], dict] | None = None):
    if card:
        member_ids, payload = card
        await publish_users(member_ids, payload)
    else:
        member_ids = await MessageService.member_ids(db, expense.conversation_id)
    await publish_users(member_ids, svc.changed_event(expense, action))


async def _receipt_for(db: AsyncSession, expense: Expense) -> Receipt | None:
    return await db.get(Receipt, expense.receipt_id) if expense.receipt_id else None


@router.get("/currencies")
async def list_currencies():
    return _ok([{"code": c, "symbol": s, "name": n, "decimals": d} for c, (d, s, n) in CURRENCIES.items()])


@router.get("/exchange-rates")
async def exchange_rates(base: str = Query(..., min_length=3, max_length=3), current_user: User = Depends(get_current_user)):
    """How many of each currency one `base` buys (for showing totals in someone's chosen currency)."""
    from app.services import fx_rates
    base = _currency(base)
    try:
        rates, updated = await fx_rates.rates_for(base)
    except fx_rates.RatesUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error))
    return _ok({"base": base, "rates": rates, "updated": updated, "source": "ExchangeRate-API (open.er-api.com)"})


@router.get("/expenses/conversations")
async def conversations_with_expenses(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Ids of your chats that have expenses (the Expenses tab shows these plus groups)."""
    from app.models.conversation_member import ConversationMember
    ids = (await db.execute(
        select(Expense.conversation_id).distinct()
        .join(ConversationMember, ConversationMember.conversation_id == Expense.conversation_id)
        .where(ConversationMember.user_id == current_user.id, Expense.deleted_at.is_(None))
    )).scalars().all()
    return _ok([str(i) for i in ids])


@router.get("/expenses/activity")
async def recent_activity(
    limit: int = Query(30, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Newest expenses and payments across every chat you're in (Expenses home), with the chat's name."""
    from app.models.conversation import Conversation
    from app.models.conversation_member import ConversationMember
    chat_ids = (await db.execute(
        select(ConversationMember.conversation_id).where(ConversationMember.user_id == current_user.id)
    )).scalars().all()
    if not chat_ids:
        return _ok({"items": [], "users": {}, "chats": {}})
    items: list[dict] = []
    for e in (await db.execute(
        select(Expense).where(Expense.conversation_id.in_(chat_ids), Expense.deleted_at.is_(None))
        .order_by(Expense.spent_at.desc()).limit(limit)
    )).scalars().all():
        items.append({"kind": "expense", "at": e.spent_at.isoformat(), **svc.serialize(e),
                      "can_edit": not e.locked and e.deleted_at is None})
    for st in (await db.execute(
        select(Settlement).where(Settlement.conversation_id.in_(chat_ids), Settlement.deleted_at.is_(None))
        .order_by(Settlement.created_at.desc()).limit(limit)
    )).scalars().all():
        items.append({"kind": "settlement", "at": st.created_at.isoformat(), **_serialize_settlement(st)})
    items.sort(key=lambda i: i["at"], reverse=True)
    items = items[:limit]

    # Names for the people and chats in these items (a direct chat is named after the other person)
    used = {uuid.UUID(i["conversation_id"]) for i in items}
    user_ids = {current_user.id}
    for i in items:
        if i["kind"] == "settlement":
            user_ids |= {uuid.UUID(i["from_user"]), uuid.UUID(i["to_user"])}
        else:
            user_ids |= {uuid.UUID(p["user_id"]) for p in i["payers"]} | {uuid.UUID(x["user_id"]) for x in i["shares"]}
    chats: dict[str, dict] = {}
    if used:
        convs = (await db.execute(select(Conversation).where(Conversation.id.in_(used)))).scalars().all()
        dm_members = (await db.execute(
            select(ConversationMember.conversation_id, ConversationMember.user_id)
            .where(ConversationMember.conversation_id.in_([c.id for c in convs if c.kind != "group"]),
                   ConversationMember.user_id != current_user.id)
        )).all()
        partner = {cid: uid for cid, uid in dm_members}
        user_ids |= set(partner.values())
        rows = (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()
        users = {str(u.id): _user_view(u) for u in rows}
        for c in convs:
            if c.kind == "group":
                chats[str(c.id)] = {"name": c.title or "Group", "is_group": True}
            else:
                other = users.get(str(partner.get(c.id)), {})
                chats[str(c.id)] = {"name": other.get("name") or other.get("username") or "Direct chat", "is_group": False}
    else:
        users = {}
    return _ok({"items": items, "users": users, "chats": chats})


@router.get("/expenses/overview")
async def expenses_overview(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Your money across every chat (Expenses home): per currency, how much you're owed and owe in all;
    and per person, the total between you and the chats it comes from (as each chat shows it).
    """
    from app.models.conversation import Conversation
    from app.models.conversation_member import ConversationMember
    me = str(current_user.id)
    chat_ids = (await db.execute(
        select(Expense.conversation_id).distinct()
        .join(ConversationMember, ConversationMember.conversation_id == Expense.conversation_id)
        .where(ConversationMember.user_id == current_user.id, Expense.deleted_at.is_(None))
    )).scalars().all()
    totals: dict[str, dict] = {}
    people: dict[tuple[str, str], dict] = {}
    for chat_id in chat_ids:
        _, _, debts = await svc.debts(db, chat_id)
        mine = [d for d in debts if me in (d.from_user, d.to_user)]
        if not mine:
            continue
        chat = await db.get(Conversation, chat_id)
        for d in mine:
            other = d.to_user if d.from_user == me else d.from_user
            signed = d.amount if d.to_user == me else -d.amount  # + they owe you, - you owe them
            t = totals.setdefault(d.currency, {"currency": d.currency, "owed_minor": 0, "owe_minor": 0})
            t["owed_minor" if signed > 0 else "owe_minor"] += abs(signed)
            p = people.setdefault((other, d.currency), {"user_id": other, "currency": d.currency, "net_minor": 0, "chats": []})
            p["net_minor"] += signed
            p["chats"].append({"conversation_id": str(chat_id), "title": chat.title if chat and chat.kind == "group" else None,
                               "is_group": bool(chat and chat.kind == "group"), "amount_minor": signed})
    users = {}
    if people:
        rows = (await db.execute(select(User).where(User.id.in_([uuid.UUID(u) for u, _ in people])))).scalars().all()
        users = {str(u.id): _user_view(u) for u in rows}
    await db.commit()  # settings rows may have just been created
    return _ok({
        "currencies": [{**t, "net_minor": t["owed_minor"] - t["owe_minor"]} for t in sorted(totals.values(), key=lambda t: t["currency"])],
        "people": sorted((p for p in people.values() if p["net_minor"]), key=lambda p: -abs(p["net_minor"])),
        "users": users,
    })


@router.get("/conversations/{conversation_id}/expenses")
async def list_expenses(
    conversation_id: uuid.UUID,
    include_deleted: bool = False,
    limit: int = Query(50, ge=1, le=200),
    before: Optional[datetime] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.load_access(db, conversation_id, current_user)
    stmt = select(Expense).where(Expense.conversation_id == conversation_id)
    if not include_deleted:
        stmt = stmt.where(Expense.deleted_at.is_(None))
    if before:
        stmt = stmt.where(Expense.spent_at < before)
    expenses = (await db.execute(stmt.order_by(Expense.spent_at.desc(), Expense.created_at.desc()).limit(limit + 1))).scalars().all()
    return {**_ok([svc.serialize(e) for e in expenses[:limit]]), "has_more": len(expenses) > limit}


@router.post("/conversations/{conversation_id}/expenses")
async def create_expense(
    conversation_id: uuid.UUID,
    body: ExpenseRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.load_access(db, conversation_id, current_user, writing=True)
    if body.split_mode == "itemized":
        raise HTTPException(status_code=400, detail="Itemized expenses come from a scanned receipt")
    currency = _currency(body.currency)
    total = _money(body.amount, currency)
    if total <= 0:
        raise HTTPException(status_code=400, detail="Amount must be more than zero")
    members = await svc.member_users(db, conversation_id)
    payers = _payers(body, total, currency, current_user, members)
    shares, values = _shares(body, total, currency, members)

    now = datetime.now(timezone.utc)
    expense = Expense(
        id=uuid.uuid4(), conversation_id=conversation_id, description=body.description.strip(),
        category=body.category if body.category in svc.CATEGORIES else "other",
        currency=currency, total_minor=total, source="manual", split_mode=body.split_mode,
        created_by=current_user.id, spent_at=body.spent_at or now, version=1, created_at=now, updated_at=now,
    )
    svc.set_parties(expense, payers, shares, values)
    db.add(expense)
    await db.flush()
    svc.record(db, expense, current_user, "created",
               f"added '{expense.description}' ({format_minor(total, currency)})", after=svc.snapshot(expense))
    card = await svc.post_card(db, expense, current_user,
                               f"{current_user.username} added '{expense.description}' · {format_minor(total, currency)}")
    await _publish(db, expense, "created", card)
    return _ok(svc.serialize(expense), "Expense added")


@router.get("/expenses/{expense_id}")
async def get_expense(
    expense_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    expense, access = await svc.load_expense(db, expense_id, current_user)
    data = svc.serialize(expense, await _receipt_for(db, expense))
    data["can_edit"] = not expense.locked and expense.deleted_at is None
    data["can_delete"] = expense.deleted_at is None and (access.is_admin or expense.created_by == current_user.id)
    data["can_admin"] = access.is_admin
    return _ok(data)


@router.put("/expenses/{expense_id}")
async def update_expense(
    expense_id: uuid.UUID,
    body: ExpenseRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    expense, _ = await svc.load_expense(db, expense_id, current_user, writing=True)
    if expense.deleted_at is not None:
        raise HTTPException(status_code=400, detail="Restore this expense before editing it")
    if expense.locked:
        raise HTTPException(status_code=403, detail="This expense is locked. Ask an admin to unlock it")
    if body.version is None or body.version != expense.version:
        raise HTTPException(status_code=409, detail="Someone else changed this expense. Reload to see their changes")

    members = await svc.member_users(db, expense.conversation_id)
    before = svc.snapshot(expense)
    currency = _currency(body.currency)
    if body.split_mode == "itemized":
        # Item assignments live on the receipt; here only the details and payers can change
        if expense.split_mode != "itemized":
            raise HTTPException(status_code=400, detail="Itemized expenses come from a scanned receipt")
        if currency != expense.currency:
            raise HTTPException(status_code=400, detail="Change the currency on the receipt instead")
        total = expense.total_minor
        shares = {str(s.user_id): s.amount_minor for s in expense.shares}
        values = {}
    else:
        total = _money(body.amount, currency)
        if total <= 0:
            raise HTTPException(status_code=400, detail="Amount must be more than zero")
        shares, values = _shares(body, total, currency, members)
    payers = _payers(body, total, currency, current_user, members) if body.payers is not None else None
    if payers is None:
        payers = {str(p.user_id): p.amount_minor for p in expense.payers}
        try:
            validate_payers(total, payers)
        except MoneyError:
            raise HTTPException(status_code=400, detail="The amount changed: say who paid")

    expense.description = body.description.strip()
    expense.category = body.category if body.category in svc.CATEGORIES else "other"
    expense.currency = currency
    expense.total_minor = total
    expense.split_mode = body.split_mode
    if body.spent_at:
        expense.spent_at = body.spent_at
    svc.set_parties(expense, payers, shares, values)
    expense.version += 1
    expense.updated_at = datetime.now(timezone.utc)
    await db.flush()

    after = svc.snapshot(expense)
    summary = svc.describe_changes(before, after, members)
    svc.record(db, expense, current_user, "updated", summary, before, after)
    card = await svc.post_card(db, expense, current_user, f"{current_user.username} edited '{expense.description}': {summary}")
    await _publish(db, expense, "updated", card)
    return _ok(svc.serialize(expense), "Expense updated")


@router.delete("/expenses/{expense_id}")
async def delete_expense(
    expense_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    expense, access = await svc.load_expense(db, expense_id, current_user, writing=True)
    if expense.deleted_at is not None:
        return _ok(svc.serialize(expense), "Already deleted")
    if not (access.is_admin or expense.created_by == current_user.id):
        raise HTTPException(status_code=403, detail="Only the person who added it or an admin can delete it")
    if expense.locked:
        raise HTTPException(status_code=403, detail="Unlock this expense before deleting it")
    expense.deleted_at = datetime.now(timezone.utc)
    expense.updated_at = expense.deleted_at
    expense.version += 1
    svc.record(db, expense, current_user, "deleted", f"deleted '{expense.description}'", before=svc.snapshot(expense))
    card = await svc.post_card(db, expense, current_user,
                               f"{current_user.username} deleted '{expense.description}' · {format_minor(expense.total_minor, expense.currency)}")
    await _publish(db, expense, "deleted", card)
    return _ok(svc.serialize(expense), "Expense deleted")


@router.post("/expenses/{expense_id}/restore")
async def restore_expense(
    expense_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    expense, access = await svc.load_expense(db, expense_id, current_user, writing=True)
    if not (access.is_admin or expense.created_by == current_user.id):
        raise HTTPException(status_code=403, detail="Only the person who added it or an admin can restore it")
    if expense.deleted_at is None:
        return _ok(svc.serialize(expense), "Not deleted")
    expense.deleted_at = None
    expense.updated_at = datetime.now(timezone.utc)
    expense.version += 1
    svc.record(db, expense, current_user, "restored", f"restored '{expense.description}'", after=svc.snapshot(expense))
    card = await svc.post_card(db, expense, current_user, f"{current_user.username} restored '{expense.description}'")
    await _publish(db, expense, "restored", card)
    return _ok(svc.serialize(expense), "Expense restored")


@router.put("/expenses/{expense_id}/lock")
async def lock_expense(
    expense_id: uuid.UUID,
    body: LockRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    expense, access = await svc.load_expense(db, expense_id, current_user, writing=True)
    if not access.is_admin:
        raise HTTPException(status_code=403, detail="Only admins can lock expenses")
    if expense.locked != body.locked:
        expense.locked = body.locked
        expense.updated_at = datetime.now(timezone.utc)
        expense.version += 1
        action = "locked" if body.locked else "unlocked"
        svc.record(db, expense, current_user, action, f"{action} '{expense.description}'")
        await db.commit()
        await _publish(db, expense, action)
    return _ok(svc.serialize(expense))


@router.get("/expenses/{expense_id}/history")
async def expense_history(
    expense_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.load_expense(db, expense_id, current_user)
    rows = (await db.execute(
        select(ExpenseEvent, User)
        .outerjoin(User, User.id == ExpenseEvent.actor_id)
        .where(ExpenseEvent.expense_id == expense_id)
        .order_by(ExpenseEvent.created_at.desc(), ExpenseEvent.id.desc())
    )).all()
    return _ok([
        {
            "id": event.id,
            "action": event.action,
            "summary": event.summary,
            "actor": {"id": str(user.id), "username": user.username} if user else None,
            "before": event.before,
            "after": event.after,
            "created_at": event.created_at.isoformat(),
        }
        for event, user in rows
    ])


# ------------------------------------------------------------------ settlements

def _serialize_settlement(s: Settlement) -> dict:
    return {
        "id": str(s.id),
        "conversation_id": str(s.conversation_id),
        "from_user": str(s.from_user),
        "to_user": str(s.to_user),
        "currency": s.currency,
        "amount_minor": s.amount_minor,
        "amount_display": format_minor(s.amount_minor, s.currency),
        "note": s.note,
        "created_by": str(s.created_by) if s.created_by else None,
        "deleted": s.deleted_at is not None,
        "created_at": s.created_at.isoformat() if s.created_at else None,
    }


@router.get("/conversations/{conversation_id}/settlements")
async def list_settlements(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.load_access(db, conversation_id, current_user)
    rows = (await db.execute(
        select(Settlement).where(Settlement.conversation_id == conversation_id, Settlement.deleted_at.is_(None))
        .order_by(Settlement.created_at.desc())
    )).scalars().all()
    return _ok([_serialize_settlement(s) for s in rows])


@router.post("/conversations/{conversation_id}/settlements")
async def create_settlement(
    conversation_id: uuid.UUID,
    body: SettlementRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.load_access(db, conversation_id, current_user)
    currency = _currency(body.currency)
    amount = _money(body.amount, currency)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be more than zero")
    if body.from_user == body.to_user:
        raise HTTPException(status_code=400, detail="Choose two different people")
    members = await svc.member_users(db, conversation_id)
    svc.require_members([body.from_user, body.to_user], members, "Both people")

    settlement = Settlement(
        id=uuid.uuid4(), conversation_id=conversation_id, from_user=body.from_user, to_user=body.to_user,
        currency=currency, amount_minor=amount, note=(body.note or "").strip() or None,
        created_by=current_user.id, created_at=datetime.now(timezone.utc),
    )
    db.add(settlement)
    await db.flush()
    payer, payee = members[str(body.from_user)], members[str(body.to_user)]
    payload = await MessageService.post_system_message(
        db, conversation_id, current_user, f"{payer.username} paid {payee.username} {format_minor(amount, currency)}"
    )
    member_ids = list(members)
    await publish_users(member_ids, payload)
    await publish_users(member_ids, {"type": "expense_changed", "conversationId": str(conversation_id), "action": "settled"})
    return _ok(_serialize_settlement(settlement), "Payment recorded")


async def _editable_settlement(db: AsyncSession, settlement_id: uuid.UUID, user: User) -> Settlement:
    """A recorded payment that `user` may change: they recorded it, made it, got it, or run the chat."""
    settlement = await db.get(Settlement, settlement_id)
    if settlement is None or settlement.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Payment not found")
    access = await svc.load_access(db, settlement.conversation_id, user)
    if not (access.is_admin or user.id in (settlement.created_by, settlement.from_user, settlement.to_user)):
        raise HTTPException(status_code=403, detail="Only the two people in this payment, whoever recorded it, or an admin can change it")
    return settlement


async def _announce_settlement_change(db: AsyncSession, settlement: Settlement, actor: User, text: str, action: str) -> None:
    members = await svc.member_users(db, settlement.conversation_id)
    payload = await MessageService.post_system_message(db, settlement.conversation_id, actor, text)
    member_ids = list(members)
    await publish_users(member_ids, payload)
    await publish_users(member_ids, {"type": "expense_changed", "conversationId": str(settlement.conversation_id), "action": action})


def _payment_text(members: dict, settlement: Settlement) -> str:
    payer, payee = members.get(str(settlement.from_user)), members.get(str(settlement.to_user))
    return (f"{payer.username if payer else 'Someone'} paid {payee.username if payee else 'someone'} "
            f"{format_minor(settlement.amount_minor, settlement.currency)}")


@router.patch("/settlements/{settlement_id}")
async def update_settlement(
    settlement_id: uuid.UUID,
    body: SettlementUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Fix a recorded payment's amount or note (e.g. it was €20, not €25)."""
    settlement = await _editable_settlement(db, settlement_id, current_user)
    amount = _money(body.amount, settlement.currency)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be more than zero")
    before = format_minor(settlement.amount_minor, settlement.currency)
    settlement.amount_minor = amount
    settlement.note = (body.note or "").strip() or None
    await db.flush()
    members = await svc.member_users(db, settlement.conversation_id)
    text = f"{current_user.username} changed a payment: {_payment_text(members, settlement)}"
    if before != format_minor(amount, settlement.currency):
        text += f" (was {before})"
    await _announce_settlement_change(db, settlement, current_user, text, "settlement_changed")
    return _ok(_serialize_settlement(settlement), "Payment updated")


@router.delete("/settlements/{settlement_id}")
async def delete_settlement(
    settlement_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Undo a recorded payment: balances go back to how they were before it."""
    settlement = await _editable_settlement(db, settlement_id, current_user)
    settlement.deleted_at = datetime.now(timezone.utc)
    await db.flush()
    members = await svc.member_users(db, settlement.conversation_id)
    text = f"{current_user.username} undid a payment: {_payment_text(members, settlement)}"
    await _announce_settlement_change(db, settlement, current_user, text, "settlement_removed")
    return _ok(_serialize_settlement(settlement), "Payment removed")


# ------------------------------------------------------------------ balances & settings

def _user_view(u: User) -> dict:
    """A chat partner as the money screens show them; `pay` holds their payment app usernames."""
    return {"id": str(u.id), "username": u.username, "name": u.name, "avatar": media_storage.sign_url(u.avatar),
            "pay": u.payment_handles or {}}


@router.get("/conversations/{conversation_id}/balances")
async def get_balances(
    conversation_id: uuid.UUID,
    simplified: Optional[bool] = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.load_access(db, conversation_id, current_user)
    use_simplified, nets, debts = await svc.debts(db, conversation_id, simplified)
    settings = await svc.get_settings(db, conversation_id)

    me = str(current_user.id)
    currencies = sorted(set(nets) | {d.currency for d in debts})
    user_ids = {u for c in nets.values() for u in c} | {d.from_user for d in debts} | {d.to_user for d in debts}
    users = {}
    if user_ids:
        rows = (await db.execute(select(User).where(User.id.in_([uuid.UUID(u) for u in user_ids])))).scalars().all()
        users = {str(u.id): _user_view(u) for u in rows}
    await db.commit()  # settings row may have just been created

    return _ok({
        "simplified": use_simplified,
        "default_currency": settings.default_currency,
        "users": users,
        "currencies": [
            {
                "currency": cur,
                "my_net_minor": nets.get(cur, {}).get(me, 0),
                "my_net_display": format_minor(nets.get(cur, {}).get(me, 0), cur),
                "nets": [{"user_id": u, "amount_minor": v} for u, v in sorted(nets.get(cur, {}).items(), key=lambda x: x[1])],
                "debts": [
                    {"from_user": d.from_user, "to_user": d.to_user, "amount_minor": d.amount,
                     "amount_display": format_minor(d.amount, cur)}
                    for d in debts if d.currency == cur
                ],
            }
            for cur in currencies
        ],
    })


async def _settings_data(db: AsyncSession, conversation_id: uuid.UUID, access: svc.Access) -> dict:
    settings = await svc.get_settings(db, conversation_id)
    return {
        "default_currency": settings.default_currency,
        "simplify_debts": settings.simplify_debts,
        "can_edit": access.is_admin,
    }


@router.get("/conversations/{conversation_id}/expense-settings")
async def get_expense_settings(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    access = await svc.load_access(db, conversation_id, current_user)
    data = await _settings_data(db, conversation_id, access)
    await db.commit()
    return _ok(data)


@router.put("/conversations/{conversation_id}/expense-settings")
async def update_expense_settings(
    conversation_id: uuid.UUID,
    body: SettingsRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    access = await svc.load_access(db, conversation_id, current_user, writing=True)
    if not access.is_admin:
        raise HTTPException(status_code=403, detail="Only group admins can change expense settings")
    settings = await svc.get_settings(db, conversation_id)
    if body.default_currency is not None:
        settings.default_currency = _currency(body.default_currency)
    if body.simplify_debts is not None:
        settings.simplify_debts = body.simplify_debts
    data = await _settings_data(db, conversation_id, access)
    await db.commit()
    member_ids = await MessageService.member_ids(db, conversation_id)
    await publish_users(member_ids, {"type": "expense_changed", "conversationId": str(conversation_id), "action": "settings"})
    return _ok(data, "Settings saved")


@router.get("/conversations/{conversation_id}/expenses/export")
async def export_expenses(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The chat's expenses as an Excel file: summary, expenses and discounted products."""
    access = await svc.load_access(db, conversation_id, current_user)
    settings = await svc.get_settings(db, conversation_id)
    title = access.conversation.title
    if not title:
        others = [u.name or u.username for uid, u in (await svc.member_users(db, conversation_id)).items() if uid != str(current_user.id)]
        title = " & ".join(others) or "Chat"
    data = await expense_export.build_workbook(db, conversation_id, title, settings.simplify_debts)
    await db.commit()  # settings row may have just been created
    filename = re.sub(r"[^A-Za-z0-9 _-]+", "", title).strip().replace(" ", "-")[:40] or "chat"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}-expenses-{datetime.now(timezone.utc):%Y-%m-%d}.xlsx"'},
    )


# ------------------------------------------------------------------ summary & history (Expenses → a chat)

async def _member_view(db: AsyncSession, conversation_id: uuid.UUID) -> dict:
    members = await svc.member_users(db, conversation_id)
    return {uid: _user_view(u) for uid, u in members.items()}


@router.get("/conversations/{conversation_id}/expenses/summary")
async def expense_summary(
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    One chat's money at a glance, per currency: total spent; what each member paid, their share, the
    payments they made or got, and their balance; and spending by category and by month. `me` is the
    signed-in person's own part.
    """
    await svc.load_access(db, conversation_id, current_user)
    expenses = (await db.execute(
        select(Expense).where(Expense.conversation_id == conversation_id, Expense.deleted_at.is_(None))
    )).scalars().all()
    settlements = (await db.execute(
        select(Settlement).where(Settlement.conversation_id == conversation_id, Settlement.deleted_at.is_(None))
    )).scalars().all()
    me = str(current_user.id)
    out: dict[str, dict] = {}

    def bucket(currency: str) -> dict:
        return out.setdefault(currency, {"currency": currency, "total_minor": 0, "count": 0, "members": {}, "by_category": {}, "by_month": {}})

    def member(b: dict, uid: str) -> dict:
        return b["members"].setdefault(uid, {"user_id": uid, "paid_minor": 0, "share_minor": 0, "sent_minor": 0, "received_minor": 0})

    for e in expenses:
        b = bucket(e.currency)
        b["total_minor"] += e.total_minor
        b["count"] += 1
        cat = b["by_category"].setdefault(e.category or "other", {"category": e.category or "other", "total_minor": 0, "count": 0})
        cat["total_minor"] += e.total_minor
        cat["count"] += 1
        month = f"{e.spent_at:%Y-%m}"
        b["by_month"][month] = b["by_month"].get(month, 0) + e.total_minor
        for p in e.payers:
            member(b, str(p.user_id))["paid_minor"] += p.amount_minor
        for s in e.shares:
            member(b, str(s.user_id))["share_minor"] += s.amount_minor
    for s in settlements:
        b = bucket(s.currency)
        member(b, str(s.from_user))["sent_minor"] += s.amount_minor
        member(b, str(s.to_user))["received_minor"] += s.amount_minor

    users = await _member_view(db, conversation_id)
    currencies = []
    for currency in sorted(out):
        b = out[currency]
        for uid in users:  # everyone in the chat, even with nothing yet
            member(b, uid)
        members = []
        for m in b["members"].values():
            # Balance: positive = the group owes them, negative = they owe the group
            m["net_minor"] = m["paid_minor"] - m["share_minor"] + m["sent_minor"] - m["received_minor"]
            members.append(m)
        members.sort(key=lambda m: -m["net_minor"])
        mine = b["members"].get(me) or {"user_id": me, "paid_minor": 0, "share_minor": 0, "sent_minor": 0, "received_minor": 0, "net_minor": 0}
        currencies.append({
            "currency": currency,
            "total_minor": b["total_minor"],
            "total_display": format_minor(b["total_minor"], currency),
            "count": b["count"],
            "me": mine,
            "members": members,
            "by_category": sorted(b["by_category"].values(), key=lambda c: -c["total_minor"]),
            "by_month": [{"month": k, "total_minor": v} for k, v in sorted(b["by_month"].items(), reverse=True)],
        })
    await db.commit()
    return _ok({"currencies": currencies, "users": users})


@router.get("/conversations/{conversation_id}/history")
async def conversation_expense_history(
    conversation_id: uuid.UUID,
    category: Optional[str] = None,
    member: Optional[uuid.UUID] = Query(None, description="Only entries this person paid, shares or settled"),
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    kind: Optional[Literal["expense", "settlement"]] = None,
    include_deleted: bool = False,
    limit: int = Query(200, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Expenses and recorded payments in one timeline, newest first, with filters."""
    await svc.load_access(db, conversation_id, current_user)
    items: list[dict] = []
    if kind != "settlement":
        stmt = select(Expense).where(Expense.conversation_id == conversation_id)
        if not include_deleted:
            stmt = stmt.where(Expense.deleted_at.is_(None))
        if category:
            stmt = stmt.where(Expense.category == category)
        if date_from:
            stmt = stmt.where(Expense.spent_at >= date_from)
        if date_to:
            stmt = stmt.where(Expense.spent_at < date_to)
        for e in (await db.execute(stmt.order_by(Expense.spent_at.desc()).limit(limit))).scalars().all():
            if member and not any(p.user_id == member for p in e.payers) and not any(s.user_id == member and s.amount_minor for s in e.shares):
                continue
            items.append({"kind": "expense", "at": e.spent_at.isoformat(), **svc.serialize(e),
                          "can_edit": not e.locked and e.deleted_at is None})
    if kind != "expense" and not category:
        stmt = select(Settlement).where(Settlement.conversation_id == conversation_id, Settlement.deleted_at.is_(None))
        if member:
            stmt = stmt.where((Settlement.from_user == member) | (Settlement.to_user == member))
        if date_from:
            stmt = stmt.where(Settlement.created_at >= date_from)
        if date_to:
            stmt = stmt.where(Settlement.created_at < date_to)
        for s in (await db.execute(stmt.order_by(Settlement.created_at.desc()).limit(limit))).scalars().all():
            items.append({"kind": "settlement", "at": s.created_at.isoformat(), **_serialize_settlement(s)})
    items.sort(key=lambda i: i["at"], reverse=True)
    return _ok({"items": items[:limit], "users": await _member_view(db, conversation_id)})


# ------------------------------------------------------------------ reminders


REMIND_EVERY = 24 * 3600  # one reminder per person, chat and currency a day


@router.post("/conversations/{conversation_id}/remind")
async def remind(
    conversation_id: uuid.UUID,
    body: RemindRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Nudge someone who owes you in this chat: a notification on their phones (and in the app)."""
    from app.services import push
    from app.websocket.routes import pubsub
    access = await svc.load_access(db, conversation_id, current_user)
    currency = body.currency.upper()
    _, _, debts = await svc.debts(db, conversation_id)
    owed = next((d.amount for d in debts if d.currency == currency and d.from_user == str(body.user_id) and d.to_user == str(current_user.id)), 0)
    if owed <= 0:
        raise HTTPException(status_code=400, detail="They don't owe you anything here")
    key = f"papyris:remind:{conversation_id}:{current_user.id}:{body.user_id}:{currency}"
    if not await pubsub.redis.set(key, "1", nx=True, ex=REMIND_EVERY):
        raise HTTPException(status_code=429, detail="You've already reminded them today")
    await db.commit()  # settings row may have just been created
    who = current_user.name or current_user.username
    amount = format_minor(owed, currency)
    where = access.conversation.title if access.conversation.kind == "group" and access.conversation.title else None
    text = f"{who} reminded you: you owe them {amount}" + (f" in {where}" if where else "")
    if push.enabled():
        await push.send_to_users(db, [body.user_id], where or who, text, {"type": "expense_reminder", "conversationId": str(conversation_id)})
    await publish_users([str(body.user_id)], {
        "type": "expense_reminder", "conversationId": str(conversation_id), "fromUserId": str(current_user.id),
        "fromName": who, "currency": currency, "amountMinor": owed, "text": text,
    })
    return _ok({"reminded": True}, "Reminder sent")
