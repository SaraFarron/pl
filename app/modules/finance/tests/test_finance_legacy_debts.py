import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.auth.models import User
from app.modules.finance import debts, fx, legacy_debts
from app.modules.finance.legacy_debts import Balance, LegacyError
from app.modules.finance.models import Debt, DebtBalance
from app.modules.finance.service import FinanceError

JAN = date(2024, 1, 28)
FEB = date(2024, 2, 28)

# Shaped like the `data` cell in sarapl/main.ipynb. Sums stay as sums, as there.
SAMPLE = """data = {
    "28.01.2024": {
        "income": "1", "expences": "1", "debt": {"yandex": 100, "tinek": 50},
    },
    "28.02.2024": {"income": "1", "expences": "1", "debt": {"yandex": 40}},
    "28.03.2024": {"income": "1", "expences": "1", "debt": None},
    "28.04.2024": {"income": "1", "expences": "1"},
    "28.05.2024": {
        "income": "1",
        "expences": "1",
        "debt": {"yandex": 84117+34416-137701},
    },
    "28.06.2024": {"income": "1", "expences": "1", "debt": {"yandex": 0}},
    "28.07.2024": {
        "income": "1",
        "expences": "1",
        "debt": {"yandex": 67269.67, "Паша": 100.5*2},
    },
}
"""


def write_notebook(tmp_path: Path, source: str) -> Path:
    notebook = {
        "cells": [
            {"cell_type": "markdown", "source": ["# notes\n"]},
            {"cell_type": "code", "source": source.splitlines(keepends=True)},
            {"cell_type": "code", "source": ["print(len(data))\n"]},
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    path = tmp_path / "main.ipynb"
    path.write_text(json.dumps(notebook, ensure_ascii=False), encoding="utf-8")
    return path


def test_reads_balances_and_skips_null_and_missing_values(tmp_path: Path) -> None:
    reading = legacy_debts.read_notebook(write_notebook(tmp_path, SAMPLE))

    assert [(b.as_of, b.creditor, b.amount) for b in reading.balances] == [
        (JAN, "yandex", Decimal(100)),
        (JAN, "tinek", Decimal(50)),
        (FEB, "yandex", Decimal(40)),
        (date(2024, 6, 28), "yandex", Decimal(0)),
        (date(2024, 7, 28), "yandex", Decimal("67269.67")),
        (date(2024, 7, 28), "Паша", Decimal("201.0")),
    ]
    # March has `debt: None` and April has no `debt` key. Neither becomes a zero.
    assert reading.months_without_debts == 2


def test_a_negative_result_is_reported_and_not_imported(tmp_path: Path) -> None:
    reading = legacy_debts.read_notebook(write_notebook(tmp_path, SAMPLE))

    assert not any(b.amount < 0 for b in reading.balances)
    assert len(reading.rejected) == 1
    assert "negative" in reading.rejected[0]
    assert "28.05.2024 yandex: -19168" in reading.rejected[0]


def test_values_are_read_without_running_the_notebook(tmp_path: Path) -> None:
    source = 'data = {"28.01.2024": {"debt": {"yandex": __import__("os").getpid()}}}\n'

    with pytest.raises(LegacyError, match="Only numbers"):
        legacy_debts.read_notebook(write_notebook(tmp_path, source))


@pytest.mark.parametrize(
    "source",
    [
        'data = {"28.01.2024": {"debt": None}, "28.01.2024": {"debt": None}}\n',
        'data = {"28.01.2024": {"debt": {"yandex": 1, "yandex ": 2}}}\n',
        "data = {}\ndata = {}\n",
        'data = {}\ndata["28.01.2024"] = {"debt": None}\n',
        'data = {"28.13.2024": {"debt": None}}\n',
        "x = 1\n",
        "data = (\n",
    ],
)
def test_unexpected_structure_stops_the_import(tmp_path: Path, source: str) -> None:
    with pytest.raises(LegacyError):
        legacy_debts.read_notebook(write_notebook(tmp_path, source))


def balances(*rows: tuple[date, str, str]) -> list[Balance]:
    return [Balance(day, name, Decimal(amount)) for day, name, amount in rows]


ROWS = balances(
    (JAN, "yandex", "100"),
    (JAN, "tinek", "50"),
    (FEB, "yandex", "40"),
)


def count(db: Session, model: type[Debt] | type[DebtBalance]) -> int:
    return len(db.scalars(select(model)).all())


def test_dry_run_writes_nothing_and_fetches_no_rates(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_rates(*args: object) -> Decimal:
        raise AssertionError("planning fetched a rate")

    monkeypatch.setattr(fx, "get_rate", no_rates)

    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)

    assert plan.new_debts == ["yandex", "tinek"]
    assert len(plan.new_balances) == 3
    assert count(db, Debt) == 0
    assert count(db, DebtBalance) == 0


def test_applying_twice_imports_each_balance_once(db: Session, ana: User) -> None:
    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)
    assert legacy_debts.apply_plan(db, ana, plan, "USD") == 3

    again = legacy_debts.build_plan(db, ana, "USD", ROWS)

    assert again.new_debts == []
    assert again.new_balances == []
    assert again.unchanged == 3
    assert again.conflicts == []
    assert count(db, Debt) == 2
    assert count(db, DebtBalance) == 3


def test_imported_rows_keep_the_amount_and_its_conversion(
    db: Session, ana: User
) -> None:
    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)
    legacy_debts.apply_plan(db, ana, plan, "USD")

    yandex = db.scalar(select(Debt).where(Debt.creditor == "yandex"))
    assert yandex is not None
    assert yandex.currency == "USD"
    assert yandex.opened_on is None
    assert yandex.closed_on is None
    feb = debts.history(db, ana, yandex)[0]
    assert feb.as_of == FEB
    assert feb.amount == Decimal("40")
    assert feb.rate == Decimal("0.9")
    assert feb.amount_default == Decimal("36.00")
    assert feb.payment is None
    assert feb.source == "legacy-import"


