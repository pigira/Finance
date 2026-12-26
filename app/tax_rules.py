"""The tax rules, per Tax country and per year, each with its sources (docs/adr/0003).

A year without rules has no Tax report: those of another year are never applied to it. To add
one, read its sources again, write them down in DECISIONS.md, then add it to `RULES`.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from app.i18n import N_

FRANCE = "fr"
NETHERLANDS = "nl"
TAX_COUNTRIES = {FRANCE: N_("France"), NETHERLANDS: N_("Pays-Bas")}


@dataclass(frozen=True)
class Source:
    subject: str  # what it was used for
    name: str
    url: str


@dataclass(frozen=True)
class Box:
    """Where an amount goes in the return."""

    code: str
    form: str
    label: str
    # False: its number could not be read in an official document. The report says so.
    is_confirmed: bool = True


@dataclass(frozen=True)
class TreatyRate:
    """The most a country may withhold, as a part of the gross amount. None: its treaty has a
    rule of its own, which is not applied here."""

    dividends: float | None
    interest: float | None


@dataclass(frozen=True)
class FrenchRules:
    """The flat tax ("PFU") of one year. The option for the progressive scale is not computed."""

    income_tax_rate: float
    social_rate_on_income: float  # dividends and interest
    social_rate_on_gains: float
    # By the country that starts the ISIN. A country that is not there has no treaty in force.
    treaty_rates: Mapping[str, TreatyRate]
    boxes: Mapping[str, Box]  # by the names below
    sources: tuple[Source, ...]
    # Why the two social rates differ, when they do. Knows {gains} and {income}.
    social_rates_note: str | None = None

    @property
    def rate_on_income(self) -> float:
        return self.income_tax_rate + self.social_rate_on_income


# The boxes, by the name the report gives them.
SHARE_DIVIDENDS = "share_dividends"
OTHER_DISTRIBUTIONS = "other_distributions"
INTEREST = "interest"
CREDIT_ABROAD = "credit_abroad"
CREDIT_BASE_ABROAD = "credit_base_abroad"
CREDIT_IN_FRANCE = "credit_in_france"
GAIN = "gain"
LOSS = "loss"
FOREIGN_ENVELOPES = "foreign_envelopes"
FOREIGN_INSURANCE = "foreign_insurance"

BOXES_2025 = {
    SHARE_DIVIDENDS: Box("2DC", "2042", N_("Dividendes d'actions")),
    OTHER_DISTRIBUTIONS: Box("2TS", "2042", N_("Autres revenus distribués (ETF, fonds…)")),
    INTEREST: Box("2TR", "2042", N_("Intérêts")),
    CREDIT_IN_FRANCE: Box(
        "2AB", "2042", N_("Crédit d'impôt étranger, comptes en France"), is_confirmed=False
    ),
    CREDIT_ABROAD: Box("8VL", "2042 C", N_("Crédit d'impôt étranger, comptes hors de France")),
    CREDIT_BASE_ABROAD: Box(
        "8PL", "2042 C", N_("Revenus nets ouvrant droit à ce crédit"), is_confirmed=False
    ),
    GAIN: Box("3VG", "2042 C", N_("Plus-value imposable")),
    LOSS: Box("3VH", "2042 C", N_("Moins-value de l'année, à reporter"), is_confirmed=False),
    FOREIGN_ENVELOPES: Box("8UU", "2042", N_("Comptes hors de France")),
    FOREIGN_INSURANCE: Box(
        "8TT", "2042", N_("Contrats d'assurance-vie hors de France"), is_confirmed=False
    ),
}


def _rates(table: str) -> dict[str, TreatyRate]:
    """One country per word: "US:15/15" is 15 % on dividends, 15 % on interest; "-" is a rule of
    its own."""
    rates = {}
    for word in table.split():
        code, _, pair = word.partition(":")
        dividends, interest = (None if r == "-" else float(r) / 100 for r in pair.split("/"))
        rates[code] = TreatyRate(dividends, interest)
    return rates


# Notice 2047-NOT (income of 2025), pages 5 and 6. It gives the rates on the net amount (17.6 %);
# these are the ones of the treaties, on the gross amount (15 %). "0": taxed in France only.
TREATY_RATES_2025 = _rates(
    """
    AD:15/5 AE:0/0 AL:15/10 AM:15/10 AR:15/20 AT:15/0 AU:15/10 AZ:10/10 BA:15/0 BD:-/- BE:15/15
    BG:15/0 BH:0/0 BJ:-/- BO:15/15 BR:-/- BW:12/10 BY:-/- CA:15/10 CF:25/12 CG:20/0 CH:15/0
    CI:-/15 CL:-/10 CM:15/15 CN:10/10 CO:15/10 CY:15/10 CZ:10/0 DE:15/0 DK:15/0 DZ:15/12 EC:15/-
    EE:15/10 EG:0/15 ES:15/10 ET:5/5 FI:0/10 GA:15/10 GB:15/0 GE:10/0 GH:15/12.5 GN:15/10 GR:15/5
    HK:10/10 HR:15/0 HU:15/0 ID:-/- IE:0/0 IL:15/10 IN:10/- IR:20/15 IS:15/0 IT:15/10 JM:15/10
    JO:15/15 JP:10/10 KE:10/12 KG:15/10 KR:15/10 KW:0/0 KZ:10/10 LB:0/0 LT:15/10 LU:15/0 LV:15/10
    LY:10/0 MA:-/- MD:10/5 ME:15/0 MG:25/15 MK:15/0 MN:-/- MR:-/- MT:15/5 MU:-/- MX:15/- MY:0/15
    NA:15/10 NG:-/- NL:15/10 NO:15/0 NZ:15/10 OM:0/0 PA:15/5 PH:15/15 PK:15/10 PL:15/0 PT:15/-
    QA:0/0 RO:10/10 RS:15/0 RU:-/- SA:0/0 SE:15/0 SG:15/10 SI:15/5 SK:10/0 SN:15/15 SY:15/10
    TG:25/12 TH:-/0 TM:15/10 TN:-/12 TR:-/- TT:-/- TW:10/10 UA:15/10 US:15/15 UZ:8/5 VE:5/5
    VN:10/0 ZA:15/0 ZW:20/10
    """
)

_BOFIP = "https://bofip.impots.gouv.fr/bofip"

FRANCE_2025 = FrenchRules(
    income_tax_rate=0.128,
    social_rate_on_income=0.172,
    # Raised by the law of 30 December 2025: for the gains of 2025 already, but only from
    # 1 January 2026 for dividends and interest.
    social_rate_on_gains=0.186,
    treaty_rates=TREATY_RATES_2025,
    boxes=BOXES_2025,
    social_rates_note=N_(
        "Les prélèvements sociaux de 2025 sont comptés à {gains} sur les plus-values et à {income} "
        "sur les dividendes et intérêts : la hausse ne touche ces derniers qu'à partir de 2026."
    ),
    sources=(
        Source(
            N_("Taux des prélèvements sociaux"),
            "Service-Public F2329",
            "https://www.service-public.gouv.fr/particuliers/vosdroits/F2329",
        ),
        Source(
            N_("Hausse de la CSG, article 12"),
            "Loi n° 2025-1403",
            "https://www.legifrance.gouv.fr/jorf/id/JORFTEXT000053226384",
        ),
        Source(
            N_("Impôt sur les plus-values"),
            "Service-Public F21618",
            "https://www.service-public.gouv.fr/particuliers/vosdroits/F21618",
        ),
        Source(
            N_("Impôt sur les dividendes et les intérêts"),
            "Service-Public F2613",
            "https://www.service-public.gouv.fr/particuliers/vosdroits/F2613",
        ),
        Source(
            N_("Prix moyen pondéré d'acquisition"),
            "BOI-RPPM-PVBMI-20-10-20-40",
            "https://bofip.impots.gouv.fr/doctrine/BOI-RPPM-PVBMI-20-10-20-40",
        ),
        Source(
            N_("Frais d'achat"),
            "BOI-RPPM-PVBMI-20-10-20-10",
            f"{_BOFIP}/3648-PGP.html/identifiant=BOI-RPPM-PVBMI-20-10-20-10-20230525",
        ),
        Source(
            N_("Actions gratuites, options, titres étrangers"),
            "BOI-RPPM-PVBMI-20-10-20-20",
            f"{_BOFIP}/3646-PGP.html/identifiant=BOI-RPPM-PVBMI-20-10-20-20-20261026",
        ),
        Source(
            N_("Prix de vente, frais de vente et taux de change"),
            "BOI-RPPM-PVBMI-20-10-10-10",
            f"{_BOFIP}/7088-PGP.html/identifiant=BOI-RPPM-PVBMI-20-10-10-10-20191220",
        ),
        Source(
            N_("Moins-values"),
            "BOI-RPPM-PVBMI-20-10-40",
            f"{_BOFIP}/2841-PGP.html/identifiant=BOI-RPPM-PVBMI-20-10-40-20250410",
        ),
        Source(
            N_("Revenus étrangers, crédit d'impôt et cases"),
            "Notice 2047-NOT",
            "https://static.impots.gouv.fr/tdir/static/2026-03-30T16:36:08Z/aide/notices/"
            "notices2025/2047/notice2047.pdf",
        ),
        Source(
            N_("Comptes hors de France"),
            "BOI-CF-CPF-30-20",
            f"{_BOFIP}/580-PGP.html/identifiant=BOI-CF-CPF-30-20-20210526",
        ),
        Source(
            N_("Case des comptes hors de France"),
            "Service-Public A18891",
            "https://www.service-public.gouv.fr/particuliers/actualites/A18891",
        ),
    ),
)

RULES: dict[tuple[str, int], FrenchRules] = {(FRANCE, 2025): FRANCE_2025}


def rules_of(country: str, year: int) -> FrenchRules | None:
    return RULES.get((country, year))


def years_with_rules(country: str) -> list[int]:
    return sorted(year for code, year in RULES if code == country)
