import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, make_url
from sqlalchemy.orm import Session
from testcontainers.postgres import PostgresContainer

from app.database import Base
from app.modules.ledger import models  # noqa: F401  (регистрирует таблицы в Base)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    """Пустая база на время всех тестов.

    По умолчанию Testcontainers поднимает временный PostgreSQL.
    Если задан TEST_DATABASE_URL, используется эта база.
    """
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        # Тесты удаляют таблицы, поэтому рабочую базу трогать нельзя.
        assert (make_url(url).database or "").endswith("_test"), "нужна база с именем *_test"
        yield from _prepare(url)
    else:
        with PostgresContainer("postgres:16-alpine", driver="psycopg2") as postgres:
            yield from _prepare(postgres.get_connection_url())


def _prepare(url: str) -> Iterator[Engine]:
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def db(engine: Engine) -> Iterator[Session]:
    """Сессия для одного теста. Всё, что он записал, в конце откатывается."""
    with engine.connect() as connection:
        transaction = connection.begin()
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            yield session
        transaction.rollback()
