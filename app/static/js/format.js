/* What the script shares with the server: the texts, the formats of numbers, amounts and
   dates, and the reading of typed numbers, in the Interface language. Same rules as
   app/formatting.py, app/i18n.py and parse_decimal (tests/test_script_formats.py). */
(function () {
  "use strict";

  const CURRENCY_SYMBOLS = { EUR: "€", USD: "$", GBP: "£", JPY: "¥" };
  // English: a comma only between thousands, "1,234.56".
  const GROUPED = /^[+-]?[1-9]\d{0,2}(,\d{3})+(\.\d*)?$/;

  // `language`: "fr" or "en". `texts`: the translations, keyed by the French text.
  function create(language, texts) {
    const isEnglish = language === "en";
    const locale = isEnglish ? "en-GB" : "fr-FR";
    const number = (options) => new Intl.NumberFormat(locale, options);
    const twoDecimals = number({ minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const space = isEnglish ? "" : "\u00a0"; // before "%"

    function t(text, values) {
      const found = Object.prototype.hasOwnProperty.call(texts, text) ? texts[text] : text.split("##")[0];
      if (!values) return found;
      return found.replace(/\{(\w+)\}/g, (placeholder, name) =>
        name in values ? String(values[name]) : placeholder
      );
    }

    // Marks a text translated elsewhere, for the list of the texts to translate.
    const N_ = (text) => text;

    const rounded = (value, decimals) => Math.round(value * 10 ** decimals) / 10 ** decimals || 0;
    const signOf = (value, signed) => (value < 0 ? "\u2212" : signed && value > 0 ? "+" : "");

    // "1 234,56 €", "500,00 $", "−5,00 €" or "€1,234.56", "CHF 12.00", "−€5.00".
    function formatMoney(value, currency, signed) {
      const amount = rounded(value, 2);
      const sign = signOf(amount, signed);
      const digits = twoDecimals.format(Math.abs(amount));
      const symbol = CURRENCY_SYMBOLS[currency];
      if (!isEnglish) return sign + digits + "\u00a0" + (symbol || currency);
      return sign + (symbol || currency + "\u00a0") + digits;
    }

    const formatSignedMoney = (value) => formatMoney(value, "EUR", true);

    function formatPercent(ratio, signed) {
      const percent = rounded(ratio * 100, 2);
      return signOf(percent, signed) + twoDecimals.format(Math.abs(percent)) + space + "%";
    }

    const formatSignedPercent = (ratio) => formatPercent(ratio, true);

    // Days are UTC timestamps.
    const dayFormat = (options) => new Intl.DateTimeFormat(locale, { timeZone: "UTC", ...options });
    const longDay = dayFormat({ day: "2-digit", month: "2-digit", year: "numeric" });
    const formatDate = (time) => longDay.format(time);

    // The ticks of an axis, without their useless decimals: "1 000 €" or "€1,000".
    function axisMoney(value, decimals) {
      const digits = number({ maximumFractionDigits: decimals }).format(Math.abs(value));
      const sign = value < 0 ? "-" : "";
      return isEnglish ? sign + "€" + digits : sign + digits + "\u00a0€";
    }

    const axisPercent = (value, decimals) =>
      number({ maximumFractionDigits: decimals }).format(value) + space + "%";

    // "1 234,56" or "1,234.56" -> 1234.56. Null for an empty or refused text: in English,
    // "1,5" is never read as 15 nor as 1.5.
    function parseNumber(text) {
      let cleaned = String(text).replace(/\s/g, "");
      if (!isEnglish) cleaned = cleaned.replace(/,/g, ".");
      else if (cleaned.includes(",")) {
        if (!GROUPED.test(cleaned)) return null;
        cleaned = cleaned.replace(/,/g, "");
      }
      if (!/^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/.test(cleaned)) return null;
      const value = Number(cleaned);
      return Number.isFinite(value) ? value : null;
    }

    // The value of a form field: no grouping, no trailing zeros.
    function formatInputNumber(value) {
      const text = value.toFixed(8).replace(/\.?0+$/, "");
      return isEnglish ? text : text.replace(".", ",");
    }

    return {
      language, locale, t, N_, formatMoney, formatSignedMoney, formatPercent,
      formatSignedPercent, formatDate, dayFormat, axisMoney, axisPercent, parseNumber,
      formatInputNumber,
    };
  }

  if (typeof module !== "undefined") {
    module.exports = create;
  } else {
    const texts = JSON.parse(document.getElementById("texts").textContent);
    window.pecule = create(document.documentElement.lang, texts);
  }
})();
