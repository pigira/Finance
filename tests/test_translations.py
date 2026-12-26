"""The catalogue against the texts of the app: the Python code, the templates, the script.

A missing translation is listed as a warning and does not fail: the English catalogue is
filled with the English interface.
"""

import ast
import re
import warnings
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


def test_texts_without_a_translation_are_listed():
    missing = sorted((python_texts() | template_texts() | script_texts()) - ENGLISH.keys())
    if missing:
        listed = "\n".join(f"  {text!r}" for text in missing)
        warnings.warn(f"{len(missing)} texts have no English translation:\n{listed}", stacklevel=1)


def test_no_translation_is_left_without_its_text():
    assert ENGLISH.keys() <= python_texts() | template_texts() | script_texts()
