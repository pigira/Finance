"""The Interface language (GLOSSARY.md): French or English.

The French text is the key of its translation (docs/adr/0004): `t("Valeur totale")`. The
language is that of the request being answered (`web.LanguageMiddleware`); outside one
(command line, background task) it is French.
"""

import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from app.translations import ENGLISH

FRENCH = "fr"
LANGUAGES = (FRENCH, "en")

_language: ContextVar[str] = ContextVar("language", default=FRENCH)


def language() -> str:
    return _language.get()


def is_english() -> bool:
    return _language.get() == "en"


@contextmanager
def speaking(code: str) -> Iterator[None]:
    """Speak `code` inside the block; an unknown one is French."""
    token = _language.set(code if code in LANGUAGES else FRENCH)
    try:
        yield
    finally:
        _language.reset(token)


def switch(code: str) -> None:
    """Change the language until the end of the current `speaking` block. An unknown code is
    ignored."""
    if code in LANGUAGES:
        _language.set(code)


def translation(text: str) -> str:
    """The text in the current language, placeholders not filled; French when it has none."""
    if is_english() and text in ENGLISH:
        return ENGLISH[text]
    # "Actions##titres" is "Actions" in French: the suffix tells two meanings apart.
    return text.partition("##")[0]


def t(text: str, /, **values: object) -> str:
    """`text`, a whole sentence in French, in the current language, with its {placeholders}
    filled from `values`."""
    found = translation(text)
    return found.format(**values) if values else found


def plural_of(count: float, one: str, many: str, zero: str | None = None) -> str:
    """Which of the sentences says `count` things. French keeps the singular for 0 and 1,
    English for 1 alone. `zero` is for the French sentences that say "0 achats"."""
    if count == 0 and zero is not None:
        return zero
    is_many = count != 1 if is_english() else count > 1
    return many if is_many else one


def tn(count: float, one: str, many: str, /, zero: str | None = None, **values: object) -> str:
    """`t` for a sentence with a count, available in it as {count}."""
    return t(plural_of(count, one, many, zero), count=count, **values)


def N_(text: str) -> str:
    """Marks a text kept in a table and translated where it is shown, so that the list of the
    texts to translate has it."""
    return text


def name_key(name: str) -> tuple[str, str]:
    """Sorts names as a reader expects, capitals and accents aside: "alpha", "Beta", "Éclair".
    French and English agree on it."""
    letters = unicodedata.normalize("NFKD", name.casefold().replace("œ", "oe"))
    return "".join(c for c in letters if not unicodedata.combining(c)), name


class Message:
    """A sentence kept in memory: translated each time it is shown, not when it is made."""

    def __init__(self, text: str, /, **values: object) -> None:
        self.text = text
        self.values = values

    def __str__(self) -> str:
        return t(self.text, **self.values)
