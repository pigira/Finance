# Translations live in one home-made catalogue, keyed by the French text

The interface speaks French or English (British). The French text stays where it is used, in the templates, the Python code and the script, and is itself the key of its translation. One file holds every English text. A test fails as soon as a text has no translation, so a page can never be half translated. This keeps the app without a build step and without a new dependency, and the templates stay readable.

## Considered options

- **gettext with Babel.** The standard tool, with plural rules and editors for translators. But it adds a dependency and a compilation step, for one developer and two languages.
- **Identifiers (`settings.title`) with one file per language.** Correcting a French text would not touch its key, but the templates would no longer say what the page shows.

## Consequences

- Changing a French text changes its key: the English entry has to follow, and the test says so.
- The same French text has one translation. Where two are needed, the French texts must differ or the key must say which one is meant.
- A text with a variable part is translated as a whole sentence with placeholders, never glued from pieces, because word order differs.
- A message kept in memory (a failed price refresh) is translated when it is shown, not when it is recorded.
- What the user typed or imported, the CSV files, the addresses and the legal names of the Envelope types are never translated.
