"""Schema creation and migrations, run against real SQLite files."""

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import db
from app.db import SCHEMA_VERSION, init_db, make_engine
from app.models import Asset, Envelope, SchemaVersion, Transaction
from app.services import envelopes

# The schema as version 1 of the application created it, verbatim.
V1_SCHEMA = """
CREATE TABLE schema_version (
    version INTEGER NOT NULL,
    applied_at DATETIME NOT NULL,
    PRIMARY KEY (version)
);
CREATE TABLE assets (
    id INTEGER NOT NULL,
    isin VARCHAR(12) NOT NULL,
    name VARCHAR(200) NOT NULL,
    asset_type VARCHAR(10) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    ticker VARCHAR(30),
    exchange VARCHAR(30) NOT NULL,
    price_scale FLOAT NOT NULL,
    manual_price BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_assets_isin_exchange UNIQUE (isin, exchange),
    CONSTRAINT ck_assets_type CHECK (asset_type in ('etf', 'stock', 'fund'))
);
CREATE TABLE fx_rates (
    currency VARCHAR(3) NOT NULL,
    rate_date DATE NOT NULL,
    rate FLOAT NOT NULL,
    source VARCHAR(20) NOT NULL,
    fetched_at DATETIME NOT NULL,
    PRIMARY KEY (currency, rate_date)
);
CREATE TABLE transactions (
    id INTEGER NOT NULL,
    asset_id INTEGER NOT NULL,
    type VARCHAR(4) NOT NULL,
    trade_date DATE NOT NULL,
    quantity FLOAT NOT NULL,
    unit_price FLOAT NOT NULL,
    fees FLOAT NOT NULL,
    fx_rate FLOAT,
    fx_source VARCHAR(20),
    broker VARCHAR(100),
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_transactions_type CHECK (type in ('buy', 'sell')),
    FOREIGN KEY(asset_id) REFERENCES assets (id)
);
CREATE INDEX ix_transactions_asset_date ON transactions (asset_id, trade_date);
CREATE TABLE price_history (
    asset_id INTEGER NOT NULL,
    price_date DATE NOT NULL,
    price FLOAT NOT NULL,
    source VARCHAR(20) NOT NULL,
    fetched_at DATETIME NOT NULL,
    PRIMARY KEY (asset_id, price_date),
    FOREIGN KEY(asset_id) REFERENCES assets (id)
);
INSERT INTO schema_version VALUES (1, '2026-01-05 09:00:00');
"""

# Four purchases: two at "Courtier A", one at "Courtier B", one without broker.
V1_PURCHASES = """
INSERT INTO assets VALUES
    (1, 'US5949181045', 'Microsoft Corporation', 'stock', 'USD', 'MSFT', 'NMS', 1.0, 0),
    (2, 'IE00B4L5Y983', 'iShares Core MSCI World', 'etf', 'EUR', 'IWDA.AS', 'AMS', 1.0, 0);
INSERT INTO transactions VALUES
    (1, 1, 'buy', '2024-03-15', 10.0, 400.0, 1.0, 1.09, 'ecb', 'Courtier A', '2026-01-05 09:01:00'),
    (2, 1, 'buy', '2025-06-02', 5.0, 450.0, 1.0, 1.14, 'ecb', 'Courtier A', '2026-01-05 09:02:00'),
    (3, 2, 'buy', '2023-09-12', 10.0, 80.0, 2.0, NULL, NULL, 'Courtier B', '2026-01-05 09:03:00'),
    (4, 2, 'buy', '2022-01-31', 3.0, 70.0, 0.0, NULL, NULL, NULL, '2026-01-05 09:04:00');
"""


