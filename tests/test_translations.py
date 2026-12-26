"""The catalogue against the texts of the app: the Python code, the templates, the script.
A page can never be half translated: a missing translation fails."""

import ast
import re
import string
from pathlib import Path

from jinja2 import Environment, nodes

from app.translations import ENGLISH

APP = Path(__file__).resolve().parent.parent / "app"

# `t("…")`, `N_('…')` in a script, or in an Alpine attribute as `pecule.t('…')`.
SCRIPT_CALL = r"""(?:t|N_)\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')"""


def python_texts() -> set[str]:
    texts = set()
    for path in APP.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", None))
            if name in ("t", "N_", "Message"):
                arguments = node.args[:1]
            elif name == "tn":
                arguments = node.args[1:3] + [k.value for k in node.keywords if k.arg == "zero"]
            else:
                continue
            texts |= {a.value for a in arguments if isinstance(getattr(a, "value", None), str)}
    return texts


def template_texts() -> set[str]:
    texts = set()
    for path in (APP / "templates").rglob("*.html"):
        source = path.read_text(encoding="utf-8")
        for call in Environment().parse(source).find_all(nodes.Call):
            name = getattr(call.node, "name", None)
            if name in ("t", "N_"):
                arguments = call.args[:1]
            elif name == "tn":
                arguments = call.args[1:3] + [k.value for k in call.kwargs if k.key == "zero"]
            else:
                continue
            texts |= {a.value for a in arguments if isinstance(a, nodes.Const)}
        texts |= script_calls(r"pecule\." + SCRIPT_CALL, source)
    return texts


def script_texts() -> set[str]:
    source = (APP / "static" / "js" / "app.js").read_text(encoding="utf-8")
    return script_calls(r"(?<![\w.])" + SCRIPT_CALL, source)


def script_calls(pattern: str, source: str) -> set[str]:
    return {ast.literal_eval(quoted) for quoted in re.findall(pattern, source)}


def test_the_texts_are_found_in_the_three_places():
    assert "Nombre invalide" in python_texts()
    assert "Portefeuille" in template_texts()
    assert "perte" in template_texts()  # chosen by a lookup: marked with N_
    assert "Gain de la période" in script_texts()


def test_every_text_has_a_translation():
    assert sorted((python_texts() | template_texts() | script_texts()) - ENGLISH.keys()) == []


def test_no_translation_is_left_without_its_text():
    assert ENGLISH.keys() <= python_texts() | template_texts() | script_texts()


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name is not None}


def test_a_translation_keeps_the_placeholders_and_the_tags():
    for french, english in ENGLISH.items():
        assert placeholders(french) == placeholders(english), french
        for tags in (r"</?\w+>", r"<code>.*?</code>"):
            assert sorted(re.findall(tags, french)) == sorted(re.findall(tags, english)), french
        assert '"' not in english, french  # it would close the attribute it is written in


# ---- texts written without t() ---------------------------------------------------

ACCENT = re.compile("[à-öø-ÿœÀ-ÖØ-ßŒ«»]")


def test_no_french_is_written_outside_the_catalogue_in_the_templates():
    found = set()
    for path in (APP / "templates").rglob("*.html"):
        tree = Environment().parse(path.read_text(encoding="utf-8"))
        texts = template_texts()
        found |= {data.data.strip() for data in tree.find_all(nodes.TemplateData)
                  if ACCENT.search(re.sub(r"pecule\." + SCRIPT_CALL, "", data.data))}  # fmt: skip
        found |= {const.value for const in tree.find_all(nodes.Const)
                  if isinstance(const.value, str) and ACCENT.search(const.value)
                  and const.value not in texts}  # fmt: skip
    assert [text for text in found if "Français" not in text] == []


def test_no_french_is_written_outside_the_catalogue_in_the_code():
    # The name of the app, a letter that sorts as two, what a new database holds (the
    # user's from then on), the demo data.
    allowed = {"Pécule", "œ", "Compte par défaut", "Fonds de pension employeur (démo)"}
    found = set()
    for path in APP.rglob("*.py"):
        if path.name == "translations.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        comments = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        found |= {node.value for node in ast.walk(tree)
                  if isinstance(node, ast.Constant) and isinstance(node.value, str)
                  and id(node) not in comments and ACCENT.search(node.value)}  # fmt: skip
    assert found - python_texts() - allowed == set()


def test_no_french_is_written_outside_the_catalogue_in_the_script():
    for path in (APP / "static" / "js").glob("*.js"):
        source = path.read_text(encoding="utf-8")
        source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        source = re.sub(r"(?m)(^|\s)//.*$", "", source)
        quoted = [
            found.group()
            for found in re.finditer(
                r""""(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`""", source
            )
        ]
        french = {text[1:-1].replace("\\'", "'") for text in quoted if ACCENT.search(text)}
        assert french - script_texts() == set(), path.name
