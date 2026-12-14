import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.modules.ledger import service
from app.modules.ledger.models import LedgerAccount, LedgerEntry, LedgerTransaction
from app.modules.ledger.service import Entry


def make_account(db: Session, type: str, allow_negative: bool = False) -> LedgerAccount:
    account = LedgerAccount(type=type, currency="UZS", allow_negative=allow_negative)
    db.add(account)
    db.flush()
    return account


def top_up(db: Session, external: LedgerAccount, account: LedgerAccount, amount: str) -> None:
    service.create_transaction(
        db,
        "topup",
        [Entry(external.id, -Decimal(amount)), Entry(account.id, Decimal(amount))],
    )


def count_transactions(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(LedgerTransaction)) or 0


def test_not_enough_money(db: Session) -> None:
    # дано: у Алисы 50 000
    external = make_account(db, "external", allow_negative=True)
    alice = make_account(db, "user_wallet")
    bob = make_account(db, "user_wallet")
    top_up(db, external, alice, "50000")

    # когда: пытаемся списать 100 000
    with pytest.raises(service.InsufficientFunds):
        service.create_transaction(
            db,
            "transfer",
            [Entry(alice.id, Decimal("-100000")), Entry(bob.id, Decimal("100000"))],
        )

    # тогда: балансы не изменились, есть только транзакция пополнения
    assert service.get_balance(db, alice.id) == Decimal("50000")
    assert service.get_balance(db, bob.id) == Decimal("0")
    assert count_transactions(db) == 1


def test_sum_must_be_zero(db: Session) -> None:
    external = make_account(db, "external", allow_negative=True)
    bob = make_account(db, "user_wallet")

    with pytest.raises(service.UnbalancedTransaction):
        service.create_transaction(
            db,
            "topup",
            [Entry(external.id, Decimal("-100000")), Entry(bob.id, Decimal("90000"))],
        )

    assert count_transactions(db) == 0


def test_needs_at_least_two_entries(db: Session) -> None:
    bob = make_account(db, "user_wallet")

    with pytest.raises(service.TooFewEntries):
        service.create_transaction(db, "transfer", [Entry(bob.id, Decimal("100000"))])

    assert count_transactions(db) == 0


def test_transfer_with_fee(db: Session) -> None:
    external = make_account(db, "external", allow_negative=True)
    alice = make_account(db, "user_wallet")
    bob = make_account(db, "user_wallet")
    fees = make_account(db, "fees")
    top_up(db, external, alice, "200000")

    service.create_transaction(
        db,
        "transfer",
        [
            Entry(alice.id, Decimal("-101000")),
            Entry(bob.id, Decimal("100000")),
            Entry(fees.id, Decimal("1000")),
        ],
    )

    assert service.get_balance(db, alice.id) == Decimal("99000")
    assert service.get_balance(db, bob.id) == Decimal("100000")
    assert service.get_balance(db, fees.id) == Decimal("1000")


@pytest.fixture
def committed(engine: Engine) -> Iterator[Engine]:
    """Для тестов с настоящими commit: после теста удаляет всё записанное."""
    yield engine
    with Session(engine) as db:
        for model in (LedgerEntry, LedgerTransaction, LedgerAccount):
            db.execute(delete(model))
        db.commit()


def test_parallel_transfers_cannot_overspend(committed: Engine) -> None:
    # Потокам нужны настоящие commit, поэтому фикстура db здесь не подходит.
    with Session(committed) as db:
        external = make_account(db, "external", allow_negative=True)
        alice = make_account(db, "user_wallet")
        bob = make_account(db, "user_wallet")
        top_up(db, external, alice, "100000")
        alice_id, bob_id = alice.id, bob.id
        db.commit()

    def spend(_: int) -> bool:
        with Session(committed) as session:
            try:
                service.create_transaction(
                    session,
                    "transfer",
                    [Entry(alice_id, Decimal("-100000")), Entry(bob_id, Decimal("100000"))],
                )
            except service.InsufficientFunds:
                return False
            # Пауза до commit: без блокировки остальные успеют увидеть старый баланс.
            time.sleep(0.2)
            session.commit()
            return True

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(spend, range(10)))

    with Session(committed) as db:
        assert results.count(True) == 1
        assert service.get_balance(db, alice_id) == Decimal("0")


@pytest.mark.parametrize("opposite", [True, False], ids=["opposite", "different_people"])
def test_transfers_with_fee_run_at_the_same_time(
    committed: Engine, monkeypatch: pytest.MonkeyPatch, opposite: bool
) -> None:
    # opposite: Алиса → Боб и Боб → Алиса. Иначе: Алиса → Боб и Вера → Гриша.
    with Session(committed) as db:
        external = make_account(db, "external", allow_negative=True)
        fees = make_account(db, "fees")
        users = [make_account(db, "user_wallet") for _ in range(4)]
        for user in users:
            top_up(db, external, user, "200000")
        fees_id = fees.id
        alice, bob, vera, grisha = [user.id for user in users]
        db.commit()

    pairs = [(alice, bob), (bob, alice) if opposite else (vera, grisha)]

    # Оба перевода обязаны одновременно дойти до проверки баланса, уже с блокировками.
    # Если один ждёт другого, барьер сломается по таймауту.
    both_locked = threading.Barrier(2, timeout=5)
    real_get_balance = service.get_balance

    def get_balance_together(session: Session, account_id: uuid.UUID) -> Decimal:
        both_locked.wait()
        return real_get_balance(session, account_id)

    monkeypatch.setattr(service, "get_balance", get_balance_together)

    def transfer(pair: tuple[uuid.UUID, uuid.UUID]) -> None:
        sender, recipient = pair
        with Session(committed) as session:
            service.create_transaction(
                session,
                "transfer",
                [
                    Entry(sender, Decimal("-101000")),
                    Entry(recipient, Decimal("100000")),
                    Entry(fees_id, Decimal("1000")),
                ],
            )
            session.commit()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(transfer, pairs))  # list() пробрасывает ошибки из потоков

    with Session(committed) as db:
        assert real_get_balance(db, fees_id) == Decimal("2000")
