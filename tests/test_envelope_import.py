"""Importing the Envelopes ("Comptes") from a CSV file: preview, refusals, template."""

from datetime import date
from html import unescape

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DEFAULT_ENVELOPE_NAME, Envelope
from tests.conftest import EUR_ETF_LOT, Importer

HEADER = "name,envelope_type,broker,opening_date,order_fee_pct,order_fee_min_eur\n"
PEA = "PEA Démo,pea,Courtier Démo,2019-02-04,0.5,1.99\n"


@pytest.fixture
def importer(client: TestClient) -> Importer:
    return Importer(client, "envelopes")


def names(session: Session) -> list[str]:
    session.expire_all()
    return list(session.scalars(select(Envelope.name).order_by(Envelope.id)))


def test_an_envelope_is_imported_with_its_properties(
    importer: Importer, session: Session, client: TestClient
) -> None:
    client.post("/lots", data=EUR_ETF_LOT)  # "Compte par défaut" is in use
    page = importer.preview(HEADER + PEA)
    assert importer.counts(page) == {"Nouvelles lignes": 1, "Refusées": 0, "Déjà présentes": 0}
    assert "PEA Démo" in page and "04/02/2019" in page
    assert names(session) == [DEFAULT_ENVELOPE_NAME]  # nothing is written yet

    assert importer.run(HEADER + PEA) == 1
    assert names(session) == [DEFAULT_ENVELOPE_NAME, "PEA Démo"]
    pea = session.scalar(select(Envelope).where(Envelope.name == "PEA Démo"))
    assert (pea.envelope_type, pea.broker, pea.opening_date) == (
        "pea",
        "Courtier Démo",
        date(2019, 2, 4),
    )
    assert (pea.order_fee_pct, pea.order_fee_min_eur, pea.account_fee_eur) == (0.5, 1.99, None)


def test_private_mode_hides_the_amounts(importer: Importer, client: TestClient) -> None:
    client.cookies.set("pecule_private", "1")
    page = importer.preview(HEADER + PEA)
    assert "0,5" in page.split("order_fee_pct</code>")[1][:10]
    assert "•••" in page.split("order_fee_min_eur</code>")[1][:10]


def test_the_same_file_twice_adds_nothing(importer: Importer, session: Session) -> None:
    assert importer.run(HEADER + PEA) == 1
    assert importer.counts(importer.preview(HEADER + PEA))["Déjà présentes"] == 1
    assert importer.run(HEADER + PEA) == 0
    assert names(session) == ["PEA Démo"]


def test_a_file_saved_by_a_french_excel(importer: Importer, session: Session) -> None:
    text = "name;envelope_type;opening_date;order_fee_pct\nPEA Démo;PEA;04/02/2019;0,5\n"
    assert importer.run(text) == 1
    pea = session.scalar(select(Envelope).where(Envelope.name == "PEA Démo"))
    assert (pea.opening_date, pea.order_fee_pct) == (date(2019, 2, 4), 0.5)


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (",pea,,,,", "name : Nom requis"),
        ("X,livret,,,,", "envelope_type : Valeur invalide ou manquante"),
        ("X,pea,,2999-01-01,,", "opening_date : La date d'ouverture ne peut pas être"),
        ("X,pea,,,250,", "order_fee_pct : Entre 0 et 100 %"),
        ("X,pea,,,a lot,", "Nombre invalide dans « order_fee_pct »"),
        ("PEA Démo,cto,,,,", "Ce nom est déjà sur la ligne 2"),
    ],
)
def test_a_refused_row_says_why_with_its_line(importer: Importer, row: str, reason: str) -> None:
    page = importer.preview(HEADER + PEA + row + "\n")
    assert importer.refused(page).keys() == {3}
    assert reason in importer.refused(page)[3]
    assert importer.run(HEADER + PEA + row + "\n") == 1


def test_a_known_name_with_other_values_is_refused(importer: Importer, session: Session) -> None:
    importer.run(HEADER + PEA)
    page = importer.preview(HEADER + PEA.replace("0.5", "0.6"))
    assert "Un compte porte déjà ce nom, avec d'autres valeurs" in importer.refused(page)[2]


# ---- the "Compte par défaut" of a new database -------------------------------------


def test_the_untouched_default_envelope_gives_way(importer: Importer, session: Session) -> None:
    page = importer.preview(HEADER + PEA)
    assert "« Compte par défaut », vide, sera supprimé" in page
    importer.run(HEADER + PEA)
    assert names(session) == ["PEA Démo"]


def test_it_takes_the_values_of_the_file(importer: Importer, session: Session) -> None:
    row = f"{DEFAULT_ENVELOPE_NAME},cto,Courtier Démo,,,\n"
    assert importer.run(HEADER + PEA + row) == 2
    assert names(session) == ["PEA Démo", DEFAULT_ENVELOPE_NAME]
    default = session.scalar(select(Envelope).where(Envelope.name == DEFAULT_ENVELOPE_NAME))
    assert default.broker == "Courtier Démo"


def test_it_stays_when_the_file_has_the_same(importer: Importer, session: Session) -> None:
    row = f"{DEFAULT_ENVELOPE_NAME},cto,,,,\n"
    page = importer.preview(HEADER + row + PEA)
    assert importer.counts(page)["Déjà présentes"] == 1
    assert "sera supprimé" not in page
    assert importer.run(HEADER + row + PEA) == 1
    assert names(session) == [DEFAULT_ENVELOPE_NAME, "PEA Démo"]


# ---- the template --------------------------------------------------------------------


def test_the_template_is_not_imported_until_filled_in(importer: Importer, session: Session) -> None:
    text = importer.template()
    page = importer.preview(text)
    assert importer.counts(page)["Nouvelles lignes"] == 0
    assert set(importer.refused(page).values()) == {"Ligne d'exemple du modèle"}
    assert importer.run(text) == 0

    filled = text.replace(importer.example, "PEA Démo", 1)
    assert importer.run(filled) == 1
    assert names(session) == ["PEA Démo"]


def test_an_unusable_file_goes_back_to_the_choice_of_a_file(client: TestClient) -> None:
    for files, reason in [
        ({"file": ("a.csv", "é".encode("latin-1"))}, "UTF-8"),
        ({"file": ("a.csv", b"a;b")}, "Colonnes manquantes : name, envelope_type"),
        ({"file": ("", b"")}, "Choisissez un fichier"),
    ]:
        answer = client.post("/import/envelopes/preview", files=files)
        assert answer.status_code == 422
        assert reason in unescape(answer.text) and 'type="file"' in answer.text