# The schema as version 2 left it (envelopes, no cost properties), with one purchase.
V2_DATABASE = """
CREATE TABLE schema_version (
    version INTEGER NOT NULL,
    applied_at DATETIME NOT NULL,
    PRIMARY KEY (version)
);
CREATE TABLE envelopes (
    id INTEGER NOT NULL,
    name VARCHAR(100) NOT NULL,
    envelope_type VARCHAR(20) NOT NULL,
    broker VARCHAR(100),
    opening_date DATE,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_envelopes_name UNIQUE (name),
    CONSTRAINT ck_envelopes_type
        CHECK (envelope_type in ('cto', 'pea', 'pea_pme', 'assurance_vie', 'per'))
);
CREATE TABLE assets (
    id INTEGER NOT NULL,
    isin VARCHAR(12) NOT NULL,
    name VARCHAR(200) NOT NULL,
    asset_type VARCHAR(10) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    ticker VARCHAR(30),
    exchange VARCHAR(30) NOT NULL,
    price_scale FLOAT NOT NULL,
    manual_price BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_assets_isin_exchange UNIQUE (isin, exchange),
    CONSTRAINT ck_assets_type CHECK (asset_type in ('etf', 'stock', 'fund'))
);
CREATE TABLE fx_rates (
    currency VARCHAR(3) NOT NULL,
    rate_date DATE NOT NULL,
    rate FLOAT NOT NULL,
    source VARCHAR(20) NOT NULL,
    fetched_at DATETIME NOT NULL,
    PRIMARY KEY (currency, rate_date)
);
CREATE TABLE transactions (
    id INTEGER NOT NULL,
    asset_id INTEGER NOT NULL,
    envelope_id INTEGER NOT NULL,
    type VARCHAR(4) NOT NULL,
    trade_date DATE NOT NULL,
    quantity FLOAT NOT NULL,
    unit_price FLOAT NOT NULL,
    fees FLOAT NOT NULL,
    fx_rate FLOAT,
    fx_source VARCHAR(20),
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_transactions_type CHECK (type in ('buy', 'sell')),
    FOREIGN KEY(asset_id) REFERENCES assets (id),
    FOREIGN KEY(envelope_id) REFERENCES envelopes (id)
);
CREATE INDEX ix_transactions_asset_date ON transactions (asset_id, trade_date);
CREATE TABLE price_history (
    asset_id INTEGER NOT NULL,
    price_date DATE NOT NULL,
    price FLOAT NOT NULL,
    source VARCHAR(20) NOT NULL,
    fetched_at DATETIME NOT NULL,
    PRIMARY KEY (asset_id, price_date),
    FOREIGN KEY(asset_id) REFERENCES assets (id)
);
INSERT INTO schema_version VALUES (2, '2026-11-20 09:00:00');
INSERT INTO envelopes VALUES (1, 'PEA Boursorama', 'pea', 'Boursorama', '2019-02-04',
    '2026-11-20 09:00:00');
INSERT INTO assets VALUES
    (1, 'IE00B4L5Y983', 'iShares Core MSCI World', 'etf', 'EUR', 'IWDA.AS', 'AMS', 1.0, 0);
INSERT INTO transactions VALUES
    (1, 1, 1, 'buy', '2023-09-12', 10.0, 80.0, 2.0, NULL, NULL, '2026-11-20 09:01:00');
"""


def fresh_engine(tmp_path: Path) -> Engine:
    return make_engine(f"sqlite:///{tmp_path}/fresh.db")


def v1_engine(tmp_path: Path, purchases: str = V1_PURCHASES) -> Engine:
    """A database file exactly as version 1 left it, holding `purchases` (SQL inserts)."""
    engine = make_engine(f"sqlite:///{tmp_path}/v1.db")
    with engine.connect() as connection:
        connection.connection.executescript(V1_SCHEMA + purchases)
    return engine


def test_new_database_starts_with_a_default_envelope(tmp_path: Path) -> None:
    engine = fresh_engine(tmp_path)
    init_db(engine)

    with Session(engine) as session:
        assert session.scalar(select(SchemaVersion.version)) == SCHEMA_VERSION
        only = envelopes.all_envelopes(session)
        assert [(e.name, e.envelope_type, e.broker, e.opening_date) for e in only] == [
            ("Compte par défaut", "cto", None, None)
        ]


def test_v1_brokers_become_envelopes(tmp_path: Path) -> None:
    engine = v1_engine(tmp_path)
    init_db(engine)

    with Session(engine) as session:
        assert session.scalar(select(SchemaVersion.version)) == SCHEMA_VERSION
        found = envelopes.all_envelopes(session)
        assert [(e.name, e.envelope_type, e.broker, e.opening_date) for e in found] == [
            ("Compte par défaut", "cto", None, None),
            ("Courtier A", "cto", "Courtier A", None),
            ("Courtier B", "cto", "Courtier B", None),
        ]

        lots = session.scalars(select(Transaction).order_by(Transaction.id)).all()
        assert [(lot.id, lot.envelope.name) for lot in lots] == [
            (1, "Courtier A"),
            (2, "Courtier A"),
            (3, "Courtier B"),
            (4, "Compte par défaut"),
        ]
        # Nothing else about a purchase changes.
        first = lots[0]
        assert (first.asset.isin, first.trade_date, first.quantity, first.fx_rate) == (
            "US5949181045",
            date(2024, 3, 15),
            10.0,
            1.09,
        )

    columns = {column["name"] for column in inspect(engine).get_columns("transactions")}
    assert "broker" not in columns


