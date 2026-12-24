/* Pécule front-end glue (no build step).

   - The theme lives in an Alpine store, is mirrored on <html data-theme> for the
     CSS, and is saved in localStorage.
   - What is selected (Tous › Compte › Actif) lives in the address: the server renders
     it. Here: clicks on a whole row, and keeping one's place across a redraw.
   - `valueChart` draws the value, the performance or the Net contributions over time,
     `allocation` the donut, both with Chart.js.
     The Period and the view of the chart are saved in localStorage.
   - `lotForm` drives the purchase form, `saleForm` the Sale form (both on top of
     `tradeForm`), `envelopeForm` the new-envelope form.
   - The menus ("⋯", "Filtrer") are native popovers, placed here.
   - Column sorting and error toasts are plain DOM code.

   This file must load before Alpine: it registers everything on "alpine:init". */
(function () {
  "use strict";

  const root = document.documentElement;

  function savePreference(key, value) {
    try {
      localStorage.setItem("pecule." + key, value);
    } catch (error) {
      /* storage unavailable (private browsing): the choice lasts until reload */
    }
  }

  function readPreference(key) {
    try {
      return localStorage.getItem("pecule." + key);
    } catch (error) {
      return null;
    }
  }

  /* ---- French number helpers ---- */

  // "1 234,56" -> 1234.56. Returns null for an empty or invalid text.
  function parseFrenchNumber(text) {
    const cleaned = String(text).replace(/[\s  ]/g, "").replace(",", ".");
    if (cleaned === "") return null;
    const value = Number(cleaned);
    return Number.isFinite(value) ? value : null;
  }

  const CURRENCY_SYMBOLS = { EUR: "€", USD: "$", GBP: "£", JPY: "¥" };
  const twoDecimals = new Intl.NumberFormat("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // Same output as the server-side `money` filter: "1 234,56 €", "500,00 $", "12,00 CHF", "−5,00 €".
  function formatMoney(value, currency) {
    const amount = twoDecimals.format(value).replace("-", "\u2212");
    return amount + "\u00a0" + (CURRENCY_SYMBOLS[currency] || currency);
  }

  // As the server does: "+12,00 €", "−12,00 €", "0,00 €".
  function formatSignedMoney(value) {
    const rounded = Math.round(value * 100) / 100;
    const sign = rounded > 0 ? "+" : rounded < 0 ? "\u2212" : "";
    return sign + formatMoney(Math.abs(rounded), "EUR");
  }

  /* ---- French date helpers (jj/mm/aaaa) ---- */

  // Keep digits only and insert the slashes while typing: "15032024" -> "15/03/2024".
  function maskDate(text) {
    const digits = String(text).replace(/\D/g, "").slice(0, 8);
    const parts = [digits.slice(0, 2), digits.slice(2, 4), digits.slice(4, 8)];
    return parts.filter((part) => part !== "").join("/");
  }

  function isoToFrenchDate(iso) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
    return match ? match[3] + "/" + match[2] + "/" + match[1] : "";
  }

  function frenchToIsoDate(text) {
    const match = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(text);
    return match ? match[3] + "-" + match[2] + "-" + match[1] : "";
  }

  function formatPercent(ratio) {
    const options = { style: "percent", minimumFractionDigits: 2, maximumFractionDigits: 2 };
    return new Intl.NumberFormat("fr-FR", options).format(ratio);
  }

  function formatSignedPercent(ratio) {
    const rounded = Math.round(ratio * 10000) / 10000;
    const sign = rounded > 0 ? "+" : rounded < 0 ? "\u2212" : "";
    return sign + formatPercent(Math.abs(rounded));
  }

  /* ---- Time axis of the value chart ---- */

  // Days are UTC timestamps here: Chart.js has no time axis without an extra library.
  const DAY = 24 * 3600 * 1000;
  const dayFormat = (options) => new Intl.DateTimeFormat("fr-FR", { timeZone: "UTC", ...options });

  // Round dates between two days, at most `count` of them, and how to write them.
  function dateTicks(start, end, count) {
    const days = Math.round((end - start) / DAY);
    if (days <= 45) {
      const step = Math.max(1, Math.ceil(days / count));
      const values = [];
      for (let day = start; day <= end; day += step * DAY) values.push(day);
      return { values, format: dayFormat({ day: "numeric", month: "short" }) };
    }
    const monthOf = (time) => new Date(time).getUTCFullYear() * 12 + new Date(time).getUTCMonth();
    const [first, last] = [monthOf(start) + 1, monthOf(end)];
    // "2026" is shorter than "janv. 26": more of them fit.
    const fits = (n) => (last - first + 1) / n <= (n >= 12 ? count * 1.5 : count);
    const step = [1, 2, 3, 6, 12, 24, 60].find(fits) || 120;
    const values = [];
    for (let month = first; month <= last; month++) {
      if (month % step === 0) values.push(Date.UTC(Math.floor(month / 12), month % 12, 1));
    }
    const options = step >= 12 ? { year: "numeric" } : { month: "short", year: "2-digit" };
    return { values, format: dayFormat(options) };
  }

  /* ---- Sorting of the positions table ---- */

  // Kept outside the DOM so that the choice survives an HTMX refresh of the table.
  const sortState = { key: "value", direction: "desc" };

  function sortValue(position, key) {
    if (key === "name") return position.dataset.name;
    if (key === "gain") {
      // One value per Period; none on a row reduced to one origin, or while loading.
      const gain = position.querySelector(".col-gain").getAttribute("data-gain-" + Alpine.store("ui").period);
      return gain === null ? -Infinity : Number(gain);
    }
    return Number(position.dataset[key]);
  }

  // Each row is one <tbody class="position"> (main row + its details).
  function sorted(positions) {
    const sign = sortState.direction === "asc" ? 1 : -1;
    return Array.from(positions).sort(function (a, b) {
      const x = sortValue(a, sortState.key);
      const y = sortValue(b, sortState.key);
      return sign * (typeof x === "string" ? x.localeCompare(y, "fr") : x - y);
    });
  }

  function applySort() {
    const focused = document.activeElement;
    const table = document.getElementById("positions-table");
    if (table) {
      sorted(table.querySelectorAll("tbody.position")).forEach((row) => table.appendChild(row));
      // Only there when the table is filtered by origin.
      const total = table.querySelector("tbody.filtered-total");
      if (total) table.appendChild(total);
      markSortedColumn(table);
    }
    // Moving a row takes the focus away from the button inside it.
    if (focused !== document.activeElement) focused.focus({ preventScroll: true });
  }

  function markSortedColumn(table) {
    table.querySelectorAll("thead th").forEach(function (header) {
      const button = header.querySelector("[data-sort]");
      if (button && button.dataset.sort === sortState.key) {
        header.setAttribute("aria-sort", sortState.direction === "asc" ? "ascending" : "descending");
      } else {
        header.removeAttribute("aria-sort");
      }
    });
  }

  document.addEventListener("click", function (event) {
    const button = event.target.closest("[data-sort]");
    if (!button) return;
    const key = button.dataset.sort;
    if (sortState.key === key) {
      sortState.direction = sortState.direction === "asc" ? "desc" : "asc";
    } else {
      sortState.key = key;
      sortState.direction = key === "name" ? "asc" : "desc";
    }
    applySort();
  });

  /* ---- Selection: Tous › Compte › Actif ---- */

  // The whole row works like its chevron, except for what already reacts to a click there
  // (menu, tooltip) and for a text being selected.
  document.addEventListener("click", function (event) {
    const row = event.target.closest("#positions-table .position-row");
    if (!row) return;
    const control = event.target.closest("button, a, .menu, [tabindex]");
    if (control && row.contains(control)) return; // not <main>, which has a tabindex too
    if (String(window.getSelection()) !== "") return;
    row.querySelector(".chevron").click();
  });

  // Every redraw replaces the whole dashboard. What was clicked must stay under the
  // pointer, although the rows above it may collapse, and the Envelope bar must stay
  // scrolled where it was.
  let place = null;

  function rememberPlace(event) {
    const bar = document.getElementById("envelope-bar");
    const clicked = event.detail.requestConfig ? event.detail.requestConfig.elt : null;
    const inside = clicked && clicked.id && clicked.closest("#portfolio-content");
    place = {
      barScroll: bar ? bar.scrollLeft : 0,
      id: inside ? clicked.id : null,
      top: inside ? clicked.getBoundingClientRect().top : 0,
    };
  }

  function restorePlace() {
    if (!place) return;
    const { barScroll, id, top } = place;
    place = null;
    const bar = document.getElementById("envelope-bar");
    if (bar) bar.scrollLeft = barScroll;
    if (!id) return;
    // Once Alpine has shown again what was expanded, and before the browser paints.
    requestAnimationFrame(function () {
      const clicked = document.getElementById(id);
      if (clicked && clicked.offsetParent) {
        window.scrollBy({ top: clicked.getBoundingClientRect().top - top, behavior: "instant" });
      } else if (!clicked && bar && document.activeElement === document.body) {
        // A level of the breadcrumb is gone once chosen: the focus goes to the bar.
        bar.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
      }
    });
  }

  document.addEventListener("htmx:beforeSwap", rememberPlace);

  // The button whose selection was asked for and not answered yet.
  let pending = null;
  const selects = (element) => element.hasAttribute("hx-replace-url");

  document.addEventListener("htmx:beforeRequest", function (event) {
    if (selects(event.detail.elt)) pending = event.detail.elt;
  });
  document.addEventListener("htmx:afterRequest", function (event) {
    if (event.detail.requestConfig.elt === pending) pending = null;
  });

  // A refresh takes seconds. If something else was selected meanwhile, its answer is about
  // the wrong selection: drop it and ask for the right one, whose prices are now up to
  // date. Swapping it would also detach the target of a selection still on its way.
  document.addEventListener("htmx:oobBeforeSwap", function (event) {
    const current = event.detail.target;
    if (current.id !== "portfolio-content") return;
    const incoming = event.detail.fragment.querySelector("#portfolio-content");
    if (!pending && incoming.dataset.url === current.dataset.url) {
      rememberPlace(event);
      return;
    }
    event.detail.shouldSwap = false;
    if (pending) htmx.trigger(pending, "click");
    else htmx.trigger("#redraw", "redraw");
  });

  // A redrawn table arrives sorted by value: put the user's order back.
  ["htmx:afterSwap", "htmx:oobAfterSwap"].forEach(function (name) {
    document.addEventListener(name, function (event) {
      const source = event.detail.requestConfig ? event.detail.requestConfig.elt : null;
      if (source && source.id !== "redraw" && selects(source)) Alpine.store("ui").pricedRow = null;
      applySort();
      restorePlace();
    });
  });

  /* ---- Menus ("⋯", "Filtrer") ---- */

  // A menu is placed under its button, or above it when there is no room below. It starts
  // at the left edge of the button, or ends at its right edge when there is no room beside.
  // "toggle" does not bubble: listen while it goes down.
  document.addEventListener("toggle", function (event) {
    const menu = event.target;
    if (!menu.matches(".menu") || event.newState !== "open") return;
    const button = document.querySelector('[popovertarget="' + menu.id + '"]').getBoundingClientRect();
    const fitsBelow = button.bottom + menu.offsetHeight + 8 <= window.innerHeight;
    const top = fitsBelow ? button.bottom + 4 : button.top - menu.offsetHeight - 4;
    const fitsBeside = button.left + menu.offsetWidth + 8 <= root.clientWidth;
    const left = fitsBeside ? button.left : button.right - menu.offsetWidth;
    menu.style.top = window.scrollY + top + "px";
    menu.style.left = Math.max(8, left) + "px";
  }, true);

  /* ---- Error toast for failed HTMX requests ---- */

  let toastTimer = null;

  function showToast(message) {
    const toast = document.getElementById("toast");
    if (!toast) return;
    toast.textContent = message;
    toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.hidden = true; }, 6000);
  }

  document.addEventListener("htmx:responseError", function () {
    showToast("Le serveur a renvoyé une erreur. Réessayez dans un instant.");
  });
  document.addEventListener("htmx:sendError", function () {
    showToast("Serveur injoignable. Vérifiez que l'application est toujours lancée.");
  });

  /* ---- Alpine store and components ---- */

  const PERIODS = ["1w", "1m", "3m", "ytd", "1y", "5y", "all"]; // see calc.period_starts
  const savedPeriod = readPreference("period");
  const CHART_VIEWS = ["value", "performance", "contributions"];
  const savedChartView = readPreference("chart-view");

  document.addEventListener("alpine:init", function () {
    Alpine.store("ui", {
      theme: root.dataset.theme || "dark",
      // What is expanded ("more-figures"). In memory only: it survives a redraw of the
      // dashboard, not a page load.
      opened: {},
      // The row opened by "Modifier le prix actuel" (Asset id), until the next selection.
      // Otherwise, the expanded row is the selected one, as rendered by the server.
      pricedRow: null,
      // Period of the chart and of every Period gain.
      period: PERIODS.includes(savedPeriod) ? savedPeriod : "ytd",

      choosePeriod(code) {
        this.period = code;
        savePreference("period", code);
        if (sortState.key === "gain") applySort();
      },

      // What the chart shows, one of CHART_VIEWS.
      chartView: CHART_VIEWS.includes(savedChartView) ? savedChartView : "value",

      chooseChartView(code) {
        this.chartView = code;
        savePreference("chart-view", code);
      },

      toggleTheme() {
        this.theme = this.theme === "dark" ? "light" : "dark";
        root.dataset.theme = this.theme;
        savePreference("theme", this.theme);
        // The charts read their colours from CSS variables: they must redraw.
        document.dispatchEvent(new CustomEvent("pecule:theme-changed"));
      },

      isOpen(key) {
        return this.opened[key] === true;
      },

      toggle(key) {
        this.opened[key] = !this.isOpen(key);
      },
    });

    Alpine.data("valueChart", function () {
      // Not reactive, for the same reason as in `allocation` below.
      let chart = null;
      let data = null;
      let onThemeChanged = null;
      const TABLE_ROWS = 12;

      // A vertical line under the pointer: one reads a date, not a line.
      const crosshair = {
        id: "crosshair",
        afterDatasetsDraw(target) {
          const active = target.tooltip ? target.tooltip.getActiveElements() : [];
          if (active.length === 0) return;
          const { ctx, chartArea } = target;
          ctx.save();
          ctx.strokeStyle = getComputedStyle(root).getPropertyValue("--border-strong").trim();
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(active[0].element.x, chartArea.top);
          ctx.lineTo(active[0].element.x, chartArea.bottom);
          ctx.stroke();
          ctx.restore();
        },
      };

      return {
        canDraw: typeof Chart !== "undefined", // false: CDN unreachable, the table remains
        summary: "",
        isEstimated: false,
        hasNoPerformance: false,
        rows: [], // the text equivalent: some points of the Period

        init() {
          if (!this.$refs.data) return; // the history is still loading
          data = JSON.parse(this.$refs.data.textContent);
          data.points = data.points.map(([day, value, contributions]) => ({
            time: Date.parse(day), value, contributions,
          }));
          onThemeChanged = () => this.draw();
          document.addEventListener("pecule:theme-changed", onThemeChanged);
          this.$watch("$store.ui.period", () => this.show());
          this.$watch("$store.ui.chartView", () => this.show());
          this.show();
        },

        // Called by Alpine when HTMX replaces the section.
        destroy() {
          document.removeEventListener("pecule:theme-changed", onThemeChanged);
          if (chart) chart.destroy();
          chart = null;
        },

        // The points of the Period, with what was gained since its start.
        get points() {
          const period = this.$store.ui.period;
          const start = Date.parse(data.periods[period]);
          const inside = data.points.filter((point) => point.time >= start);
          const points = inside.map((point, index) => {
            const [periodGain, performance] = data.gains[period][index];
            return { ...point, periodGain, performance };
          });
          // The Period starts the day before the first purchase, from zero: that evening, the
          // purchase and its fees already count. "Valeur" starts with what was bought.
          if (inside[0].time > start && this.view !== "value") {
            points.unshift({ time: start, value: 0, contributions: 0, periodGain: 0, performance: 0 });
          }
          return points;
        },

        get view() {
          return this.$store.ui.chartView;
        },

        show() {
          const { points, view } = this;
          const [first, last] = [points[0], points[points.length - 1]];
          const paidIn = (point) => formatSignedMoney(point.contributions - first.contributions);
          const long = dayFormat({ day: "2-digit", month: "2-digit", year: "numeric" });
          this.isEstimated = data.estimatedUntil !== null && Date.parse(data.estimatedUntil) > first.time;
          const ratio = (value) => (value === null ? "—" : formatSignedPercent(value));
          this.hasNoPerformance =
            view === "performance" && points.every((point) => point.performance === null);
          const span = "Du " + long.format(first.time) + " au " + long.format(last.time);
          if (view === "performance") {
            this.summary =
              span + " : performance de " + ratio(last.performance) + ", soit un gain de " +
              formatSignedMoney(last.periodGain) + ". Le détail figure sous le graphique.";
          } else if (view === "contributions") {
            this.summary =
              span + " : versements de " + formatMoney(first.contributions, "EUR") + " à " +
              formatMoney(last.contributions, "EUR") + ", soit " + paidIn(last) +
              ". Le détail figure sous le graphique.";
          } else {
            this.summary =
              span + " : valeur de " + formatMoney(first.value, "EUR") + " à " +
              formatMoney(last.value, "EUR") + ", versements de " +
              formatMoney(first.contributions, "EUR") + " à " +
              formatMoney(last.contributions, "EUR") + ". Le détail figure sous le graphique.";
          }

          // Evenly spread in time: the points themselves are closer together lately.
          const chosen = new Set();
          for (let n = 0; n < TABLE_ROWS; n++) {
            const time = first.time + ((last.time - first.time) * n) / (TABLE_ROWS - 1);
            chosen.add(points.filter((point) => point.time <= time).pop() || first);
          }
          chosen.add(last);
          this.rows = Array.from(chosen, (point) => ({
            date: long.format(point.time),
            value: formatMoney(point.value, "EUR"),
            contributions: formatMoney(point.contributions, "EUR"),
            paidIn: paidIn(point),
            gain: formatSignedMoney(point.value - point.contributions),
            periodGain: formatSignedMoney(point.periodGain),
            performance: ratio(point.performance),
          }));
          this.draw();
        },

        draw() {
          if (!this.canDraw) return;
          const { points, view } = this;
          const showsPerformance = view === "performance";
          const styles = getComputedStyle(root);
          const color = (name) => styles.getPropertyValue(name).trim();
          const [start, end] = [points[0].time, points[points.length - 1].time];
          const alone = points.length === 1; // bought today: a line would be invisible
          const plotted = points.flatMap((point) => ({
            value: [point.value, point.contributions],
            performance: [(point.performance || 0) * 100],
            contributions: [point.contributions],
          })[view]);
          const isNarrowRange = Math.max(...plotted) - Math.min(...plotted) < (showsPerformance ? 4 : 10);
          const axisFormat = new Intl.NumberFormat("fr-FR", { maximumFractionDigits: isNarrowRange ? 2 : 0 });
          let ticks = null;

          const line = (label, key, name) => ({
            label,
            data: points.map((point) => ({ x: point.time, y: point[key] })),
            borderColor: color(name),
            backgroundColor: color(name),
            borderWidth: 2,
            borderJoinStyle: "round",
            pointRadius: alone ? 4 : 0,
            pointHoverRadius: 4,
            pointHoverBorderColor: color("--surface"),
            pointHoverBorderWidth: 2,
          });
          const wash = color("--series-1") + "1a"; // 10 % opaque: the gain
          let lines;
          if (showsPerformance) {
            const performance = line("Performance", "performance", "--series-1");
            performance.fill = { target: { value: 0 }, above: wash, below: wash };
            lines = [performance];
          } else if (view === "contributions") {
            lines = [line("Versements", "contributions", "--series-2")]; // its colour in "Valeur"
          } else {
            const value = line("Valeur", "value", "--series-1");
            value.fill = { target: 1, above: wash, below: wash };
            lines = [value, line("Versements", "contributions", "--series-2")];
          }

          if (chart) chart.destroy();
          chart = new Chart(this.$refs.canvas, {
            type: "line",
            data: { datasets: lines },
            plugins: [crosshair],
            options: {
              responsive: true,
              maintainAspectRatio: false,
              animation: false,
              interaction: { mode: "index", intersect: false },
              scales: {
                x: {
                  type: "linear",
                  min: alone ? start - DAY : start,
                  max: alone ? end + DAY : end,
                  grid: { display: false },
                  border: { color: color("--border-strong") },
                  afterBuildTicks: (axis) => {
                    ticks = dateTicks(start, end, Math.max(2, Math.floor(axis.chart.width / 95)));
                    axis.ticks = ticks.values.map((time) => ({ value: time }));
                  },
                  ticks: {
                    color: color("--muted"),
                    autoSkip: false,
                    maxRotation: 0,
                    callback: (time) => ticks.format.format(time),
                  },
                },
                y: {
                  grace: "8%",
                  // Zero stands out: a performance starts there, and contributions can be negative.
                  grid: {
                    color: (grid) =>
                      color(view !== "value" && grid.tick.value === 0 ? "--border-strong" : "--border"),
                  },
                  border: { display: false },
                  ticks: {
                    color: color("--muted"),
                    maxTicksLimit: 6,
                    callback: (tick) =>
                      showsPerformance
                        ? axisFormat.format(tick * 100) + "\u00a0%"
                        : axisFormat.format(tick) + "\u00a0€",
                  },
                },
              },
              plugins: {
                legend: { display: false }, // in HTML, under the chart
                tooltip: {
                  backgroundColor: color("--surface-raised"),
                  borderColor: color("--border-strong"),
                  borderWidth: 1,
                  titleColor: color("--text-2"),
                  bodyColor: color("--text"),
                  footerColor: color("--text"),
                  padding: 10,
                  boxWidth: 12,
                  boxHeight: 2,
                  boxPadding: 6,
                  callbacks: {
                    title: (items) =>
                      dayFormat({ day: "numeric", month: "long", year: "numeric" }).format(items[0].parsed.x),
                    label: (item) =>
                      (showsPerformance ? formatSignedPercent(item.parsed.y) : formatMoney(item.parsed.y, "EUR")) +
                      "  " + item.dataset.label,
                    footer: (items) => {
                      const point = points[items[0].dataIndex];
                      return {
                        value: formatSignedMoney(point.value - point.contributions) + "  Gain total",
                        performance: formatSignedMoney(point.periodGain) + "  Gain de la période",
                        contributions:
                          formatSignedMoney(point.contributions - points[0].contributions) +
                          "  Depuis le début de la période",
                      }[view];
                    },
                  },
                },
              },
            },
          });
        },
      };
    });

    Alpine.data("allocation", function () {
      // Deliberately not part of the reactive data below: Alpine wraps its
      // data in proxies, and a proxied Chart.js instance misbehaves.
      let chart = null;
      let allSlices = {};
      let onThemeChanged = null;

      return {
        tab: "asset",

        init() {
          allSlices = JSON.parse(this.$refs.data.textContent);
          onThemeChanged = () => this.draw();
          document.addEventListener("pecule:theme-changed", onThemeChanged);
          this.draw();
        },

        // Called by Alpine when HTMX replaces the dashboard.
        destroy() {
          document.removeEventListener("pecule:theme-changed", onThemeChanged);
          if (chart) chart.destroy();
          chart = null;
        },

        show(tab) {
          this.tab = tab;
          this.draw();
        },

        // Hovering a legend row highlights the matching slice.
        highlight(index) {
          if (!chart) return;
          chart.setActiveElements(index === null ? [] : [{ datasetIndex: 0, index: index }]);
          chart.update();
        },

        draw() {
          if (typeof Chart === "undefined") return; // CDN unreachable: the legend table remains
          const slices = allSlices[this.tab] || [];
          const styles = getComputedStyle(root);
          const color = (name) => styles.getPropertyValue(name).trim();
          const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

          if (chart) chart.destroy();
          chart = new Chart(this.$refs.canvas, {
            type: "doughnut",
            data: {
              labels: slices.map((slice) => slice.label),
              datasets: [{
                data: slices.map((slice) => slice.value_eur),
                backgroundColor: slices.map((slice) => color("--series-" + slice.color_slot)),
                // A 2px gap in the card colour separates the slices (no outline).
                borderColor: color("--surface"),
                hoverBorderColor: color("--surface"),
                borderWidth: 2,
                hoverOffset: 6,
              }],
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              cutout: "70%",
              layout: { padding: 6 },
              animation: reducedMotion ? false : { duration: 350 },
              plugins: {
                legend: { display: false }, // the HTML table next to the chart is the legend
                tooltip: {
                  backgroundColor: color("--surface-raised"),
                  borderColor: color("--border-strong"),
                  borderWidth: 1,
                  titleColor: color("--text"),
                  bodyColor: color("--text-2"),
                  padding: 10,
                  boxWidth: 10,
                  boxHeight: 10,
                  boxPadding: 4,
                  callbacks: {
                    // The value leads, the name follows.
                    title: (items) => {
                      const slice = slices[items[0].dataIndex];
                      return formatMoney(slice.value_eur, "EUR") + " · " + formatPercent(slice.share);
                    },
                    label: (item) => item.label,
                  },
                },
              },
            },
          });
        },
      };
    });

    // Quoted units that are a hundredth of a currency -> that currency.
    const MINOR_UNITS = { GBX: "GBP", GBp: "GBP", ZAc: "ZAR", ILA: "ILS" };

    // A new envelope: picking a type fills in the exit tax it suggests.
    // `defaults` maps each type to its form values (see routers/settings.py).
    Alpine.data("envelopeForm", function (defaults) {
      return {
        applyDefaults(envelopeType) {
          Object.entries(defaults[envelopeType]).forEach(function ([name, value]) {
            const field = document.getElementById(name);
            if (field && name !== "envelope_type") field.value = value;
          });
        },
      };
    });

    // What the purchase form and the Sale form have in common: date, quantity, price,
    // fees and FX rate. `own` adds the rest; it must provide `priceCurrency` (currency of
    // the price and the fees) and `feeSchedule` (of the envelope, undefined if unknown).
    function tradeForm(initial, own) {
      const shared = {
        tradeDate: initial.tradeDate,
        quantity: initial.quantity,
        unitPrice: initial.unitPrice,
        fees: initial.fees,
        fxRate: initial.fxRate,
        fxSource: initial.fxSource,
        feesTyped: initial.feesTyped,
        feesSuggested: false,
        feesMinimumSkipped: false, // the € minimum could not be converted: no rate yet

        watchTrade() {
          // A new date gets a new reference rate, unless the user typed their own.
          this.$watch("tradeDate", () => {
            const dateIsComplete = frenchToIsoDate(this.tradeDate) !== "";
            const typedByUser = this.fxSource === "manual" && String(this.fxRate).trim() !== "";
            if (this.isForeign && dateIsComplete && !typedByUser) this.reloadFxRate();
          });
          ["quantity", "unitPrice", "fxRate", "priceCurrency", "feeSchedule"].forEach((name) => {
            this.$watch(name, () => this.suggestFees());
          });
          // A form shown again after an error: restores what goes with a suggestion.
          this.suggestFees();
        },

        // Fees suggested from the envelope's schedule, until the user types some or clears
        // the field (the hidden field fees_typed tells the server which it was):
        // max(order fee % x amount, minimum) + entry fee % x amount, in the asset currency
        // (the order fee is the same formula as calc.estimate_costs). The minimum is in
        // EUR: converted with the rate of the form (units per 1 EUR), skipped without one.
        suggestFees() {
          if (this.feesTyped) return;
          const schedule = this.feeSchedule;
          const quantity = parseFrenchNumber(this.quantity);
          const unitPrice = parseFrenchNumber(this.unitPrice);
          if (!schedule || quantity === null || unitPrice === null) {
            if (this.feesSuggested) this.fees = ""; // the suggestion no longer applies
            this.feesSuggested = false;
            return;
          }

          const amount = quantity * unitPrice;
          let minimum = schedule.orderMinEur;
          this.feesMinimumSkipped = false;
          if (this.isForeign && minimum > 0) {
            const rate = parseFrenchNumber(this.fxRate);
            this.feesMinimumSkipped = rate === null || rate <= 0;
            minimum = this.feesMinimumSkipped ? 0 : minimum * rate;
          }
          const fee =
            Math.max((schedule.orderPct / 100) * amount, minimum) + (schedule.entryPct / 100) * amount;
          this.fees = fee > 0 ? fee.toFixed(2).replace(".", ",") : "";
          this.feesSuggested = fee > 0;
        },

        get isForeign() {
          return /^[A-Z]{3}$/.test(this.priceCurrency) && this.priceCurrency !== "EUR";
        },

        // Ask the server for the reference rate of (currency, date).
        // $nextTick: let Alpine write the new values into the inputs first,
        // because HTMX reads them from the DOM.
        reloadFxRate() {
          this.$nextTick(() => htmx.trigger("#fx-slot", "fx-refresh"));
        },

        // Open the browser's own date picker, positioned on the hidden date input.
        openCalendar() {
          const calendar = this.$refs.calendar;
          calendar.value = frenchToIsoDate(this.tradeDate);
          if (typeof calendar.showPicker === "function") calendar.showPicker();
        },

        maskDate: maskDate,
        isoToFrenchDate: isoToFrenchDate,
      };
      // Not a spread: it would replace each getter by its current value.
      return Object.defineProperties(shared, Object.getOwnPropertyDescriptors(own));
    }

    // `openQuantities`: the Open quantity of the Position from each date on which it
    // changed, oldest first (see routers/sales.py).
    Alpine.data("saleForm", function (initial) {
      return tradeForm(initial, {
        priceCurrency: initial.priceCurrency,
        feeSchedule: initial.feeSchedule,

        init() {
          this.watchTrade();
        },

        // { quantity, label } at the date of the Sale, null while the date is incomplete.
        get openQuantity() {
          const day = frenchToIsoDate(this.tradeDate);
          if (day === "") return null;
          const known = initial.openQuantities.filter((step) => step.from <= day);
          return known.length > 0 ? known[known.length - 1] : { quantity: "0", label: "0" };
        },
      });
    });

    Alpine.data("lotForm", function (initial) {
      return tradeForm(initial, {
        isin: initial.isin,
        name: initial.name,
        assetType: initial.assetType,
        ticker: initial.ticker,
        exchange: initial.exchange,
        currency: initial.currency,
        manualPrice: initial.manualPrice,
        ongoingCharges: initial.ongoingCharges,
        origin: initial.origin,
        marketPrice: initial.marketPrice,
        esppDiscount: initial.esppDiscount,
        marketPriceTyped: initial.marketPriceTyped,
        marketPriceSuggested: false,
        knownAssets: initial.knownAssets,
        envelopeId: initial.envelopeId,

        init() {
          // A rate belongs to one currency: always fetch a new one when it changes.
          this.$watch("currency", () => {
            if (this.isForeign) this.reloadFxRate();
          });
          this.watchTrade();
          ["origin", "unitPrice", "esppDiscount"].forEach((name) => {
            this.$watch(name, () => this.suggestMarketPrice());
          });
          this.suggestMarketPrice();
        },

        // Market price of an ESPP purchase from the price paid and the plan's discount,
        // until the user types one: 360 paid with 10 % off -> 360 / 0.90 = 400.
        suggestMarketPrice() {
          if (this.marketPriceTyped) return;
          const paid = parseFrenchNumber(this.unitPrice);
          const discount = parseFrenchNumber(this.esppDiscount);
          const applies =
            this.origin === "espp" && paid > 0 && discount !== null && discount >= 0 && discount < 100;
          // Number() drops the trailing zeros: "400.0000" -> 400.
          const price = applies ? Number((paid / (1 - discount / 100)).toFixed(4)) : null;
          this.marketPrice = applies ? String(price).replace(".", ",") : "";
          this.marketPriceSuggested = applies;
        },

        // Assets already known for the ISIN being typed (same ISIN, any exchange).
        get matchingAssets() {
          const isin = this.isin.replace(/\s/g, "").toUpperCase();
          return this.knownAssets.filter((asset) => asset.isin === isin);
        },

        get isMinorUnit() {
          const code = this.currency.trim();
          return code in MINOR_UNITS || code.toUpperCase() in MINOR_UNITS;
        },

        // Currency in which the unit price and the fees are typed (GBP for a GBX listing).
        get priceCurrency() {
          const code = this.currency.trim();
          return MINOR_UNITS[code] || MINOR_UNITS[code.toUpperCase()] || code.toUpperCase();
        },

        get feeSchedule() {
          return initial.envelopeFees[this.envelopeId];
        },

        // quantity x unit price + fees, or null while the form is incomplete.
        get costLocal() {
          const quantity = parseFrenchNumber(this.quantity);
          const unitPrice = parseFrenchNumber(this.unitPrice);
          if (quantity === null || unitPrice === null) return null;
          return quantity * unitPrice + (parseFrenchNumber(this.fees) || 0);
        },

        // The rate is "foreign units per 1 EUR": converting to EUR divides by it.
        get costEur() {
          const rate = parseFrenchNumber(this.fxRate);
          if (this.costLocal === null || rate === null || rate <= 0) return null;
          return this.costLocal / rate;
        },

        // Called by the buttons of partials/listing_candidates.html.
        pickListing(listing) {
          this.ticker = listing.ticker;
          this.exchange = listing.exchange;
          this.assetType = listing.asset_type;
          this.manualPrice = false;
          if (listing.name) this.name = listing.name;
          if (listing.currency) this.currency = listing.currency;
        },

        // Reuse an asset that is already in the portfolio.
        pickAsset(asset) {
          this.name = asset.name;
          this.assetType = asset.asset_type;
          this.ticker = asset.ticker;
          this.exchange = asset.exchange;
          this.currency = asset.currency;
          this.manualPrice = asset.manual_price === "on";
          this.ongoingCharges = asset.ongoing_charges_pct;
          this.esppDiscount = asset.espp_discount_pct;
        },

        formatMoney: formatMoney,
      });
    });
  });
})();
