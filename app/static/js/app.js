/* Pécule front-end glue (no build step).

   - The theme lives in an Alpine store, is mirrored on <html data-theme> for the
     CSS, and is saved in localStorage.
   - What is selected (Tous › Compte › Actif) lives in the address: the server renders
     it. Here: clicks on a whole row, and keeping one's place across a redraw.
   - `valueChart` draws the value, the performance or the Net contributions over time,
     `allocation` the donut, `incomeChart` the Income of each year, all with Chart.js.
     The Period and the view of the chart are saved in localStorage.
   - `lotForm` drives the purchase form, `saleForm` the Sale form (both on top of
     `tradeForm`), `envelopeForm` the new-envelope form.
   - The Private mode is saved in a cookie, which the server reads.
   - The menus ("⋯", "Filtrer") are native popovers, placed here.
   - Column sorting and error toasts are plain DOM code.
   - Texts, formats and typed numbers follow the Interface language: they come from
     format.js (`pecule`), loaded before.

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

  const {
    language, locale, t, formatMoney, formatSignedMoney, formatPercent, formatSignedPercent,
    formatDate, dayFormat, axisMoney, axisPercent, parseNumber, formatInputNumber,
  } = window.pecule;
  // For a value shown in a field with the decimals it has.
  const decimalSeparator = formatInputNumber(1.5).charAt(1);

  // A fragment is asked for in the language of this page, even if the choice changed since.
  document.addEventListener("htmx:configRequest", function (event) {
    event.detail.headers["Pecule-Language"] = language;
  });

  /* ---- Private mode ---- */

  // Saved in a cookie, not in localStorage: the server reads it and writes the pages without
  // amounts (web.py). Here: the button, and the charts, whose data holds the amounts.
  // The forms use formatMoney, which hides nothing.
  const HIDDEN = "•••";
  const isPrivate = () => root.hasAttribute("data-private");
  const isPrivateSaved = () => /(^|; )pecule_private=1(;|$)/.test(document.cookie);

  const formatAmount = (value) => (isPrivate() ? HIDDEN : formatMoney(value, "EUR"));
  const formatSignedAmount = (value) => (isPrivate() ? HIDDEN : formatSignedMoney(value));

  // Hidden, a gain keeps its direction.
  function formatGain(value) {
    if (!isPrivate()) return formatSignedMoney(value);
    const rounded = Math.round(value * 100) / 100;
    return (rounded > 0 ? "▲ " : rounded < 0 ? "▼ " : "= ") + HIDDEN;
  }

  // The pages whose amounts are written by the server: loaded again when what they show changes.
  const FIGURES = "#portfolio-content, #dividends-content, #tax-content";

  // Shows the page as saved. One with figures is loaded again, hidden meanwhile; a form has
  // none to hide, and must keep what was typed.
  function applyPrivateMode() {
    if (isPrivate() === isPrivateSaved()) return;
    const figures = document.querySelector(FIGURES);
    if (figures) {
      figures.style.visibility = "hidden";
      location.reload();
      return;
    }
    // The preview of an import answers a POST: asked for again with its choices, not reloaded.
    const preview = document.getElementById("import-preview");
    if (preview) {
      preview.style.visibility = "hidden";
      preview.action = preview.dataset.preview;
      preview.submit();
      return;
    }
    root.toggleAttribute("data-private", isPrivateSaved());
    Alpine.store("ui").isPrivate = isPrivate();
  }

  // The mode may have changed in another tab, or since this page was left ("Back" shows it
  // as it was).
  window.addEventListener("pageshow", (event) => { if (event.persisted) applyPrivateMode(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) applyPrivateMode(); });

  /* ---- Interface language ---- */

  // Chosen in Paramètres, and read by the server. "Back" may show a page as it was before: one
  // without anything typed in it is loaded again. A form keeps its language (web.py).
  window.addEventListener("pageshow", function () {
    const saved = /(?:^|; )pecule_language=(fr|en)(?:;|$)/.exec(document.cookie);
    if ((saved ? saved[1] : "fr") === language) return;
    const isSettings = document.getElementById("display") !== null;
    if (!isSettings && !document.querySelector(FIGURES)) return;
    root.style.visibility = "hidden";
    // Paramètres may be the answer to a refused deletion: reloading would send it again.
    if (isSettings) location.replace("/settings");
    else location.reload();
  });

  /* ---- Date helpers (dd/mm/yyyy in both languages) ---- */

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

  /* ---- Time axis of the value chart ---- */

  // Days are UTC timestamps here: Chart.js has no time axis without an extra library.
  const DAY = 24 * 3600 * 1000;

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
      return sign * (typeof x === "string" ? x.localeCompare(y, locale) : x - y);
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

  // Every redraw replaces the whole dashboard (or page of an Asset). What was clicked must stay under the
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
    showToast(t("Le serveur a renvoyé une erreur. Réessayez dans un instant."));
  });
  document.addEventListener("htmx:sendError", function () {
    showToast(t("Serveur injoignable. Vérifiez que l'application est toujours lancée."));
  });

  /* ---- Alpine store and components ---- */

  const PERIODS = ["1w", "1m", "3m", "ytd", "1y", "5y", "all"]; // see app/gains.py
  const savedPeriod = readPreference("period");
  const CHART_VIEWS = ["value", "performance", "contributions"];
  const savedChartView = readPreference("chart-view");

  document.addEventListener("alpine:init", function () {
    Alpine.store("ui", {
      theme: root.dataset.theme || "dark",
      // What is expanded ("more-figures", "plan-detail"). In memory only: it survives a redraw
      // of the page, not a page load.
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

      // The selection (its address) whose chart "Détailler" splits. In memory only, and
      // forgotten as soon as something else is selected: see `valueChart`.
      detailedSelection: null,

      toggleTheme() {
        this.theme = this.theme === "dark" ? "light" : "dark";
        root.dataset.theme = this.theme;
        savePreference("theme", this.theme);
        // The charts read their colours from CSS variables: they must redraw.
        document.dispatchEvent(new CustomEvent("pecule:theme-changed"));
      },

      isPrivate: isPrivate(),

      togglePrivate() {
        const age = isPrivateSaved() ? 0 : 365 * 24 * 3600;
        document.cookie = "pecule_private=1; path=/; samesite=lax; max-age=" + age;
        applyPrivateMode();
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
      const isOthers = (part) => part.color === 0; // OTHER_SLICE_COLOR in portfolio.py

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

      // The number of each part, written on its curve as in the legend: lines cross, and some
      // of their colours look alike to a colour-blind reader. It goes where there is room,
      // in the thickest place of an area, or far from the other lines. `places` gives lists of
      // possible { x, y, room, part } in pixels, one per line or area: a part whose Net
      // contributions become negative has an area on each side of zero.
      const partNumbers = ({ places, smallestRoom }, numbers, colors, ink, surface) => ({
        id: "partNumbers",
        afterDatasetsDraw(target) {
          const { ctx, chartArea } = target;
          const RADIUS = 9;
          const zones = chartArea.width > 560 ? 3 : 2;
          const width = chartArea.width / zones;
          const drawn = [];
          const isFree = (place) =>
            drawn.every((other) => Math.hypot(place.x - other.x, place.y - other.y) > 2 * RADIUS + 3);
          // Not at the very start or end of an area: the room is that of the whole number.
          const everywhere = places(target);
          const candidates = everywhere.map((list) =>
            list
              .filter((place) => place.x > chartArea.left + RADIUS && place.x < chartArea.right - RADIUS)
              .map((place) => {
                const around = list.filter((other) => Math.abs(other.x - place.x) <= RADIUS + 3);
                return { ...place, room: Math.min(...around.map((other) => other.room)) };
              })
          );
          const center = (chartArea.left + chartArea.right) / 2;
          const best = (list, score) =>
            list.reduce((a, b) => (a === null || score(b) > score(a) ? b : a), null);

          for (let zone = 0; zone < zones; zone++) {
            const middle = chartArea.left + width * (zone + 0.5);
            candidates.forEach(function (list, own) {
              const inside = list.filter(
                (place) => Math.abs(place.x - middle) <= width / 2 && place.room >= smallestRoom && isFree(place)
              );
              const place = best(inside, (p) => Math.min(p.room, 40) - (20 * Math.abs(p.x - middle)) / width);
              if (place) drawn.push({ ...place, own });
            });
          }
          // At least once each, even on a thin area; not on a second one too thin to be seen.
          candidates.forEach(function (list, own) {
            if (drawn.some((place) => place.own === own)) return;
            const highest = Math.max(0, ...everywhere[own].map((place) => place.room));
            if (highest < RADIUS && drawn.some((place) => place.part === everywhere[own][0].part)) return;
            let visible = list.filter((place) => place.room > 0);
            if (visible.length === 0) {
              // Bought a few days ago: too narrow for its number, which then overlaps the edge.
              const [left, right] = [chartArea.left + RADIUS, chartArea.right - RADIUS];
              visible = everywhere[own]
                .filter((place) => place.room > 0)
                .map((place) => ({ ...place, x: Math.min(Math.max(place.x, left), right) }));
            }
            const free = visible.filter(isFree);
            const score = (p) => Math.min(p.room, 2 * RADIUS) - (4 * Math.abs(p.x - center)) / chartArea.width;
            const place = best(free.length ? free : visible, score);
            if (place) drawn.push({ ...place, own });
          });

          ctx.save();
          ctx.font = "600 11px " + getComputedStyle(root).getPropertyValue("--font");
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          drawn.forEach(function ({ x, y, part }) {
            ctx.beginPath();
            ctx.arc(x, y, RADIUS, 0, 2 * Math.PI);
            ctx.fillStyle = surface;
            ctx.fill();
            ctx.lineWidth = 2;
            ctx.strokeStyle = colors[part];
            ctx.stroke();
            ctx.fillStyle = ink;
            ctx.fillText(numbers[part], x, y + 0.5);
          });
          ctx.restore();
        },
      });

      return {
        canDraw: typeof Chart !== "undefined", // false: CDN unreachable, the table remains
        summary: "",
        isEstimated: false,
        hasNoPerformance: false,
        rows: [], // the text equivalent: some points of the Period
        detailNote: "", // how to read the parts together
        partFigures: [], // of each part at the end of the Period, for the legend

        init() {
          const ui = this.$store.ui;
          if (ui.detailedSelection !== this.$root.dataset.selection) ui.detailedSelection = null;
          if (!this.$refs.data) return; // the history is still loading
          data = JSON.parse(this.$refs.data.textContent);
          data.points = data.points.map(([day, value, contributions, income, gain]) => ({
            time: Date.parse(day), value, contributions, income, gain,
          }));
          onThemeChanged = () => this.draw();
          document.addEventListener("pecule:theme-changed", onThemeChanged);
          this.$watch("$store.ui.period", () => this.show());
          this.$watch("$store.ui.chartView", () => this.show());
          this.$watch("$store.ui.detailedSelection", () => this.show());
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
          const startsBefore = inside[0].time > start && (this.view !== "value" || this.isDetailed);
          if (startsBefore) {
            points.unshift({
              time: start, value: 0, contributions: 0, income: 0, gain: 0, periodGain: 0, performance: 0,
            });
          }
          if (this.isDetailed) this.splitPoints(points, period, startsBefore);
          return points;
        },

        // Gives each point its `parts`: the same figures, one level down.
        splitPoints(points, period, startsBefore) {
          const offset = data.points.length - points.length;
          points.forEach(function (point, index) {
            point.parts = data.parts.map(function (part) {
              if (startsBefore && index === 0) {
                const opensPeriod = Date.parse(part.first) === data.points[0].time;
                return { value: 0, contributions: 0, performance: opensPeriod ? 0 : null };
              }
              const [value, contributions] = part.points[index + offset];
              const performance = part.performances[period][index - (startsBefore ? 1 : 0)];
              return { value, contributions, performance };
            });
          });
        },

        get view() {
          return this.$store.ui.chartView;
        },

        get isDetailed() {
          return this.$store.ui.detailedSelection === this.$root.dataset.selection && data.parts.length > 0;
        },

        toggleDetail() {
          this.$store.ui.detailedSelection = this.isDetailed ? null : this.$root.dataset.selection;
        },

        // As in the legend: "Autres" has no rank.
        numberOf(part) {
          return isOthers(data.parts[part]) ? "A" : String(part + 1);
        },

        show() {
          const { points, view } = this;
          const [first, last] = [points[0], points[points.length - 1]];
          const paidIn = (point) => formatSignedAmount(point.contributions - first.contributions);
          this.isEstimated = data.estimatedUntil !== null && Date.parse(data.estimatedUntil) > first.time;
          const ratio = (value) => (value === null ? "—" : formatSignedPercent(value));
          this.hasNoPerformance =
            view === "performance" && points.every((point) => point.performance === null);
          const dates = { from: formatDate(first.time), to: formatDate(last.time) };
          if (view === "performance") {
            this.summary = t(
              "Du {from} au {to} : performance de {performance}, soit un gain de {gain}. Le détail figure sous le graphique.",
              { ...dates, performance: ratio(last.performance), gain: formatSignedAmount(last.periodGain) }
            );
          } else if (view === "contributions") {
            this.summary = t(
              "Du {from} au {to} : versements de {first} à {last}, soit {paid}. Le détail figure sous le graphique.",
              {
                ...dates, first: formatAmount(first.contributions),
                last: formatAmount(last.contributions), paid: paidIn(last),
              }
            );
          } else {
            this.summary = t(
              "Du {from} au {to} : valeur de {firstValue} à {lastValue}, versements de {first} à {last}. Le détail figure sous le graphique.",
              {
                ...dates, firstValue: formatAmount(first.value), lastValue: formatAmount(last.value),
                first: formatAmount(first.contributions), last: formatAmount(last.contributions),
              }
            );
          }

          // A figure of the view shown, of a point or of one of its parts.
          const figure = (item) =>
            view === "performance" ? ratio(item.performance) : formatAmount(item[view]);
          this.partFigures = this.isDetailed ? last.parts.map(figure) : [];
          if (this.isDetailed) {
            const isBelowZero = points.some((point) => point.parts.some((part) => part[view] < 0));
            this.detailNote =
              view === "performance"
                ? t("Chaque courbe est rapportée à ses propres achats : les pourcentages ne s'additionnent pas.")
                : isBelowZero
                  ? t("Sous zéro : des ventes ont rapporté plus que les achats n'ont coûté. Le total est ce qui est au-dessus de zéro, moins ce qui est en dessous.")
                  : t("Les surfaces s'additionnent : leur somme est le total.");
            const named = data.parts.map((part, index) => part.label + " " + this.partFigures[index]);
            this.summary = t(
              "Du {from} au {to}, à la fin de la période : {parts} ; total {total}. Le détail figure sous le graphique.",
              { ...dates, parts: named.join(t(" ; ")), total: figure(last) }
            );
          }

          // Evenly spread in time: the points themselves are closer together lately.
          const chosen = new Set();
          for (let n = 0; n < TABLE_ROWS; n++) {
            const time = first.time + ((last.time - first.time) * n) / (TABLE_ROWS - 1);
            chosen.add(points.filter((point) => point.time <= time).pop() || first);
          }
          chosen.add(last);
          this.rows = Array.from(chosen, (point) => ({
            date: formatDate(point.time),
            value: formatAmount(point.value),
            contributions: formatAmount(point.contributions),
            paidIn: paidIn(point),
            gain: formatGain(point.gain),
            income: formatAmount(point.income),
            periodGain: formatGain(point.periodGain),
            performance: ratio(point.performance),
            parts: this.isDetailed ? point.parts.map(figure) : [],
            total: figure(point),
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
          const isDetailed = this.isDetailed;
          const plotted = isDetailed ? [] : points.flatMap((point) => ({
            value: [point.value, point.contributions],
            performance: [(point.performance || 0) * 100],
            contributions: [point.contributions],
          })[view]);
          if (isDetailed && showsPerformance) {
            points.forEach((point) =>
              [point, ...point.parts].forEach((item) => plotted.push((item.performance || 0) * 100))
            );
          } else if (isDetailed) {
            points.forEach((point) => plotted.push(0, point[view]));
          }
          const isNarrowRange = Math.max(...plotted) - Math.min(...plotted) < (showsPerformance ? 4 : 10);
          const decimals = isNarrowRange ? 2 : 0;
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
          const plugins = [crosshair];
          let lines;
          if (isDetailed) {
            const split = showsPerformance ? this.partLines(points, line) : this.partAreas(points, line);
            lines = split.datasets;
            const colors = data.parts.map((part) => color("--series-" + part.color));
            const numbers = data.parts.map((_part, index) => this.numberOf(index));
            plugins.unshift(partNumbers(split, numbers, colors, color("--text"), color("--surface")));
          } else if (showsPerformance) {
            const performance = line(t("Performance"), "performance", "--series-1");
            performance.fill = { target: { value: 0 }, above: wash, below: wash };
            lines = [performance];
          } else if (view === "contributions") {
            lines = [line(t("Versements"), "contributions", "--series-2")]; // its colour in "Valeur"
          } else {
            const value = line(t("Valeur"), "value", "--series-1");
            value.fill = { target: 1, above: wash, below: wash };
            lines = [value, line(t("Versements"), "contributions", "--series-2")];
          }

          if (chart) chart.destroy();
          chart = new Chart(this.$refs.canvas, {
            type: "line",
            data: { datasets: lines },
            plugins,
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
                  beginAtZero: isDetailed, // stacked areas are read from zero
                  // Zero stands out: a performance starts there, and contributions can be negative.
                  grid: {
                    color: (grid) =>
                      color((view !== "value" || isDetailed) && grid.tick.value === 0 ? "--border-strong" : "--border"),
                  },
                  border: { display: false },
                  ticks: {
                    display: showsPerformance || !isPrivate(),
                    color: color("--muted"),
                    maxTicksLimit: 6,
                    callback: (tick) =>
                      showsPerformance ? axisPercent(tick * 100, decimals) : axisMoney(tick, decimals),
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
                  // An area below zero is a second dataset of its part.
                  filter: (item) => !item.dataset.isBelow,
                  // The total is drawn over the parts, and read after them.
                  itemSort: isDetailed
                    ? (a, b) => (a.datasetIndex || Infinity) - (b.datasetIndex || Infinity)
                    : undefined,
                  callbacks: {
                    labelColor: (item) => {
                      const own = item.dataset.keyColor || item.dataset.borderColor;
                      return { borderColor: own, backgroundColor: own };
                    },
                    title: (items) =>
                      dayFormat({ day: "numeric", month: "long", year: "numeric" }).format(items[0].parsed.x),
                    label: (item) => {
                      // On an area, y is the top of the stack.
                      const amount = item.raw.amount === undefined ? item.raw.y : item.raw.amount;
                      const room = item.chart.width < 560 ? 20 : 60;
                      const name = item.dataset.label;
                      return (
                        (showsPerformance ? formatSignedPercent(amount) : formatAmount(amount)) + "  " +
                        (name.length > room ? name.slice(0, room - 1).trimEnd() + "…" : name)
                      );
                    },
                    footer: (items) => {
                      if (isDetailed) return "";
                      const point = points[items[0].dataIndex];
                      const total = [formatGain(point.gain) + "  " + t("Gain total")];
                      // The gap between the two lines is not the whole gain then.
                      if (Math.abs(point.income) >= 0.005) total.push(formatAmount(point.income) + "  " + t("dont revenus"));
                      return {
                        value: total,
                        performance: formatGain(point.periodGain) + "  " + t("Gain de la période"),
                        contributions:
                          formatSignedAmount(point.contributions - points[0].contributions) +
                          "  " + t("Depuis le début de la période"),
                      }[view];
                    },
                  },
                },
              },
            },
          });
        },

        // "Performance" one level down: percentages do not add up, so the lines are laid over
        // each other, with the total as a reference. `line` makes a dataset, as in `draw`.
        partLines(points, line) {
          const total = line(t("Total"), "performance", "--text");
          // Behind the parts, and wider: it must not hide one that is close to it.
          total.borderWidth = 4;
          total.order = 1;
          const lines = data.parts.map((part, index) => {
            const own = line(this.numberOf(index) + " · " + part.label, "performance", "--series-" + part.color);
            own.data = points.map((point) => ({ x: point.time, y: point.parts[index].performance }));
            return own;
          });
          const datasets = [total, ...lines];

          const places = ({ scales }) => {
            const heights = datasets.map((set) =>
              set.data.map(({ y }) => (y === null ? null : scales.y.getPixelForValue(y)))
            );
            return data.parts.map((_part, index) =>
              points.flatMap((point, n) => {
                const y = heights[index + 1][n];
                if (y === null) return [];
                const others = heights.filter((own, k) => k !== index + 1 && own[n] !== null);
                const room = 2 * Math.min(...others.map((own) => Math.abs(own[n] - y)));
                return [{ x: scales.x.getPixelForValue(point.time), y, room, part: index }];
              })
            );
          };
          return { datasets, places, smallestRoom: 9 }; // a number may touch the next line
        },

        // "Valeur" and "Versements" one level down: areas stacked up from zero. Net
        // contributions can be negative: such a part is stacked down from zero instead. The
        // line of the total is what is above zero minus what is below.
        partAreas(points, line) {
          const view = this.view;
          const total = line(t("Total"), view, "--text");
          const datasets = [total];
          const edges = data.parts.map(() => ({})); // [from, to] of each area, by side

          const stack = (side, amountOf) => {
            let base = points.map(() => 0);
            let target = { value: 0 };
            data.parts.forEach((part, index) => {
              const amounts = points.map((point) => amountOf(point.parts[index][view]));
              const top = base.map((value, n) => value + amounts[n]);
              edges[index][side] = [base, top];
              // Nothing to draw, but the tooltip reads the parts from the areas above zero.
              if (side === "below" && amounts.every((amount) => amount === 0)) return;
              const area = line(this.numberOf(index) + " · " + part.label, view, "--surface");
              area.keyColor = getComputedStyle(root).getPropertyValue("--series-" + part.color).trim();
              area.isBelow = side === "below";
              area.data = points.map((point, n) => ({ x: point.time, y: top[n], amount: point.parts[index][view] }));
              area.fill = { target, above: area.keyColor + "cc", below: area.keyColor + "cc" };
              area.borderWidth = 1.5; // a gap between two areas, none where there is no area
              area.segment = {
                borderColor: ({ p0DataIndex, p1DataIndex }) =>
                  amounts[p0DataIndex] === 0 && amounts[p1DataIndex] === 0 ? "transparent" : undefined,
              };
              area.pointRadius = 0;
              area.pointHoverRadius = 0;
              target = datasets.push(area) - 1;
              base = top;
            });
          };
          stack("above", (amount) => Math.max(amount, 0));
          stack("below", (amount) => Math.min(amount, 0));

          const places = ({ scales }) =>
            ["above", "below"].flatMap((side) =>
              edges.map(({ [side]: [from, to] }, part) =>
                points.map((point, n) => {
                  const [a, b] = [scales.y.getPixelForValue(from[n]), scales.y.getPixelForValue(to[n])];
                  return { x: scales.x.getPixelForValue(point.time), y: (a + b) / 2, room: Math.abs(a - b), part };
                })
              )
            );
          return { datasets, places, smallestRoom: 18 }; // the height of a number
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
                      const share = formatPercent(slice.share);
                      return isPrivate() ? share : formatMoney(slice.value_eur, "EUR") + " · " + share;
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

    // Net Income per year, stacked by Envelope ("Dividendes" page). The table under it holds
    // the same figures.
    Alpine.data("incomeChart", function () {
      // Not reactive, for the same reason as in `allocation` above.
      let chart = null;
      let data = null;
      let onThemeChanged = null;

      return {
        canDraw: typeof Chart !== "undefined", // false: CDN unreachable, the table remains

        init() {
          data = JSON.parse(this.$refs.data.textContent);
          onThemeChanged = () => this.draw();
          document.addEventListener("pecule:theme-changed", onThemeChanged);
          this.draw();
        },

        // Called by Alpine when a filter replaces the chart.
        destroy() {
          document.removeEventListener("pecule:theme-changed", onThemeChanged);
          if (chart) chart.destroy();
          chart = null;
        },

        draw() {
          if (!this.canDraw) return;
          const styles = getComputedStyle(root);
          const color = (name) => styles.getPropertyValue(name).trim();

          if (chart) chart.destroy();
          chart = new Chart(this.$refs.canvas, {
            type: "bar",
            data: {
              labels: data.years.map(String),
              datasets: data.series.map((series) => ({
                label: series.label,
                data: series.amounts,
                backgroundColor: color("--series-" + series.color_slot),
                // A gap in the card colour separates the parts of a bar.
                borderColor: color("--surface"),
                borderWidth: { top: 2 },
                borderRadius: 4,
                maxBarThickness: 56,
              })),
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              animation: false,
              interaction: { mode: "index", intersect: false },
              scales: {
                x: {
                  stacked: true,
                  grid: { display: false },
                  border: { color: color("--border-strong") },
                  ticks: { color: color("--muted"), maxRotation: 0 },
                },
                y: {
                  stacked: true,
                  grid: { color: (grid) => color(grid.tick.value === 0 ? "--border-strong" : "--border") },
                  border: { display: false },
                  ticks: {
                    display: !isPrivate(),
                    color: color("--muted"),
                    maxTicksLimit: 6,
                    callback: (tick) => axisMoney(tick, 2),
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
                  boxWidth: 10,
                  boxHeight: 10,
                  boxPadding: 4,
                  filter: (item) => item.raw !== 0,
                  callbacks: {
                    label: (item) => formatAmount(item.raw) + " · " + item.dataset.label,
                    footer: (items) =>
                      t("Total : {amount}", {
                        amount: formatAmount(items.reduce((sum, item) => sum + item.raw, 0)),
                      }),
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
          const quantity = parseNumber(this.quantity);
          const unitPrice = parseNumber(this.unitPrice);
          if (!schedule || quantity === null || unitPrice === null) {
            if (this.feesSuggested) this.fees = ""; // the suggestion no longer applies
            this.feesSuggested = false;
            return;
          }

          const amount = quantity * unitPrice;
          let minimum = schedule.orderMinEur;
          this.feesMinimumSkipped = false;
          if (this.isForeign && minimum > 0) {
            const rate = parseNumber(this.fxRate);
            this.feesMinimumSkipped = rate === null || rate <= 0;
            minimum = this.feesMinimumSkipped ? 0 : minimum * rate;
          }
          const fee =
            Math.max((schedule.orderPct / 100) * amount, minimum) + (schedule.entryPct / 100) * amount;
          this.fees = fee > 0 ? fee.toFixed(2).replace(".", decimalSeparator) : "";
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

    // A linked Lot: the price follows the quantity, for the same total cost.
    Alpine.data("splitForm", function (initial) {
      return {
        quantity: initial.quantity,
        get unitPrice() {
          const quantity = parseNumber(this.quantity);
          if (quantity === null || quantity <= 0) return "";
          return String(Number((initial.cost / quantity).toFixed(6))).replace(".", decimalSeparator);
        },
      };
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
          const paid = parseNumber(this.unitPrice);
          const discount = parseNumber(this.esppDiscount);
          const applies =
            this.origin === "espp" && paid > 0 && discount !== null && discount >= 0 && discount < 100;
          // Number() drops the trailing zeros: "400.0000" -> 400.
          const price = applies ? Number((paid / (1 - discount / 100)).toFixed(4)) : null;
          this.marketPrice = applies ? String(price).replace(".", decimalSeparator) : "";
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
          const quantity = parseNumber(this.quantity);
          const unitPrice = parseNumber(this.unitPrice);
          // Fees that cannot be read give no total, rather than one without them.
          const fees = String(this.fees).trim() === "" ? 0 : parseNumber(this.fees);
          if (quantity === null || unitPrice === null || fees === null) return null;
          return quantity * unitPrice + fees;
        },

        // The rate is "foreign units per 1 EUR": converting to EUR divides by it.
        get costEur() {
          const rate = parseNumber(this.fxRate);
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