def test_starting_again_after_the_migration_changes_nothing(tmp_path: Path) -> None:
    engine = v1_engine(tmp_path)
    init_db(engine)
    init_db(engine)

    with Session(engine) as session:
        assert session.scalar(select(SchemaVersion.version)) == SCHEMA_VERSION
        assert len(envelopes.all_envelopes(session)) == 3
        assert len(session.scalars(select(Transaction)).all()) == 4


def test_v1_database_without_purchases_gets_the_default_envelope(tmp_path: Path) -> None:
    engine = v1_engine(tmp_path, purchases="")
    init_db(engine)

    with Session(engine) as session:
        assert session.scalar(select(SchemaVersion.version)) == SCHEMA_VERSION
        assert [e.name for e in envelopes.all_envelopes(session)] == ["Compte par défaut"]


def test_v1_purchases_all_with_a_broker_need_no_default_envelope(tmp_path: Path) -> None:
    every_lot_has_a_broker = V1_PURCHASES.replace("NULL, NULL, NULL,", "NULL, NULL, 'Courtier B',")
    engine = v1_engine(tmp_path, purchases=every_lot_has_a_broker)
    init_db(engine)

    with Session(engine) as session:
        assert [e.name for e in envelopes.all_envelopes(session)] == ["Courtier A", "Courtier B"]
        lots = session.scalars(select(Transaction).order_by(Transaction.id)).all()
        assert [lot.envelope.name for lot in lots] == [
            "Courtier A",
            "Courtier A",
            "Courtier B",
            "Courtier B",
        ]


def test_v2_envelopes_get_empty_cost_properties(tmp_path: Path) -> None:
    engine = make_engine(f"sqlite:///{tmp_path}/v2.db")
    with engine.connect() as connection:
        connection.connection.executescript(V2_DATABASE)
    init_db(engine)
    init_db(engine)  # and starting again changes nothing

    with Session(engine) as session:
        assert session.scalar(select(SchemaVersion.version)) == SCHEMA_VERSION
        pea = session.get(Envelope, 1)
        assert (pea.name, pea.opening_date) == ("PEA Boursorama", date(2019, 2, 4))
        # Nothing was filled in yet: no fee, and no tax rate (unknown, not zero).
        assert (pea.management_fee_pct, pea.order_fee_min_eur, pea.exit_tax_rate_before_pct) == (
            None,
            None,
            None,
        )
        assert session.get(Asset, 1).ongoing_charges_pct is None
        lot = session.get(Transaction, 1)
        assert (lot.envelope.name, lot.quantity) == ("PEA Boursorama", 10.0)


# ---- version 4: origin, market price, and the backup taken before any migration ----

V3_DATABASE = (
    V2_DATABASE.replace(
        "INSERT INTO schema_version VALUES (2,", "INSERT INTO schema_version VALUES (3,"
    )
    + "".join(
        f"ALTER TABLE {table} ADD COLUMN {name} {sql_type};\n"
        for table, columns in db.V3_COLUMNS.items()
        for name, sql_type in columns.items()
    )
    + """
UPDATE envelopes SET order_fee_pct = 0.5, exit_tax_rate_before_pct = 31.4;
UPDATE assets SET ongoing_charges_pct = 0.2;
INSERT INTO transactions VALUES
    (2, 1, 1, 'buy', '2024-05-02', 0.123456789, 91.37, 0.0, NULL, NULL, '2026-11-20 09:02:00');
"""
)


def old_database(tmp_path: Path, script: str) -> Path:
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(script)
    return path


def rows(path: Path, table: str, columns: str = "*") -> list[tuple]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(f"SELECT {columns} FROM {table} ORDER BY 1").fetchall()


def columns_of(path: Path, table: str) -> str:
    with closing(sqlite3.connect(path)) as connection:
        return ", ".join(row[1] for row in connection.execute(f"PRAGMA table_info({table})"))


def test_v3_migration_keeps_every_value_and_adds_defaults(tmp_path: Path) -> None:
    path = old_database(tmp_path, V3_DATABASE)
    tables = ("transactions", "assets", "envelopes")
    old_columns = {table: columns_of(path, table) for table in tables}
    before = {table: rows(path, table) for table in tables}

    init_db(make_engine(f"sqlite:///{path}"))

    assert {table: rows(path, table, old_columns[table]) for table in tables} == before
    assert rows(path, "transactions", "id, origin, market_price") == [
        (1, "standard", None),
        (2, "standard", None),
    ]
    assert rows(path, "assets", "espp_discount_pct") == [(None,)]
    assert rows(path, "schema_version", "version") == [(SCHEMA_VERSION,)]


