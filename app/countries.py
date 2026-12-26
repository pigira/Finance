"""The countries an Envelope can be held in, by ISO 3166 code. The names are translated where
they are shown."""

from app.i18n import N_, name_key, t

FRANCE = "FR"
OTHER = "ZZ"  # reserved by ISO for private use: held abroad, in none of the countries listed

COUNTRIES = {
    "DE": N_("Allemagne"),
    "AU": N_("Australie"),
    "AT": N_("Autriche"),
    "BE": N_("Belgique"),
    "BR": N_("Brésil"),
    "BG": N_("Bulgarie"),
    "CA": N_("Canada"),
    "CN": N_("Chine"),
    "CY": N_("Chypre"),
    "KR": N_("Corée du Sud"),
    "HR": N_("Croatie"),
    "DK": N_("Danemark"),
    "AE": N_("Émirats arabes unis"),
    "ES": N_("Espagne"),
    "EE": N_("Estonie"),
    "US": N_("États-Unis"),
    "FI": N_("Finlande"),
    FRANCE: N_("France"),
    "GR": N_("Grèce"),
    "HK": N_("Hong Kong"),
    "HU": N_("Hongrie"),
    "IN": N_("Inde"),
    "IE": N_("Irlande"),
    "IS": N_("Islande"),
    "IL": N_("Israël"),
    "IT": N_("Italie"),
    "JP": N_("Japon"),
    "LV": N_("Lettonie"),
    "LI": N_("Liechtenstein"),
    "LT": N_("Lituanie"),
    "LU": N_("Luxembourg"),
    "MT": N_("Malte"),
    "MA": N_("Maroc"),
    "MC": N_("Monaco"),
    "NO": N_("Norvège"),
    "NZ": N_("Nouvelle-Zélande"),
    "NL": N_("Pays-Bas"),
    "PL": N_("Pologne"),
    "PT": N_("Portugal"),
    "CZ": N_("République tchèque"),
    "RO": N_("Roumanie"),
    "GB": N_("Royaume-Uni"),
    "SG": N_("Singapour"),
    "SK": N_("Slovaquie"),
    "SI": N_("Slovénie"),
    "SE": N_("Suède"),
    "CH": N_("Suisse"),
    "TW": N_("Taïwan"),
}


def country_name(code: str) -> str:
    """The code itself when the country is not listed: that of an ISIN can be any."""
    if code == OTHER:
        return t("Autre pays")
    return t(COUNTRIES[code]) if code in COUNTRIES else code


def country_choices() -> list[tuple[str, str]]:
    """(code, name) in the order of the names, "Autre pays" last."""
    named = [(code, country_name(code)) for code in COUNTRIES]
    return [*sorted(named, key=lambda choice: name_key(choice[1])), (OTHER, country_name(OTHER))]
