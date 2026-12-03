# backend/app/services/balances.py

"""
Who owes whom, per currency, from expenses (payers and shares) and settlements.
Balances are always calculated, never stored, so they can't drift out of sync.
"""

from collections import defaultdict
from dataclasses import dataclass

from app.services.money import allocate


@dataclass
class Debt:
    currency: str
    from_user: str
    to_user: str
    amount: int


def net_balances(expenses: list, settlements: list) -> dict[str, dict[str, int]]:
    """
    currency -> user -> net (positive = is owed money, negative = owes money).
    expenses: objects with .currency, .payers [(user_id, amount)], .shares [(user_id, amount)]
    settlements: objects with .currency, .from_user, .to_user, .amount
    """
    nets: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for expense in expenses:
        for user_id, amount in expense.payers:
            nets[expense.currency][user_id] += amount
        for user_id, amount in expense.shares:
            nets[expense.currency][user_id] -= amount
    for s in settlements:
        nets[s.currency][s.from_user] += s.amount
        nets[s.currency][s.to_user] -= s.amount
    return {cur: {u: v for u, v in users.items() if v != 0} for cur, users in nets.items()}


# Up to this many people with a balance (per currency), simplify finds the true fewest payments;
# above it (rare: the search doubles with each person) it uses the quick matching alone
EXACT_UP_TO = 12


def simplify(nets: dict[str, dict[str, int]]) -> list[Debt]:
    """
    Fewest payments that settle everything (A→B→C becomes A→C).

    n people with a balance never need more than n - 1 payments, and every group of them whose
    balances add up to zero saves one more. So: split people into as many zero-sum groups as
    possible, then settle each group by matching the person who owes most with the person owed
    most. (That matching alone, without the split, sometimes needed an extra payment.)
    """
    debts: list[Debt] = []
    for currency, users in sorted(nets.items()):
        people = sorted((u, v) for u, v in users.items() if v)
        for group in _zero_sum_groups(people):
            debts.extend(_settle(currency, group))
    return debts


def _settle(currency: str, people: list[tuple[str, int]]) -> list[Debt]:
    """Settle one zero-sum group: biggest debtor pays biggest creditor, repeatedly."""
    debtors = sorted(([-v, u] for u, v in people if v < 0), key=lambda x: (-x[0], x[1]))
    creditors = sorted(([v, u] for u, v in people if v > 0), key=lambda x: (-x[0], x[1]))
    debts: list[Debt] = []
    i = j = 0
    while i < len(debtors) and j < len(creditors):
        pay = min(debtors[i][0], creditors[j][0])
        debts.append(Debt(currency, debtors[i][1], creditors[j][1], pay))
        debtors[i][0] -= pay
        creditors[j][0] -= pay
        if debtors[i][0] == 0:
            i += 1
        if creditors[j][0] == 0:
            j += 1
    return debts


def _zero_sum_groups(people: list[tuple[str, int]]) -> list[list[tuple[str, int]]]:
    """
    Split people (whose balances add up to zero) into as many zero-sum groups as possible.
    best[m] = most groups that fit in the set m: add people one at a time, and every time the
    people added so far add up to zero, a group closes.
    """
    n = len(people)
    if n > EXACT_UP_TO:
        return [people] if people else []
    full = (1 << n) - 1
    total = [0] * (1 << n)
    for m in range(1, 1 << n):
        low = (m & -m).bit_length() - 1
        total[m] = total[m ^ (1 << low)] + people[low][1]
    best = [0] * (1 << n)
    last = [0] * (1 << n)  # the person added last on the best way to m
    for m in range(1, 1 << n):
        top, pick = -1, 0
        for i in range(n):
            if m >> i & 1 and best[m ^ (1 << i)] > top:
                top, pick = best[m ^ (1 << i)], i
        best[m] = top + (total[m] == 0)
        last[m] = pick
    # Walk back from everyone: the order people were added, cut where the sum returns to zero
    order, m = [], full
    while m:
        order.append(last[m])
        m ^= 1 << last[m]
    order.reverse()
    groups, current, running = [], [], 0
    for i in order:
        current.append(people[i])
        running += people[i][1]
        if running == 0:
            groups.append(current)
            current = []
    if current:  # only if the balances didn't add up to zero
        groups.append(current)
    return groups


def _split_shares(shares: list, payers: list) -> list[list[int]]:
    """
    How much of each share goes to each payer, proportional to what they paid, in whole units.
    Every share is split in full, and every payer gets back exactly what they paid. Rounding
    each share on its own missed the second rule by a cent here and there once two people paid,
    so the pairwise debts didn't add up to the balances.
    """
    paid = [a for _, a in payers]
    rows = [allocate(share, paid) for _, share in shares]
    if sum(paid) != sum(share for _, share in shares):
        return rows  # can't add up both ways (saved expenses always balance)
    off = [sum(row[p] for row in rows) - paid[p] for p in range(len(paid))]  # + got too much
    # Move single units within a share from a payer who got too much to one who got too little
    while any(off):
        over = next(p for p, e in enumerate(off) if e > 0)
        under = next(p for p, e in enumerate(off) if e < 0)
        row = next(r for r in rows if r[over] > 0)
        row[over] -= 1
        row[under] += 1
        off[over] -= 1
        off[under] += 1
    return rows


def pairwise(expenses: list, settlements: list) -> list[Debt]:
    """
    Without simplification: each person owes the people who actually paid for their
    share (split by how much each payer paid), netted per pair.
    """
    owed: dict[tuple[str, str, str], int] = defaultdict(int)  # (currency, debtor, creditor) -> amount
    for expense in expenses:
        paid_total = sum(a for _, a in expense.payers)
        if paid_total <= 0:
            continue
        rows = _split_shares(expense.shares, expense.payers)
        for (debtor, _), parts in zip(expense.shares, rows):
            for (creditor, _), part in zip(expense.payers, parts):
                if creditor != debtor and part:
                    owed[(expense.currency, debtor, creditor)] += part
    for s in settlements:
        owed[(s.currency, s.from_user, s.to_user)] -= s.amount

    debts: list[Debt] = []
    seen: set[tuple[str, str, str]] = set()
    for (currency, a, b), amount in sorted(owed.items()):
        if (currency, a, b) in seen:
            continue
        seen.add((currency, a, b))
        seen.add((currency, b, a))
        net = amount - owed.get((currency, b, a), 0)
        if net > 0:
            debts.append(Debt(currency, a, b, net))
        elif net < 0:
            debts.append(Debt(currency, b, a, -net))
    return debts