@pytest.mark.parametrize(
    ("version", "script"),
    [(1, V1_SCHEMA + V1_PURCHASES), (2, V2_DATABASE), (3, V3_DATABASE)],
)
def test_every_old_version_is_backed_up_then_migrated(
    tmp_path: Path, version: int, script: str
) -> None:
    path = old_database(tmp_path, script)
    before = rows(path, "transactions")
    engine = make_engine(f"sqlite:///{path}")
    init_db(engine)
    init_db(engine)  # up to date: no second backup

    (backup,) = (tmp_path / "backups").iterdir()
    assert backup.name.startswith(f"old-v{version}-")
    assert rows(backup, "transactions") == before
    assert rows(backup, "schema_version", "version") == [(version,)]
    assert {row[0] for row in rows(path, "transactions", "origin")} == {"standard"}


def test_a_new_database_needs_no_backup(tmp_path: Path) -> None:
    init_db(fresh_engine(tmp_path))
    assert not (tmp_path / "backups").exists()


def test_a_failed_backup_blocks_the_migration(tmp_path: Path) -> None:
    path = old_database(tmp_path, V3_DATABASE)
    before = path.read_bytes()
    (tmp_path / "backups").write_text("a file where the folder should be")

    with pytest.raises(OSError):
        init_db(make_engine(f"sqlite:///{path}"))
    assert path.read_bytes() == before


def test_an_incomplete_backup_blocks_the_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = old_database(tmp_path, V3_DATABASE)
    before = path.read_bytes()
    counts = iter([{"transactions": 2}, {"transactions": 1}])
    monkeypatch.setattr(db, "_row_counts", lambda connection: next(counts))

    with pytest.raises(RuntimeError, match="not migrated"):
        init_db(make_engine(f"sqlite:///{path}"))
    assert path.read_bytes() == before


def test_a_failed_migration_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = old_database(tmp_path, V3_DATABASE)
    before = (columns_of(path, "transactions"), rows(path, "transactions"))
    # The first table is altered, then the second one fails.
    broken = {"transactions": db.V4_COLUMNS["transactions"], "assets": {"x": "FLOAT NOT NULL"}}
    monkeypatch.setattr(db, "V4_COLUMNS", broken)

    with pytest.raises(Exception, match="NOT NULL"):
        init_db(make_engine(f"sqlite:///{path}"))
    assert (columns_of(path, "transactions"), rows(path, "transactions")) == before
    assert rows(path, "schema_version", "version") == [(3,)]


@pytest.mark.parametrize("script", ["", V1_SCHEMA + V1_PURCHASES, V3_DATABASE])
def test_an_unknown_origin_is_refused_by_the_database(tmp_path: Path, script: str) -> None:
    engine = make_engine(f"sqlite:///{old_database(tmp_path, script)}")
    init_db(engine)
    insert = (
        "INSERT INTO transactions (asset_id, envelope_id, type, trade_date, quantity, unit_price, "
        "fees, created_at, origin) VALUES (1, 1, 'buy', '2025-01-01', 1, 1, 0, '2025-01-01', 'x')"
    )
    with engine.connect() as connection, pytest.raises(IntegrityError, match="origin"):
        connection.execute(text(insert))


# ---- version 5: the table of the Income -------------------------------------------

V4_DATABASE = (
    V3_DATABASE.replace(
        "INSERT INTO schema_version VALUES (3,", "INSERT INTO schema_version VALUES (4,"
    )
    + "".join(
        f"ALTER TABLE {table} ADD COLUMN {name} {sql_type};\n"
        for table, columns in db.V4_COLUMNS.items()
        for name, sql_type in columns.items()
    )
    + """
UPDATE transactions SET origin = 'drip', market_price = 92.5 WHERE id = 2;
INSERT INTO price_history VALUES (1, '2026-11-20', 95.0, 'yahoo', '2026-11-20 10:00:00');
INSERT INTO fx_rates VALUES ('USD', '2026-11-20', 1.1, 'ecb', '2026-11-20 10:00:00');
"""
)


def assert_kept(path: Path, before: dict[str, tuple[str, list[tuple]]]) -> None:
    """Every value is still there; the only new column of these tables is empty (version 8)."""
    for table, (old_columns, old_rows) in before.items():
        assert rows(path, table, old_columns) == old_rows
        added = ", country" if table == "envelopes" else ""
        assert columns_of(path, table) == old_columns + added
    assert {country for (country,) in rows(path, "envelopes", "country")} == {None}


