"""The script writes and reads numbers as the server does (static/js/format.js), in both
Interface languages. It runs in Node, only here: the app itself needs none."""

import json
import shutil
import subprocess
from datetime import UTC, date, datetime

import pytest

from app import formatting, i18n
from app.schemas import parse_decimal
from app.web import STATIC_DIR

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")

AMOUNTS = [1234.56, -5, 0, -0.004, 1234567.891, 12]
RATIOS = [0.2383, -0.0091, 0, -0.00001, 12.5]
TYPED = ["1,234", "1,234.56", "1.5", "1,5", "1 234,56", "1234.56", ".5", "-1,000", "0,500",
         "1,23", "1.234,5", "", "abc", "inf", "12,345,678"]  # fmt: skip
INPUTS = [1234.5, 400, 0.000001, 1.09]


def run(expression: str, language: str, texts: dict[str, str] | None = None) -> object:
    script = (
        f"const pecule = require({json.dumps(str(STATIC_DIR / 'js' / 'format.js'))})"
        f"({json.dumps(language)}, {json.dumps(texts or {})});"
        f"process.stdout.write(JSON.stringify({expression}));"
    )
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True)
    return json.loads(done.stdout)


def server_reads(text: str) -> float | None:
    try:
        return parse_decimal(text)
    except ValueError:
        return None


@pytest.mark.parametrize("language", i18n.LANGUAGES)
def test_the_script_writes_like_the_server(language: str) -> None:
    day = date(2024, 3, 15)
    milliseconds = int(datetime(2024, 3, 15, tzinfo=UTC).timestamp() * 1000)
    written = run(
        f"""{{
          money: {AMOUNTS}.map((v) => pecule.formatMoney(v, "EUR")),
          dollars: {AMOUNTS}.map((v) => pecule.formatMoney(v, "USD")),
          francs: {AMOUNTS}.map((v) => pecule.formatMoney(v, "CHF")),
          signed: {AMOUNTS}.map((v) => pecule.formatSignedMoney(v)),
          percent: {RATIOS}.map((v) => pecule.formatSignedPercent(v)),
          share: pecule.formatPercent(0.2383),
          date: pecule.formatDate({milliseconds}),
          inputs: {INPUTS}.map((v) => pecule.formatInputNumber(v))
        }}""",
        language,
    )
    with i18n.speaking(language):
        expected = {
            "money": [formatting.format_money(v) for v in AMOUNTS],
            "dollars": [formatting.format_money(v, "USD") for v in AMOUNTS],
            "francs": [formatting.format_money(v, "CHF") for v in AMOUNTS],
            "signed": [formatting.format_money(v, signed=True) for v in AMOUNTS],
            "percent": [formatting.format_percent(v, signed=True) for v in RATIOS],
            "share": formatting.format_percent(0.2383),
            "date": formatting.format_date(day),
            "inputs": [formatting.format_input_number(v) for v in INPUTS],
        }
    assert written == expected


@pytest.mark.parametrize("language", i18n.LANGUAGES)
def test_the_script_reads_typed_numbers_like_the_server(language: str) -> None:
    read = run(f"{json.dumps(TYPED)}.map((text) => pecule.parseNumber(text))", language)
    with i18n.speaking(language):
        assert read == [server_reads(text) for text in TYPED]


def test_the_script_translates_and_fills_in() -> None:
    texts = {"en {currency}": "in {currency}"}
    call = 'pecule.t("en {currency}", { currency: "USD" })'
    assert run(call, "en", texts) == "in USD"
    assert run(call, "fr") == "en USD"