def test_an_existing_debt_gets_the_balances_without_a_duplicate(
    db: Session, ana: User
) -> None:
    # Created by hand, with different capitalisation and the same figure on JAN.
    debts.create_debt(
        db,
        ana,
        creditor="Yandex",
        currency="USD",
        opened_on=None,
        as_of=JAN,
        amount=Decimal(100),
    )

    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)

    assert plan.new_debts == ["tinek"]
    assert plan.unchanged == 1
    assert plan.conflicts == []
    legacy_debts.apply_plan(db, ana, plan, "USD")
    assert count(db, Debt) == 2
    assert count(db, DebtBalance) == 3


def test_a_different_amount_on_the_same_date_is_a_conflict(
    db: Session, ana: User
) -> None:
    debts.create_debt(
        db,
        ana,
        creditor="yandex",
        currency="USD",
        opened_on=None,
        as_of=JAN,
        amount=Decimal(90),
    )

    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)

    assert len(plan.conflicts) == 1
    assert "stored 90.00, notebook 100" in plan.conflicts[0]
    with pytest.raises(LegacyError, match="Resolve the conflicts"):
        legacy_debts.apply_plan(db, ana, plan, "USD")
    assert count(db, DebtBalance) == 1


def test_two_debts_with_the_same_name_in_one_currency_are_a_conflict(
    db: Session, ana: User
) -> None:
    for _ in range(2):
        debts.create_debt(
            db,
            ana,
            creditor="yandex",
            currency="USD",
            opened_on=None,
            as_of=JAN,
            amount=Decimal(100),
        )

    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)

    assert any("2 debts in USD" in line for line in plan.conflicts)


def test_another_users_debt_is_never_used(db: Session, ana: User, ben: User) -> None:
    debts.create_debt(
        db,
        ben,
        creditor="yandex",
        currency="USD",
        opened_on=None,
        as_of=JAN,
        amount=Decimal(100),
    )

    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)
    legacy_debts.apply_plan(db, ana, plan, "USD")

    assert plan.new_debts == ["yandex", "tinek"]
    owners = sorted(debt.user_id for debt in db.scalars(select(Debt)))
    assert owners == sorted([ben.id, ana.id, ana.id])
    ben_rows = db.scalars(select(DebtBalance).where(DebtBalance.user_id == ben.id))
    assert len(ben_rows.all()) == 1


def test_a_failed_rate_fetch_writes_nothing(
    db: Session, ana: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = legacy_debts.build_plan(db, ana, "USD", ROWS)

    def down(*args: object) -> Decimal:
        raise fx.FxError("offline")

    monkeypatch.setattr(fx, "get_rate", down)

    with pytest.raises(FinanceError):
        legacy_debts.apply_plan(db, ana, plan, "USD")
    assert count(db, Debt) == 0
    assert count(db, DebtBalance) == 0


def test_the_command_line_is_a_dry_run_unless_apply_is_given(
    tmp_path: Path,
    session_factory: sessionmaker[Session],
    ana: User,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = write_notebook(tmp_path, SAMPLE)
    monkeypatch.setattr(legacy_debts, "SessionLocal", session_factory)
    argv = ["legacy_debts", "--email", ana.email, "--source", str(path)]
    argv += ["--currency", "USD"]

    monkeypatch.setattr(sys, "argv", argv)
    legacy_debts.main()
    assert "Dry run only" in capsys.readouterr().out
    with session_factory() as check:
        assert count(check, Debt) == 0

    monkeypatch.setattr(sys, "argv", [*argv, "--apply"])
    legacy_debts.main()
    with session_factory() as check:
        # yandex, tinek and Паша; six balances, the negative one left out.
        assert count(check, Debt) == 3
        assert count(check, DebtBalance) == 6