def test_v4_migration_only_adds_a_table(tmp_path: Path) -> None:
    path = old_database(tmp_path, V4_DATABASE)
    tables = ("transactions", "assets", "envelopes", "price_history", "fx_rates")
    before = {table: (columns_of(path, table), rows(path, table)) for table in tables}

    init_db(make_engine(f"sqlite:///{path}"))

    assert_kept(path, before)
    assert rows(path, "cash_movements") == []
    assert rows(path, "schema_version", "version") == [(SCHEMA_VERSION,)]
    (backup,) = (tmp_path / "backups").iterdir()
    assert backup.name.startswith("old-v4-")
    assert {table: (columns_of(backup, table), rows(backup, table)) for table in tables} == before


# ---- version 6: the table of the published dividends ------------------------------

V5_DATABASE = (
    V4_DATABASE.replace(
        "INSERT INTO schema_version VALUES (4,", "INSERT INTO schema_version VALUES (5,"
    )
    + """
CREATE TABLE cash_movements (
    id INTEGER NOT NULL,
    envelope_id INTEGER NOT NULL,
    asset_id INTEGER,
    isin VARCHAR(12),
    title VARCHAR(200) NOT NULL,
    lot_id INTEGER,
    lot_created BOOLEAN NOT NULL,
    type VARCHAR(20) NOT NULL,
    pay_date DATE NOT NULL,
    gross FLOAT NOT NULL,
    withholding FLOAT NOT NULL,
    net FLOAT NOT NULL,
    currency VARCHAR(3) NOT NULL,
    fx_rate FLOAT,
    fx_source VARCHAR(20),
    source VARCHAR(200) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_cash_movements_type
        CHECK (type in ('dividende', 'interet', 'indemnite', 'dividende_reinvesti')),
    CONSTRAINT uq_cash_movements_lot UNIQUE (lot_id),
    FOREIGN KEY(envelope_id) REFERENCES envelopes (id),
    FOREIGN KEY(asset_id) REFERENCES assets (id),
    FOREIGN KEY(lot_id) REFERENCES transactions (id)
);
CREATE INDEX ix_cash_movements_envelope_date ON cash_movements (envelope_id, pay_date);
INSERT INTO cash_movements VALUES
    (1, 1, 1, 'IE00B4L5Y983', 'MSCI World', 2, 0, 'dividende_reinvesti', '2024-05-02',
     11.28, 0.0, 11.28, 'EUR', NULL, NULL, 'releve.csv', '2026-12-01 09:00:00'),
    (2, 1, NULL, NULL, 'Interets', NULL, 0, 'interet', '2025-12-31',
     10.0, 1.5, 8.5, 'USD', 1.1, 'ecb', 'releve.csv', '2026-12-01 09:00:00');
"""
)


def test_v5_migration_only_adds_a_table(tmp_path: Path) -> None:
    path = old_database(tmp_path, V5_DATABASE)
    tables = (
        *("transactions", "assets", "envelopes", "price_history", "fx_rates"),
        "cash_movements",
    )
    before = {table: (columns_of(path, table), rows(path, table)) for table in tables}

    engine = make_engine(f"sqlite:///{path}")
    init_db(engine)
    init_db(engine)  # up to date: no second backup

    assert_kept(path, before)
    assert rows(path, "dividend_events") == rows(path, "share_splits") == []
    assert rows(path, "schema_version", "version") == [(SCHEMA_VERSION,)]
    (backup,) = (tmp_path / "backups").iterdir()
    assert backup.name.startswith("old-v5-")
    assert {table: (columns_of(backup, table), rows(backup, table)) for table in tables} == before


@pytest.mark.parametrize(
    "table", ["cash_movements", "dividend_events", "share_splits", "tax_details"]
)
@pytest.mark.parametrize(
    "script", ["", V1_SCHEMA + V1_PURCHASES, V2_DATABASE, V3_DATABASE, V4_DATABASE]
)
def test_a_new_table_is_the_same_whatever_the_version_before(
    tmp_path: Path, script: str, table: str
) -> None:
    path = old_database(tmp_path, script)
    init_db(make_engine(f"sqlite:///{path}"))
    init_db(make_engine(f"sqlite:///{tmp_path}/new.db"))
    definition = f"SELECT sql FROM sqlite_master WHERE tbl_name = '{table}' ORDER BY name"
    with (
        closing(sqlite3.connect(path)) as migrated,
        closing(sqlite3.connect(tmp_path / "new.db")) as new,
    ):
        assert migrated.execute(definition).fetchall() == new.execute(definition).fetchall()
