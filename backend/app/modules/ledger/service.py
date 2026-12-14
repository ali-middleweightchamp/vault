# Business logic for ledger
# This is the ONLY public interface for other modules
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.modules.ledger.models import LedgerAccount, LedgerEntry, LedgerTransaction


class LedgerError(Exception):
    """Общий предок всех отказов ledger."""


class TooFewEntries(LedgerError):
    """В транзакции меньше двух проводок."""


class UnbalancedTransaction(LedgerError):
    """Сумма проводок не равна нулю."""


class InsufficientFunds(LedgerError):
    """Счёт, которому нельзя в минус, ушёл бы в минус."""


class InvalidAmount(LedgerError):
    """Сумма равна нулю или имеет больше двух знаков после запятой."""


class UnknownAccount(LedgerError):
    """Такого счёта нет."""


class CurrencyMismatch(LedgerError):
    """Счета в одной транзакции в разных валютах."""


@dataclass(frozen=True)
class Entry:
    account_id: uuid.UUID
    amount: Decimal


def create_transaction(db: Session, type: str, entries: list[Entry]) -> uuid.UUID:
    """Проверяет правила и записывает транзакцию. commit делает вызывающий код."""
    # 1. Проверки, для которых база не нужна.
    if len(entries) < 2:
        raise TooFewEntries
    for entry in entries:
        # База округлила бы лишние знаки, и сумма могла бы перестать быть нулём.
        if entry.amount == 0 or entry.amount != round(entry.amount, 2):
            raise InvalidAmount(entry.amount)
    if sum(entry.amount for entry in entries) != 0:
        raise UnbalancedTransaction

    # 2. Итоговое изменение по каждому счёту: счёт может встретиться дважды.
    changes: dict[uuid.UUID, Decimal] = {}
    for entry in entries:
        changes[entry.account_id] = changes.get(entry.account_id, Decimal(0)) + entry.amount

    # 3. Счета должны существовать и быть в одной валюте.
    accounts = db.scalars(select(LedgerAccount).where(LedgerAccount.id.in_(changes))).all()
    if len(accounts) != len(changes):
        raise UnknownAccount
    if len({account.currency for account in accounts}) != 1:
        raise CurrencyMismatch

    # 4. Блокируем только счета, с которых списывают и которым нельзя в минус.
    # Зачисления (fees, получатель) никого не заставляют ждать.
    debited = [a.id for a in accounts if not a.allow_negative and changes[a.id] < 0]
    # FOR NO KEY UPDATE не мешает другим вставлять проводки со ссылкой на этот счёт.
    # Порядок по id защищает от deadlock, когда блокируются несколько счетов.
    db.execute(
        select(LedgerAccount.id)
        .where(LedgerAccount.id.in_(debited))
        .order_by(LedgerAccount.id)
        .with_for_update(key_share=True)
    )
    # Баланс читаем уже после блокировки.
    for account_id in debited:
        if get_balance(db, account_id) + changes[account_id] < 0:
            raise InsufficientFunds(account_id)

    # 5. Записываем.
    transaction = LedgerTransaction(type=type)
    db.add(transaction)
    db.flush()  # отправляет INSERT, но не делает commit
    db.add_all(
        LedgerEntry(transaction_id=transaction.id, account_id=e.account_id, amount=e.amount)
        for e in entries
    )
    db.flush()
    return transaction.id


def get_balance(db: Session, account_id: uuid.UUID) -> Decimal:
    """Баланс счёта = сумма его проводок."""
    total = select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
        LedgerEntry.account_id == account_id
    )
    return Decimal(db.execute(total).scalar_one())
