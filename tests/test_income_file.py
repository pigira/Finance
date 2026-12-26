"""Reading the CSV file of Income: which rows are valid, and why the others are not."""

from datetime import date

import pytest

from app.services.csv_file import MAX_FILE_BYTES, FileRow, decode
from app.services.errors import FormError
from app.services.income_file import COLUMNS, read

TODAY = date(2026, 6, 30)
HEADER = ";".join(COLUMNS)
VALID = {
    "date_paiement": "2026-05-14",
    "compte": "Demo CTO",
    "type": "dividende",
    "titre": "Apple",
    "isin": "US0378331005",
    "devise": "USD",
    "brut": "2.08",
    "retenue": "0.31",
    "net": "1.77",
    "parts_reinvesties": "",
    "valeur_liquidative": "",
    "source": "demo",
}


def line(**changes: str) -> str:
    return ";".join({**VALID, **changes}.values())


def read_one(**changes: str) -> FileRow:
    (row,) = read(f"{HEADER}\n{line(**changes)}\n", TODAY)
    return row


def test_a_valid_row() -> None:
    entry = read_one().entry
    assert (entry.pay_date, entry.envelope_name, entry.type) == (
        date(2026, 5, 14),
        "Demo CTO",
        "dividende",
    )
    assert (entry.gross, entry.withholding, entry.net, entry.currency) == (2.08, 0.31, 1.77, "USD")
    assert (entry.isin, entry.shares, entry.share_price) == ("US0378331005", None, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"brut": "8.00", "retenue": "-1.20", "net": "9.20"},  # a refund
        {"brut": "-2.08", "retenue": "-0.31", "net": "-1.77"},  # a cancellation
        {"brut": "", "retenue": "", "net": "5"},
        {"net": "1.78"},  # one cent apart: rounding
        {"date_paiement": "2026-06-30"},  # today
    ],
)
def test_accepted(changes: dict[str, str]) -> None:
    row = read_one(**changes)
    assert row.error is None
    assert row.entry.net == float(changes.get("net", VALID["net"]))


def test_without_gross_nor_withholding_the_gross_is_the_net() -> None:
    entry = read_one(brut="", retenue="", net="5").entry
    assert (entry.gross, entry.withholding) == (5.0, 0.0)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"date_paiement": "14.05.2026"}, "Date illisible"),
        ({"date_paiement": "31/02/2026"}, "Date illisible"),
        ({"date_paiement": "2026-02-30"}, "Date illisible"),
        ({"date_paiement": "2026-07-01"}, "futur"),
        ({"type": "coupon"}, "Type inconnu"),
        ({"net": "1.79"}, "brut moins la retenue"),
        ({"net": "1,234.5"}, "Nombre invalide"),
        ({"net": "1e999"}, "Nombre invalide"),
        ({"net": "nan"}, "Nombre invalide"),
        ({"net": ""}, "Net manquant"),
        ({"brut": ""}, "Brut manquant"),
        ({"compte": ""}, "Compte manquant"),
        ({"titre": "", "isin": ""}, "Titre ou ISIN"),
        ({"devise": "GBX"}, "Devise invalide"),
        ({"source": "a;b"}, "Nombre de colonnes"),
        (
            {"type": "dividende_reinvesti", "brut": "-2", "retenue": "0", "net": "-2"},
            "net positif",
        ),
    ],
)
def test_an_invalid_row_says_why_and_leaves_the_others(
    changes: dict[str, str], reason: str
) -> None:
    rows = read(f"{HEADER}\n{line(**changes)}\n\n{line()}\n", TODAY)
    assert reason in rows[0].error
    assert rows[0].entry is None
    assert (rows[1].error, rows[1].line) == (None, 4)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "Colonnes manquantes"),
        (HEADER.replace(";", "|"), "Colonnes manquantes"),
        (HEADER.replace(";retenue", ""), "Colonnes manquantes : retenue"),
        (HEADER, "aucune ligne"),
        (f"{HEADER}\n{line(titre=chr(34) + 'Apple')}", "illisible à la ligne"),
    ],
)
def test_an_unusable_file_is_refused_as_a_whole(text: str, reason: str) -> None:
    with pytest.raises(FormError, match=reason):
        read(text, TODAY)


def test_a_file_saved_by_a_french_excel_is_read() -> None:
    row = read_one(date_paiement="14/05/2026", brut="2,08", retenue="0,31", net="1,77")
    assert row.error is None
    assert row.entry == read_one().entry


def test_commas_separate_too_with_a_decimal_point_and_iso_dates_only() -> None:
    def with_commas(**changes: str) -> FileRow:
        cells = {**VALID, **changes}.values()
        text = HEADER.replace(";", ",") + "\n" + ",".join(f'"{cell}"' for cell in cells)
        return read(text, TODAY)[0]

    assert with_commas().entry == read_one().entry
    # 1,234 could be a thousand, 05/06 a day in May: nothing is guessed.
    assert "Nombre invalide" in with_commas(net="1,77").error
    assert "Date illisible" in with_commas(date_paiement="14/05/2026").error


def test_only_utf8_within_the_size_limit() -> None:
    assert decode("\ufeffété".encode()) == "été"
    with pytest.raises(FormError, match="UTF-8"):
        decode("été".encode("latin-1"))
    with pytest.raises(FormError, match="volumineux"):
        decode(b"x" * (MAX_FILE_BYTES + 1))
