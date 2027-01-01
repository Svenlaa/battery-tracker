// Cadence — Personal Linux dashboard for AI usage, battery endurance, and screen time (Catppuccin Latte/Mocha)

const SVG_NS = "http://www.w3.org/2000/svg";

const state = {
  range: "7d",
  view: "overview",
  sessionsFilter: "all",
  data: null,
};

// --- Formatting helpers ---

const durationFmtShort =
  typeof Intl !== "undefined" && typeof Intl.DurationFormat === "function"
    ? new Intl.DurationFormat(undefined, { style: "narrow" })
    : null;

const dateTimeFmt = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const timeOnlyFmt = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const shortDateFmt = new Intl.DateTimeFormat(undefined, {
  month: "short",
  day: "numeric",
});

function formatDuration(seconds) {
  if (seconds == null || !Number.isFinite(seconds) || seconds <= 0) return "—";
  const totalMins = Math.round(seconds / 60);
  if (totalMins < 1) return "< 1m";
  const days = Math.floor(totalMins / 1440);
  const hours = Math.floor((totalMins % 1440) / 60);
  const minutes = totalMins % 60;

  if (typeof Temporal !== "undefined" && Temporal.Duration && durationFmtShort) {
    try {
      return durationFmtShort.format(Temporal.Duration.from({ days, hours, minutes }));
    } catch (_) {}
  }
  if (durationFmtShort) {
    const obj = {};
    if (days) obj.days = days;
    if (hours) obj.hours = hours;
    if (minutes || (!days && !hours)) obj.minutes = minutes;
    return durationFmtShort.format(obj);
  }
  const parts = [];
  if (days) parts.push(`${days}d`);
  if (hours) parts.push(`${hours}h`);
  if (minutes || !parts.length) parts.push(`${minutes}m`);
  return parts.join(" ");
}

function formatDateTime(ts) {
  return ts ? dateTimeFmt.format(new Date(ts * 1000)) : "—";
}

function formatTime(ts) {
  return ts ? timeOnlyFmt.format(new Date(ts * 1000)) : "—";
}

function formatSmartTime(ts, refTs = Math.floor(Date.now() / 1000)) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  const r = new Date(refTs * 1000);
  const sameDay =
    d.getFullYear() === r.getFullYear() &&
    d.getMonth() === r.getMonth() &&
    d.getDate() === r.getDate();
  return sameDay ? timeOnlyFmt.format(d) : dateTimeFmt.format(d);
}

function formatHourRange(h) {
  if (h == null) return "—";
  const pad = (n) => String(n % 24).padStart(2, "0");
  return `${pad(h)}:00–${pad(h + 1)}:00`;
}

function formatTokens(n) {
  if (n == null || !Number.isFinite(n)) return "—";
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(1)}B`;
  if (n >= 100_000_000) return `${Math.round(n / 1_000_000)}M`;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 10_000) return `${Math.round(n / 1_000)}K`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(Math.round(n));
}

function formatUSD(val, { compact = false } = {}) {
  if (val == null || !Number.isFinite(val)) return "—";
  if (compact) return `~$${val >= 100 ? Math.round(val) : val.toFixed(val >= 10 ? 0 : 1)}`;
  return `~$${val.toFixed(2)}`;
}

function svgEl(tag, attrs = {}, text = null) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null) el.setAttribute(k, String(v));
  }
  if (text != null) el.textContent = text;
  return el;
}

function hideAppMenu() {
  const menu = document.getElementById("app-menu");
  if (menu && typeof menu.hidePopover === "function") {
    try { menu.hidePopover(); } catch (_) {}
  }
}

function positionTooltip(tooltip, wrap, clientX, topPx = 8) {
  const wr = wrap.getBoundingClientRect();
  const lx = clientX - wr.left;
  const maxLeft = Math.max(8, wr.width - (tooltip.offsetWidth || 170) - 8);
  tooltip.style.left = lx > wr.width * 0.65
    ? `${Math.max(8, lx - (tooltip.offsetWidth || 170) - 14)}px`
    : `${Math.min(maxLeft, Math.max(8, lx + 12))}px`;
  tooltip.style.top = `${topPx}px`;
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    el.hidden = true;
  }, 2800);
}

// --- Theme toggle (Catppuccin Latte / Mocha inside overflow menu) ---

function initThemeToggle() {
  const meta = document.querySelector('meta[name="color-scheme"]');
  const btn = document.getElementById("btn-theme");
  const mql = window.matchMedia("(prefers-color-scheme: dark)");

  const currentSystem = () => (mql.matches ? "dark" : "light");
  const currentRendered = () => {
    try {
      const stored = localStorage.getItem("color-scheme");
      if (stored === "light" || stored === "dark") return stored;
    } catch (_) {}
    return currentSystem();
  };

  btn.addEventListener("click", () => {
    const target = currentRendered() === "dark" ? "light" : "dark";
    if (target === currentSystem()) {
      try { localStorage.removeItem("color-scheme"); } catch (_) {}
      meta.content = "light dark";
    } else {
      try { localStorage.setItem("color-scheme", target); } catch (_) {}
      meta.content = target;
    }
    hideAppMenu();
  });

  window.addEventListener("storage", (e) => {
    if (e.key === "color-scheme") meta.content = e.newValue ?? "light dark";
  });
}

// --- Dialog light-dismiss fallback ---

function initDialogFallback() {
  if ("closedBy" in HTMLDialogElement.prototype) return;
  const outside = (e, dialog) => {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
    let pressedOutside = false;
    dialog.addEventListener("pointerdown", (e) => { pressedOutside = outside(e, dialog); });
    dialog.addEventListener("pointerup", (e) => { if (pressedOutside && outside(e, dialog)) dialog.close(); });
  }
}

// --- View Transitions helper (progressive enhancement + reduced-motion aware) ---

const reducedMotionMql = window.matchMedia("(prefers-reduced-motion: reduce)");

function runViewTransition(updateFn, type = null) {
  if (!document.startViewTransition || reducedMotionMql.matches) {
    updateFn();
    return null;
  }
  try {
    return type
      ? document.startViewTransition({ update: updateFn, types: [type] })
      : document.startViewTransition(updateFn);
  } catch (_) {
    try {
      return document.startViewTransition(updateFn);
    } catch (_) {
      updateFn();
      return null;
    }
  }
}

// --- Top-level View Tabs ---

let selectViewByName = () => {};
const VIEW_ORDER = ["overview", "ai", "battery", "wellbeing"];
const VALID_RANGES = new Set(["24h", "7d", "30d", "all"]);

function parseRouteFromLocation() {
  const rawHash = (window.location.hash || "").replace(/^#\/?/, "").split("?")[0].toLowerCase();
  const view = VIEW_ORDER.includes(rawHash) ? rawHash : "overview";
  const params = new URLSearchParams(window.location.search);
  const rawRange = (params.get("range") || "").toLowerCase();
  const range = VALID_RANGES.has(rawRange) ? rawRange : "7d";
  return { view, range };
}

function updateBrowserUrl({ replace = false } = {}) {
  const params = new URLSearchParams(window.location.search);
  if (state.range && state.range !== "7d") {
    params.set("range", state.range);
  } else {
    params.delete("range");
  }
  const qs = params.toString();
  const hash = state.view === "overview" ? "" : `#/${state.view}`;
  const nextUrl = `${window.location.pathname}${qs ? `?${qs}` : ""}${hash}`;
  const curUrl = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  if (nextUrl === curUrl) return;
  try {
    if (replace) history.replaceState(null, "", nextUrl);
    else history.pushState(null, "", nextUrl);
  } catch (_) {}
}

function initViewTabs() {
  const tabs = Array.from(document.querySelectorAll('.view-nav [role="tab"]'));
  const panels = Array.from(document.querySelectorAll('main > [role="tabpanel"]'));

  function applyTab(tab) {
    state.view = tab.dataset.view;
    for (const t of tabs) {
      const active = t === tab;
      t.setAttribute("aria-selected", String(active));
      t.tabIndex = active ? 0 : -1;
    }
    for (const p of panels) {
      const active = p.getAttribute("aria-labelledby") === tab.id;
      p.hidden = active ? false : "until-found";
    }
    try {
      tab.scrollIntoView({ block: "nearest", inline: "nearest", container: "nearest" });
    } catch (_) {
      tab.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  function selectTab(tab, { focusTab = false, animate = true, syncUrl = true } = {}) {
    if (tab.dataset.view === state.view) return;
    const direction = VIEW_ORDER.indexOf(tab.dataset.view) >= VIEW_ORDER.indexOf(state.view) ? "forward" : "backward";

    const finalizeFocus = () => {
      if (focusTab) tab.focus();
    };
    const doApply = () => {
      applyTab(tab);
      if (syncUrl) updateBrowserUrl({ replace: false });
    };

    if (!animate) {
      doApply();
      finalizeFocus();
      return;
    }

    const vt = runViewTransition(doApply, direction);
    if (vt && vt.finished) {
      vt.finished.finally(finalizeFocus);
    } else {
      finalizeFocus();
    }
  }

  selectViewByName = (name, opts = {}) => {
    const tab = tabs.find((t) => t.dataset.view === name);
    if (tab) selectTab(tab, opts);
  };

  for (const tab of tabs) {
    tab.addEventListener("click", () => selectTab(tab));
    tab.addEventListener("keydown", (e) => {
      const idx = tabs.indexOf(tab);
      let next = null;
      if (e.key === "ArrowRight") next = tabs[(idx + 1) % tabs.length];
      else if (e.key === "ArrowLeft") next = tabs[(idx - 1 + tabs.length) % tabs.length];
      else if (e.key === "Home") next = tabs[0];
      else if (e.key === "End") next = tabs[tabs.length - 1];
      if (next) {
        e.preventDefault();
        selectTab(next, { focusTab: true });
      }
    });
  }

  for (const panel of panels) {
    panel.addEventListener("beforematch", () => {
      const tab = document.getElementById(panel.getAttribute("aria-labelledby"));
      if (tab) selectTab(tab, { animate: false });
    });
  }

  const initial = parseRouteFromLocation();
  const initTab = tabs.find((t) => t.dataset.view === initial.view);
  if (initTab && initTab.dataset.view !== state.view) {
    applyTab(initTab);
  }

  const onRouteChange = () => {
    const next = parseRouteFromLocation();
    const tab = tabs.find((t) => t.dataset.view === next.view);
    if (tab && tab.dataset.view !== state.view) {
      selectTab(tab, { animate: true, syncUrl: false });
    }
    if (next.range !== state.range) {
      state.range = next.range;
      document.querySelectorAll(".range-btn").forEach((b) =>
        b.setAttribute("aria-pressed", String(b.dataset.range === state.range))
      );
      loadDashboard({ animate: true });
    }
  };
  window.addEventListener("popstate", onRouteChange);
  window.addEventListener("hashchange", onRouteChange);
}

// --- Shared UI Primitives ---

const ICONS = {
  clock: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><circle cx="10" cy="10.5" r="6.5" fill="none" stroke="currentColor" stroke-width="1.7"/><path d="M10 7v3.8l2.5 1.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  fullBattery: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><rect x="2" y="5.5" width="13.5" height="9" rx="2" fill="none" stroke="currentColor" stroke-width="1.6"/><rect x="4.5" y="8" width="8.5" height="4" rx="0.8" fill="currentColor"/><path d="M17.5 8.2v3.6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  tokIn: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><path d="M10 3.5v10.5M6 10.5 10 14.5l4-4M4.5 16.5h11" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  tokCache: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><ellipse cx="10" cy="5.5" rx="5.8" ry="2.3" fill="none" stroke="currentColor" stroke-width="1.6"/><path d="M4.2 5.5v9c0 1.3 2.6 2.3 5.8 2.3s5.8-1 5.8-2.3v-9M4.2 10c0 1.3 2.6 2.3 5.8 2.3s5.8-1 5.8-2.3" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>`,
  tokOut: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><path d="M10 14.5V4M6 7.5 10 3.5l4 4M4.5 16.5h11" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  blocks: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><rect x="3" y="4" width="14" height="4.5" rx="1.2" fill="none" stroke="currentColor" stroke-width="1.6"/><rect x="3" y="11.5" width="14" height="4.5" rx="1.2" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>`,
};

function renderMetaItems(mount, items) {
  mount.replaceChildren();
  for (const { icon, value, title } of items) {
    if (!value) continue;
    const span = document.createElement("span");
    span.className = "meta-item";
    span.title = title;
    span.setAttribute("aria-label", `${title}: ${value}`);
    span.innerHTML = `${ICONS[icon]}<span>${value}</span>`;
    mount.appendChild(span);
  }
}

function renderKVGrid(el, items) {
  el.replaceChildren();
  for (const [label, value] of items) {
    if (value == null || value === "") continue;
    const wrap = document.createElement("div");
    wrap.className = "kv-item";
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.className = "tabular";
    dd.textContent = String(value);
    wrap.append(dt, dd);
    el.appendChild(wrap);
  }
}

function createBarRow({ label, value, pct, fillClass = "", minPct = 2, marker = null }) {
  const row = document.createElement("div");
  row.className = "bar-row";
  const head = document.createElement("div");
  head.className = "bar-row-head";
  const lbl = document.createElement("span");
  lbl.className = "bar-row-label";
  lbl.textContent = label;
  const val = document.createElement("span");
  val.className = "bar-row-val tabular";
  val.textContent = value;
  head.append(lbl, val);

  const track = document.createElement("div");
  track.className = "bar-track";
  const fill = document.createElement("div");
  fill.className = fillClass ? `bar-fill ${fillClass}` : "bar-fill";
  fill.style.inlineSize = `${Math.min(100, Math.max(minPct, pct))}%`;
  track.appendChild(fill);
  if (marker) {
    const m = document.createElement("div");
    m.className = `bar-proj-marker${marker.warn ? " bar-proj-marker-warn" : ""}`;
    m.style.insetInlineStart = `${Math.min(99, Math.max(1, marker.pct))}%`;
    m.title = marker.title;
    track.appendChild(m);
  }
  row.append(head, track);
  return row;
}

// --- Overview & Battery Views ---

function renderOverview(data) {
  const bl = data.kpis.battery_life;
  const hasCap = (data.upower || {}).charge_threshold_enabled === "yes";

  const mainEl = document.getElementById("ov-battery-main");
  const unitEl = document.getElementById("ov-battery-unit");
  const metaEl = document.getElementById("ov-battery-meta");

  if (hasCap && bl.avg_80_to_20_s) {
    mainEl.textContent = formatDuration(bl.avg_80_to_20_s);
    unitEl.textContent = "80 → 20%";
    unitEl.title = "Healthy usable screen-on range (80% to 20%)";
    renderMetaItems(metaEl, [
      { icon: "fullBattery", value: bl.avg_full_runtime_s ? formatDuration(bl.avg_full_runtime_s) : null, title: "Theoretical max — 100% to 0% awake" },
      { icon: "clock", value: bl.avg_session_active_s ? formatDuration(bl.avg_session_active_s) : null, title: "In practice — average active run between charges" },
    ]);
  } else {
    mainEl.textContent = formatDuration(bl.avg_full_runtime_s);
    unitEl.textContent = bl.avg_full_runtime_s ? "100 → 0%" : "";
    unitEl.title = "Theoretical full-charge awake runtime";
    renderMetaItems(metaEl, [
      { icon: "clock", value: bl.avg_session_active_s ? formatDuration(bl.avg_session_active_s) : null, title: "Average active run between charges" },
    ]);
  }
}

function renderSecondaryKPIs(data) {
  const bl = data.kpis.battery_life;

  document.getElementById("hist-usable-life").textContent = formatDuration(bl.avg_80_to_20_s);
  document.getElementById("hist-full-life").textContent =
    bl.avg_full_runtime_s ? `100→0%: ${formatDuration(bl.avg_full_runtime_s)}` : "—";

  document.getElementById("hist-avg-run").textContent = formatDuration(bl.avg_session_active_s);
  document.getElementById("hist-longest-run").textContent =
    bl.longest_session_active_s ? `Max ${formatDuration(bl.longest_session_active_s)}` : "—";

  document.getElementById("hist-sleep-drain").textContent =
    bl.avg_sleep_drain_pct_per_hr != null ? `${bl.avg_sleep_drain_pct_per_hr.toFixed(2)}%/hr` : "—";
  document.getElementById("hist-avg-draw").textContent =
    bl.avg_discharge_w != null ? `⚡ ${bl.avg_discharge_w.toFixed(1)} W active` : "—";
}

// --- Interactive Battery History Timeline SVG ---

function renderTimeline(data) {
  const svg = document.getElementById("timeline-svg");
  const tooltip = document.getElementById("timeline-tooltip");
  svg.replaceChildren();

  const pts = data.timeline || [];
  const sleepBands = data.sleep_bands || [];

  const W = 900, H = 245;
  const pad = { top: 14, right: 16, bottom: 28, left: 40 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  if (pts.length < 2) {
    svg.appendChild(
      svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle", class: "chart-axis-text" },
        "Collecting samples…")
    );
    return;
  }

  const minTs = pts[0].ts;
  const maxTs = Math.max(pts[pts.length - 1].ts, minTs + 60);
  const xOf = (ts) => pad.left + ((ts - minTs) / (maxTs - minTs)) * plotW;
  const yPct = (pct) => pad.top + (1 - Math.min(100, Math.max(0, pct)) / 100) * plotH;

  const defs = svgEl("defs");
  const gradD = svgEl("linearGradient", { id: "grad-discharge", x1: "0", y1: "0", x2: "0", y2: "1" });
  gradD.appendChild(svgEl("stop", { offset: "0%", "stop-color": "var(--accent-battery)", "stop-opacity": "0.22" }));
  gradD.appendChild(svgEl("stop", { offset: "100%", "stop-color": "var(--accent-battery)", "stop-opacity": "0.0" }));
  const gradC = svgEl("linearGradient", { id: "grad-charge", x1: "0", y1: "0", x2: "0", y2: "1" });
  gradC.appendChild(svgEl("stop", { offset: "0%", "stop-color": "var(--accent-charge)", "stop-opacity": "0.26" }));
  gradC.appendChild(svgEl("stop", { offset: "100%", "stop-color": "var(--accent-charge)", "stop-opacity": "0.0" }));
  defs.append(gradD, gradC);
  svg.appendChild(defs);

  for (const pct of [0, 50, 100]) {
    const y = yPct(pct);
    svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: W - pad.right, y2: y, class: "chart-grid-line" }));
    svg.appendChild(svgEl("text", { x: pad.left - 8, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, `${pct}%`));
  }

  for (const band of sleepBands) {
    if (band.end_ts < minTs || band.start_ts > maxTs) continue;
    const x1 = Math.max(pad.left, xOf(band.start_ts));
    const x2 = Math.min(W - pad.right, xOf(band.end_ts));
    if (x2 - x1 < 1.5) continue;
    svg.appendChild(svgEl("rect", {
      x: x1, y: pad.top, width: x2 - x1, height: plotH,
      fill: band.charged ? "var(--sleep-charge-band)" : "var(--sleep-band)",
    }));
  }

  const segments = [];
  let curSeg = [pts[0]];
  for (let i = 1; i < pts.length; i++) {
    const prev = pts[i - 1];
    const curr = pts[i];
    const isSleep = (curr.sleep_before_s || 0) >= 60 || (curr.ts - prev.ts) >= 1200;
    const prevCharging = prev.status === "Charging";
    const currCharging = curr.status === "Charging";
    if (isSleep) {
      segments.push({ pts: curSeg, charging: prevCharging, bridgeTo: curr });
      curSeg = [curr];
    } else if (prevCharging !== currCharging) {
      curSeg.push(curr);
      segments.push({ pts: curSeg, charging: prevCharging, bridgeTo: null });
      curSeg = [curr];
    } else {
      curSeg.push(curr);
    }
  }
  if (curSeg.length) segments.push({ pts: curSeg, charging: curSeg[0].status === "Charging", bridgeTo: null });

  for (const seg of segments) {
    if (seg.pts.length >= 2) {
      const dLine = seg.pts
        .map((p, idx) => `${idx === 0 ? "M" : "L"}${xOf(p.ts).toFixed(1)},${yPct(p.capacity).toFixed(1)}`)
        .join(" ");
      const first = seg.pts[0], last = seg.pts[seg.pts.length - 1];
      const dArea = `${dLine} L${xOf(last.ts).toFixed(1)},${(pad.top + plotH).toFixed(1)} L${xOf(first.ts).toFixed(1)},${(pad.top + plotH).toFixed(1)} Z`;
      svg.appendChild(svgEl("path", { d: dArea, fill: seg.charging ? "url(#grad-charge)" : "url(#grad-discharge)" }));
      svg.appendChild(svgEl("path", {
        d: dLine, fill: "none",
        stroke: seg.charging ? "var(--accent-charge)" : "var(--accent-battery)",
        "stroke-width": 2.3, "stroke-linejoin": "round", "stroke-linecap": "round",
      }));
    }
    if (seg.bridgeTo && seg.pts.length) {
      const a = seg.pts[seg.pts.length - 1], b = seg.bridgeTo;
      const charged = b.capacity - a.capacity >= 3;
      svg.appendChild(svgEl("line", {
        x1: xOf(a.ts).toFixed(1), y1: yPct(a.capacity).toFixed(1),
        x2: xOf(b.ts).toFixed(1), y2: yPct(b.capacity).toFixed(1),
        stroke: charged ? "var(--accent-charge)" : "var(--muted)",
        "stroke-width": 1.5, "stroke-dasharray": "4 4", opacity: 0.65,
      }));
    }
  }

  // X-axis ticks: snapped to clean local hour boundaries with bold date markers at midnight
  const spanSec = maxTs - minTs;
  const spanHours = spanSec / 3600;
  if (spanHours > 144) {
    const startDate = new Date(minTs * 1000);
    const cur = new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate() + 1);
    const ticks = [];
    while (cur.getTime() / 1000 < maxTs) {
      ticks.push(Math.floor(cur.getTime() / 1000));
      cur.setDate(cur.getDate() + 1);
    }
    const step = Math.max(1, Math.ceil(ticks.length / 8));
    for (let i = 0; i < ticks.length; i += step) {
      const ts = ticks[i];
      const tx = xOf(ts);
      if (tx < pad.left + 16 || tx > W - pad.right - 16) continue;
      svg.appendChild(svgEl("line", {
        x1: tx.toFixed(1), y1: pad.top + plotH, x2: tx.toFixed(1), y2: pad.top + plotH + 4,
        class: "chart-grid-line",
      }));
      svg.appendChild(svgEl("text", {
        x: tx.toFixed(1), y: H - 6, "text-anchor": "middle", class: "chart-axis-text", "font-weight": 700,
      }, shortDateFmt.format(new Date(ts * 1000))));
    }
  } else if (spanHours >= 2) {
    const tickStepH =
      spanHours <= 8 ? 1 :
      spanHours <= 16 ? 2 :
      spanHours <= 30 ? 3 :
      spanHours <= 84 ? 6 : 12;
    const startDt = new Date(minTs * 1000);
    const cur = new Date(
      startDt.getFullYear(),
      startDt.getMonth(),
      startDt.getDate(),
      Math.floor(startDt.getHours() / tickStepH) * tickStepH,
      0,
      0
    );
    while (cur.getTime() / 1000 < minTs) {
      cur.setHours(cur.getHours() + tickStepH);
    }
    for (let d = new Date(cur); d.getTime() / 1000 <= maxTs; d.setHours(d.getHours() + tickStepH)) {
      const ts = Math.round(d.getTime() / 1000);
      const tx = xOf(ts);
      if (tx < pad.left + 16 || tx > W - pad.right - 16) continue;
      const isMidnight = d.getHours() === 0;
      const label = isMidnight ? shortDateFmt.format(d) : `${String(d.getHours()).padStart(2, "0")}:00`;
      svg.appendChild(svgEl("line", {
        x1: tx.toFixed(1), y1: pad.top + plotH, x2: tx.toFixed(1), y2: pad.top + plotH + 4,
        class: "chart-grid-line",
      }));
      svg.appendChild(svgEl("text", {
        x: tx.toFixed(1), y: H - 6, "text-anchor": "middle",
        class: "chart-axis-text",
        "font-weight": isMidnight ? 700 : null,
      }, label));
    }
  } else {
    const tickCount = 5;
    for (let i = 0; i <= tickCount; i++) {
      const ts = Math.round(minTs + (i / tickCount) * spanSec);
      svg.appendChild(svgEl("text", {
        x: xOf(ts), y: H - 6,
        "text-anchor": i === 0 ? "start" : i === tickCount ? "end" : "middle",
        class: "chart-axis-text",
      }, formatTime(ts)));
    }
  }

  const crosshair = svgEl("line", {
    x1: 0, y1: pad.top, x2: 0, y2: pad.top + plotH,
    class: "chart-hover-line", visibility: "hidden",
  });
  const marker = svgEl("circle", {
    cx: 0, cy: 0, r: 4.5, fill: "var(--surface)", stroke: "var(--accent-battery)", "stroke-width": 2.4, visibility: "hidden",
  });
  const overlay = svgEl("rect", {
    x: pad.left, y: pad.top, width: plotW, height: plotH, fill: "transparent", style: "cursor: crosshair;",
  });
  svg.append(crosshair, marker, overlay);

  const wrap = document.getElementById("timeline-wrap");
  function findNearest(targetTs) {
    let lo = 0, hi = pts.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (pts[mid].ts < targetTs) lo = mid + 1;
      else hi = mid;
    }
    return lo > 0 && Math.abs(pts[lo - 1].ts - targetTs) < Math.abs(pts[lo].ts - targetTs) ? pts[lo - 1] : pts[lo];
  }

  overlay.addEventListener("pointermove", (e) => {
    const rect = svg.getBoundingClientRect();
    const clamped = Math.min(W - pad.right, Math.max(pad.left, ((e.clientX - rect.left) / rect.width) * W));
    const pt = findNearest(minTs + ((clamped - pad.left) / plotW) * (maxTs - minTs));
    const px = xOf(pt.ts), py = yPct(pt.capacity);

    crosshair.setAttribute("x1", px);
    crosshair.setAttribute("x2", px);
    crosshair.setAttribute("visibility", "visible");
    marker.setAttribute("cx", px);
    marker.setAttribute("cy", py);
    marker.setAttribute("stroke", pt.status === "Charging" ? "var(--accent-charge)" : "var(--accent-battery)");
    marker.setAttribute("visibility", "visible");

    tooltip.replaceChildren();
    const title = document.createElement("div");
    title.className = "tooltip-title";
    title.textContent = formatDateTime(pt.ts);
    tooltip.appendChild(title);

    const rows = [["Level", `${pt.capacity.toFixed(0)}% · ${pt.status}`]];
    if (pt.sleep_before_s >= 60) rows.push(["Prior sleep", formatDuration(pt.sleep_before_s)]);
    for (const [k, v] of rows) {
      const r = document.createElement("div");
      r.className = "tooltip-row tabular";
      r.innerHTML = `<span>${k}</span><strong>${v}</strong>`;
      tooltip.appendChild(r);
    }

    tooltip.hidden = false;
    positionTooltip(tooltip, wrap, e.clientX, 10);
  });

  overlay.addEventListener("pointerleave", () => {
    crosshair.setAttribute("visibility", "hidden");
    marker.setAttribute("visibility", "hidden");
    tooltip.hidden = true;
  });
}

// --- Clean 5-Column Responsive Sessions Table ---

function buildCleanTable(sessions, captionText, captionId) {
  if (!sessions.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No sessions in this range.";
    return empty;
  }

  const wrapper = document.createElement("div");
  wrapper.className = "table-wrapper";
  wrapper.tabIndex = 0;
  wrapper.setAttribute("role", "region");
  wrapper.setAttribute("aria-labelledby", captionId);

  const table = document.createElement("table");
  table.className = "sessions-table";

  const caption = document.createElement("caption");
  caption.id = captionId;
  caption.textContent = captionText;
  table.appendChild(caption);

  table.insertAdjacentHTML("beforeend", `
    <thead>
      <tr>
        <th scope="col">When</th>
        <th scope="col">Type</th>
        <th scope="col">Level</th>
        <th scope="col">Duration</th>
        <th scope="col">Rate</th>
      </tr>
    </thead>
  `);

  const tbody = document.createElement("tbody");
  for (const s of sessions) {
    const tr = document.createElement("tr");
    tr.tabIndex = 0;
    tr.addEventListener("click", () => openSessionDialog(s));
    tr.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openSessionDialog(s);
      }
    });

    const th = document.createElement("th");
    th.scope = "row";
    th.className = "tabular";
    const tEl = document.createElement("time");
    tEl.dateTime = new Date(s.start_ts * 1000).toISOString();
    tEl.textContent = formatDateTime(s.start_ts);
    th.appendChild(tEl);
    tr.appendChild(th);

    const tdType = document.createElement("td");
    const badge = document.createElement("span");
    if (s.kind === "charge") {
      badge.className = s.charged_while_asleep ? "badge badge-asleep" : "badge badge-charge";
      badge.textContent = s.charged_while_asleep ? "Asleep charge" : "Charged";
    } else {
      badge.className = "badge badge-discharge";
      badge.textContent = s.ongoing ? "On battery · Active" : "On battery";
    }
    tdType.appendChild(badge);
    tr.appendChild(tdType);

    const tdLvl = document.createElement("td");
    tdLvl.className = "tabular";
    const sign = s.delta_pct > 0 ? "+" : "";
    tdLvl.innerHTML = `${s.start_pct.toFixed(0)}% → ${s.end_pct.toFixed(0)}%<span class="cell-muted">${sign}${s.delta_pct.toFixed(0)}%</span>`;
    tr.appendChild(tdLvl);

    const tdDur = document.createElement("td");
    tdDur.className = "tabular";
    if (s.kind === "discharge") {
      const sleepBit = s.sleep_s >= 60 ? `<span class="cell-muted">+${formatDuration(s.sleep_s)} sleep</span>` : "";
      tdDur.innerHTML = `${formatDuration(s.active_s)}${sleepBit}`;
    } else {
      tdDur.textContent = formatDuration(s.active_s || s.duration_s);
    }
    tr.appendChild(tdDur);

    const tdRate = document.createElement("td");
    tdRate.className = "tabular";
    if (s.kind === "charge") {
      if (s.charged_while_asleep) {
        tdRate.innerHTML = s.min_avg_power_w ? `≥ ${s.min_avg_power_w} W` : `<span class="cell-muted">Unmetered</span>`;
      } else {
        const sub = s.pct_per_hr ? `<span class="cell-muted">${s.pct_per_hr.toFixed(0)}%/hr</span>` : "";
        tdRate.innerHTML = `${s.avg_power_w != null ? `${s.avg_power_w.toFixed(1)} W` : "—"}${sub}`;
      }
    } else {
      const est = s.est_full_runtime_s ? `<span class="cell-muted">${formatDuration(s.est_full_runtime_s)} full</span>` : "";
      tdRate.innerHTML = `${s.avg_power_w != null ? `${s.avg_power_w.toFixed(1)} W` : "—"}${est}`;
    }
    tr.appendChild(tdRate);

    tbody.appendChild(tr);
  }

  table.appendChild(tbody);
  wrapper.appendChild(table);
  return wrapper;
}

function renderTables(data) {
  const all = data.sessions || [];
  const discharges = all.filter((s) => s.kind === "discharge");
  const charges = all.filter((s) => s.kind === "charge");

  document.getElementById("count-all").textContent = String(all.length);
  document.getElementById("count-discharge").textContent = String(discharges.length);
  document.getElementById("count-charge").textContent = String(charges.length);

  const filtered = state.sessionsFilter === "charge"
    ? charges
    : state.sessionsFilter === "discharge"
      ? discharges
      : all;
  document.getElementById("sessions-table-mount").replaceChildren(
    buildCleanTable(filtered, "All battery and charging sessions", "cap-sessions-tab")
  );
}

// --- Session Detail Modal Inspector ---

function openSessionDialog(session) {
  const dialog = document.getElementById("session-dialog");
  const isCharge = session.kind === "charge";

  document.getElementById("dialog-title").textContent = isCharge
    ? (session.charged_while_asleep ? "Asleep / Off Charge" : "Charging Session")
    : "On-Battery Session";
  document.getElementById("dialog-subtitle").textContent =
    `${formatDateTime(session.start_ts)} → ${session.ongoing ? "Now" : formatDateTime(session.end_ts)}`;

  const cards = isCharge
    ? [
        ["Level", `${session.start_pct.toFixed(0)}% → ${session.end_pct.toFixed(0)}%`],
        ["Duration", formatDuration(session.active_s || session.duration_s)],
        ["Avg speed", session.avg_power_w != null ? `${session.avg_power_w.toFixed(1)} W` : (session.min_avg_power_w ? `≥ ${session.min_avg_power_w} W` : "—")],
        ["Peak power", session.peak_power_w != null ? `${session.peak_power_w.toFixed(1)} W` : "—"],
      ]
    : [
        ["Level", `${session.start_pct.toFixed(0)}% → ${session.end_pct.toFixed(0)}%`],
        ["Active time", formatDuration(session.active_s)],
        ["Avg draw", session.avg_power_w != null ? `${session.avg_power_w.toFixed(1)} W` : "—"],
        ["Projected full", formatDuration(session.est_full_runtime_s)],
      ];

  const statsEl = document.getElementById("dialog-stats");
  statsEl.replaceChildren();
  for (const [label, val] of cards) {
    const c = document.createElement("div");
    c.className = "dialog-stat";
    c.innerHTML = `<div class="dialog-stat-label">${label}</div><div class="dialog-stat-val tabular">${val}</div>`;
    statsEl.appendChild(c);
  }

  const svg = document.getElementById("dialog-svg");
  svg.replaceChildren();
  const pts = session.points || [];
  const W = 680, H = 200;
  const pad = { top: 12, right: 42, bottom: 24, left: 38 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  if (pts.length >= 2) {
    const t0 = pts[0].ts, t1 = Math.max(pts[pts.length - 1].ts, t0 + 1);
    const maxP = Math.ceil(Math.max(15, ...pts.map((p) => p.power_w || 0)) / 10) * 10;
    const xOf = (t) => pad.left + ((t - t0) / (t1 - t0)) * plotW;
    const yC = (c) => pad.top + (1 - Math.min(100, Math.max(0, c)) / 100) * plotH;
    const yP = (w) => pad.top + (1 - Math.min(maxP, Math.max(0, w)) / maxP) * plotH;

    for (const pct of [0, 50, 100]) {
      const y = yC(pct);
      svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: W - pad.right, y2: y, class: "chart-grid-line" }));
      svg.appendChild(svgEl("text", { x: pad.left - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, `${pct}%`));
      if (!session.charged_while_asleep) {
        svg.appendChild(svgEl("text", { x: W - pad.right + 6, y: y + 4, "text-anchor": "start", class: "chart-axis-text" }, `${Math.round((pct / 100) * maxP)}W`));
      }
    }

    if (session.sleep_gaps) {
      for (const g of session.sleep_gaps) {
        svg.appendChild(svgEl("rect", {
          x: xOf(g.start_ts), y: pad.top,
          width: Math.max(2, xOf(g.end_ts) - xOf(g.start_ts)), height: plotH,
          fill: "var(--sleep-band)",
        }));
      }
    }

    const dPct = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.ts).toFixed(1)},${yC(p.capacity).toFixed(1)}`).join(" ");
    svg.appendChild(svgEl("path", {
      d: dPct, fill: "none",
      stroke: isCharge ? "var(--accent-charge)" : "var(--accent-battery)",
      "stroke-width": 2.5,
      "stroke-dasharray": session.charged_while_asleep ? "5 5" : null,
    }));

    const powPts = pts.filter((p) => p.power_w != null);
    if (powPts.length >= 2 && !session.charged_while_asleep) {
      const dPow = powPts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.ts).toFixed(1)},${yP(p.power_w).toFixed(1)}`).join(" ");
      svg.appendChild(svgEl("path", {
        d: dPow, fill: "none", stroke: "var(--accent-mauve)", "stroke-width": 1.6, opacity: 0.85,
      }));
    }

    svg.appendChild(svgEl("text", { x: pad.left, y: H - 6, "text-anchor": "start", class: "chart-axis-text" }, formatTime(t0)));
    svg.appendChild(svgEl("text", { x: W - pad.right, y: H - 6, "text-anchor": "end", class: "chart-axis-text" }, formatTime(t1)));
  }

  const notesEl = document.getElementById("dialog-notes");
  notesEl.replaceChildren();
  const extra = [];
  if (session.energy_added_wh != null) extra.push(`+${session.energy_added_wh.toFixed(1)} Wh added`);
  if (session.energy_used_wh != null) extra.push(`${session.energy_used_wh.toFixed(1)} Wh used`);
  if (session.pct_per_hr != null) extra.push(`${session.pct_per_hr.toFixed(0)}%/hr`);
  if (session.est_20_to_80_s != null) extra.push(`20→80% est. ${formatDuration(session.est_20_to_80_s)}`);
  if (session.sleep_s >= 60) extra.push(`${formatDuration(session.sleep_s)} sleep`);
  if (session.charger_label) extra.push(session.charger_label);
  if (session.charge_mode) extra.push(`Mode: ${session.charge_mode.replaceAll("_", " ")}`);
  if (extra.length) {
    const d = document.createElement("div");
    d.textContent = extra.join(" · ");
    notesEl.appendChild(d);
  }
  if (session.charged_while_asleep) {
    const d = document.createElement("div");
    d.textContent = "Charged while suspended or powered off, so live wattage was not metered.";
    notesEl.appendChild(d);
  }

  dialog.showModal();
}

// --- Shared Compact Bar Chart ---

function computeNiceAxisScale(rawMax, unit = "number") {
  const safeMax = Math.max(rawMax, 1);
  if (unit === "minutes") {
    const candidates = [1, 2, 5, 10, 15, 20, 30, 60, 120, 180, 240, 300, 360, 480, 600];
    const step = candidates.find((s) => Math.ceil(safeMax / s) <= 4);
    if (step) {
      const tickCount = Math.max(2, Math.ceil(safeMax / step));
      return { maxV: step * tickCount, step, tickCount };
    }
  }
  const rough = safeMax / 4;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const norm = rough / mag;
  const mult = norm <= 1 ? 1 : norm <= 2 ? 2 : (mag >= 10 && norm <= 2.5) ? 2.5 : norm <= 5 ? 5 : 10;
  const step = mult * mag;
  const tickCount = Math.max(2, Math.ceil(safeMax / step));
  return { maxV: step * tickCount, step, tickCount };
}

function renderCompactBarChart({ svgId, wrapId, tooltipId, items, getValue, getLabel, getColor, formatTooltip, emptyText, yFormatter, yUnit }) {
  const svg = document.getElementById(svgId);
  const wrap = document.getElementById(wrapId);
  const tooltip = document.getElementById(tooltipId);
  svg.replaceChildren();
  tooltip.hidden = true;

  if (!items || !items.length || items.every((it) => getValue(it) <= 0)) {
    svg.appendChild(svgEl("text", { x: 215, y: 98, "text-anchor": "middle", class: "chart-axis-text" }, emptyText));
    return;
  }

  const W = 430, H = 190;
  const pad = { left: 40, right: 12, top: 14, bottom: 26 };
  const pw = W - pad.left - pad.right;
  const ph = H - pad.top - pad.bottom;

  const rawMax = Math.max(...items.map(getValue), 1);
  const { maxV, step: yStep, tickCount } = computeNiceAxisScale(rawMax, yUnit);

  for (let i = 0; i <= tickCount; i++) {
    const val = yStep * i;
    const y = pad.top + ph - (val / maxV) * ph;
    svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: W - pad.right, y2: y, class: "chart-grid-line" }));
    svg.appendChild(svgEl("text", { x: pad.left - 6, y: y + 3.5, "text-anchor": "end", class: "chart-axis-text" }, yFormatter(val)));
  }

  const slotW = pw / items.length;
  const barW = Math.max(4, Math.min(28, slotW * 0.68));

  items.forEach((it, idx) => {
    const val = getValue(it);
    const barH = Math.max(val > 0 ? 2 : 0, (val / maxV) * ph);
    const x = pad.left + idx * slotW + (slotW - barW) / 2;
    const y = pad.top + ph - barH;

    const rect = svgEl("rect", {
      x: x.toFixed(1),
      y: y.toFixed(1),
      width: barW.toFixed(1),
      height: barH.toFixed(1),
      rx: Math.min(4, barW / 2),
      fill: getColor(it, idx),
    });

    const hit = svgEl("rect", {
      x: (pad.left + idx * slotW).toFixed(1),
      y: pad.top,
      width: slotW.toFixed(1),
      height: ph,
      fill: "transparent",
    });

    hit.addEventListener("pointermove", (e) => {
      tooltip.textContent = formatTooltip(it);
      tooltip.hidden = false;
      positionTooltip(tooltip, wrap, e.clientX, 8);
    });
    hit.addEventListener("pointerleave", () => {
      tooltip.hidden = true;
    });

    svg.append(rect, hit);

    const step = items.length <= 7 ? 1 : items.length <= 16 ? 3 : 6;
    if (idx === 0 || idx === items.length - 1 || idx % step === 0) {
      svg.appendChild(svgEl("text", {
        x: (pad.left + idx * slotW + slotW / 2).toFixed(1),
        y: H - 6,
        "text-anchor": "middle",
        class: "chart-axis-text",
      }, getLabel(it)));
    }
  });
}

// --- Digital Wellbeing View ---

function renderWellbeingView(data) {
  const wb = data.wellbeing;
  if (!wb || !wb.available) {
    document.getElementById("ov-wb-today").textContent = "—";
    document.getElementById("ov-wb-sub").textContent = "GNOME session history unavailable";
    return;
  }

  document.getElementById("ov-wb-today").textContent = formatDuration(wb.today_s);
  renderMetaItems(document.getElementById("ov-wb-sub"), [
    { icon: "clock", value: wb.avg_daily_s ? `${formatDuration(wb.avg_daily_s)}/d` : null, title: "Daily average screen time" },
    { icon: "blocks", value: wb.today_sessions ? String(wb.today_sessions) : null, title: "Active focus blocks today" },
  ]);

  document.getElementById("wb-today").textContent = formatDuration(wb.today_s);
  document.getElementById("wb-daily-avg").textContent =
    wb.avg_daily_s ? `Avg ${formatDuration(wb.avg_daily_s)}/d · ${wb.days_active}d` : "—";

  document.getElementById("wb-sessions").textContent = `${wb.session_count.toLocaleString()}`;
  document.getElementById("wb-longest").textContent =
    wb.longest_session_s ? `Max ${formatDuration(wb.longest_session_s)} · avg ${formatDuration(wb.avg_session_s)}` : "—";

  document.getElementById("wb-late").textContent = wb.late_night_s ? formatDuration(wb.late_night_s) : "0m";
  const lateSub = [`${wb.late_night_pct.toFixed(0)}%`];
  if (wb.peak_hour != null) lateSub.push(`peak ${String(wb.peak_hour).padStart(2, "0")}–${String((wb.peak_hour + 1) % 24).padStart(2, "0")}h`);
  document.getElementById("wb-peak-hour").textContent = lateSub.join(" · ");

  renderCompactBarChart({
    svgId: "wb-daily-svg",
    wrapId: "wb-daily-wrap",
    tooltipId: "wb-daily-tooltip",
    items: wb.daily || [],
    getValue: (d) => d.hours,
    getLabel: (d) => d.date.slice(5),
    getColor: () => "var(--accent-battery)",
    yFormatter: (v) => `${Number.isInteger(v) ? v : v.toFixed(1)}h`,
    formatTooltip: (d) => `${d.date}\n${formatDuration(d.active_s)}`,
    emptyText: "No screen time recorded in this range.",
  });

  renderCompactBarChart({
    svgId: "wb-hour-svg",
    wrapId: "wb-hour-wrap",
    tooltipId: "wb-hour-tooltip",
    items: wb.by_hour || [],
    getValue: (h) => h.minutes,
    getLabel: (h) => `${String(h.hour).padStart(2, "0")}h`,
    getColor: (h) => (h.hour >= 23 || h.hour < 6 ? "var(--accent-mauve)" : "var(--accent-battery)"),
    yUnit: "minutes",
    yFormatter: (v) => `${Math.round(v)}m`,
    formatTooltip: (h) => `${formatHourRange(h.hour)}\n${Math.round(h.minutes)}m active`,
    emptyText: "No hourly activity recorded yet.",
  });

  const blocksEl = document.getElementById("wb-blocks-list");
  blocksEl.replaceChildren();
  const blocks = wb.recent_blocks || [];
  if (!blocks.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No active sessions in this range.";
    blocksEl.appendChild(empty);
    return;
  }

  for (const b of blocks) {
    const row = document.createElement("div");
    row.className = "event-row";
    const main = document.createElement("div");
    main.className = "event-main";
    if (b.ongoing) {
      const badge = document.createElement("span");
      badge.className = "badge badge-charge";
      badge.textContent = "active";
      main.appendChild(badge);
    } else {
      const iconWrap = document.createElement("span");
      iconWrap.innerHTML = ICONS.clock;
      main.appendChild(iconWrap);
    }
    const text = document.createElement("span");
    text.className = "event-text tabular";
    text.textContent = b.ongoing
      ? `${formatDateTime(b.start_ts)} → now`
      : `${formatDateTime(b.start_ts)} → ${formatTime(b.end_ts)}`;
    main.appendChild(text);
    const tm = document.createElement("span");
    tm.className = "event-time tabular";
    tm.textContent = formatDuration(b.duration_s);
    row.append(main, tm);
    blocksEl.appendChild(row);
  }
}

// --- Antigravity AI Usage View ---

function renderAIUsageView(data) {
  const ai = data.ai_usage;
  if (!ai || !ai.available) {
    document.getElementById("ov-ai-tokens").textContent = "—";
    document.getElementById("ov-ai-sub").textContent = "No Antigravity logs found";
    return;
  }

  const quotaGroups = ai.quota?.groups || [];
  const primaryQuota = quotaGroups[0];
  const fiveH = primaryQuota?.buckets?.find((b) => b.window === "5h");
  const weekly = primaryQuota?.buckets?.find((b) => b.window === "weekly");
  const aiMain = document.getElementById("ov-ai-tokens");
  const aiUnit = document.getElementById("ov-ai-unit");

  if (fiveH?.remaining_pct != null && weekly?.remaining_pct != null) {
    aiMain.textContent = `${Math.round(fiveH.remaining_pct)}% / ${Math.round(weekly.remaining_pct)}%`;
    aiUnit.textContent = ai.est_cost_usd > 0 ? formatUSD(ai.est_cost_usd, { compact: true }) : "";
    aiUnit.title = "Estimated API-equivalent value in range";
    aiMain.title = "5-hour remaining / Weekly remaining";
  } else if (fiveH?.remaining_pct != null || weekly?.remaining_pct != null) {
    const pct = fiveH?.remaining_pct ?? weekly.remaining_pct;
    aiMain.textContent = `${Math.round(pct)}%`;
    aiUnit.textContent = ai.est_cost_usd > 0 ? formatUSD(ai.est_cost_usd, { compact: true }) : "left";
  } else {
    aiMain.textContent = ai.est_cost_usd > 0 ? formatUSD(ai.est_cost_usd) : formatTokens(ai.total_tokens);
    aiUnit.textContent = ai.est_cost_usd > 0 ? "API est." : "tokens";
  }
  renderMetaItems(document.getElementById("ov-ai-sub"), [
    { icon: "tokIn", value: formatTokens(ai.input_tokens), title: "Input tokens" },
    { icon: "tokCache", value: formatTokens(ai.cache_read_tokens), title: `Cache read tokens (${ai.cache_hit_pct.toFixed(0)}% hit)` },
    { icon: "tokOut", value: formatTokens(ai.output_tokens), title: "Output tokens" },
  ]);

  const quotaPanel = document.getElementById("ai-quota-panel");
  const quotaWrap = document.getElementById("ai-quota-groups");
  if (quotaGroups.length) {
    quotaPanel.hidden = false;
    document.getElementById("ai-quota-sub").textContent = ai.quota?.fetched_ts
      ? `Updated ${formatTime(ai.quota.fetched_ts)} · agy usage`
      : "agy usage";
    quotaWrap.replaceChildren();
    for (const g of quotaGroups) {
      const box = document.createElement("div");
      box.className = "bar-list";
      const title = document.createElement("div");
      title.className = "stat-label";
      title.textContent = g.name.replace(/\s+models$/i, "").replace(/\s+and\s+/i, " & ");
      box.appendChild(title);

      for (const b of g.buckets || []) {
        const pct = b.remaining_pct ?? 0;
        const fc = b.forecast;
        let statusTxt = b.reset_ts ? ` · ↻ ${formatSmartTime(b.reset_ts)}` : "";
        if (fc?.will_run_out && fc.runout_ts) {
          statusTxt = ` · 0% ~${formatSmartTime(fc.runout_ts)}`;
        } else if (fc && fc.projected_end_pct != null) {
          statusTxt = ` · ↻ ~${Math.round(fc.projected_end_pct)}%`;
        }
        box.appendChild(createBarRow({
          label: b.window === "5h" ? "5h" : b.window === "weekly" ? "Weekly" : b.name,
          value: `${Math.round(pct)}%${statusTxt}`,
          pct,
          fillClass: pct <= 20 ? "bar-fill-peach" : pct <= 50 ? "bar-fill-mauve" : "bar-fill-green",
          marker: fc && fc.projected_end_pct != null
            ? {
                pct: fc.projected_end_pct,
                warn: Boolean(fc.will_run_out),
                title: fc.will_run_out && fc.runout_ts
                  ? `Projected 0% around ${formatDateTime(fc.runout_ts)}`
                  : `Projected ~${Math.round(fc.projected_end_pct)}% at reset`,
              }
            : null,
        }));
      }
      quotaWrap.appendChild(box);
    }
    renderCombinedQuotaRunway(quotaGroups[0]);
  } else {
    quotaPanel.hidden = true;
  }

  const tot = ai.total_tokens || 0;
  const pctOf = (n) => (tot > 0 ? `${((n / tot) * 100).toFixed(1)}%` : "—");
  document.getElementById("ai-input-tokens").textContent = formatTokens(ai.input_tokens);
  document.getElementById("ai-input-sub").textContent =
    ai.est_input_cost_usd > 0 ? `${pctOf(ai.input_tokens)} · ${formatUSD(ai.est_input_cost_usd)}` : pctOf(ai.input_tokens);

  document.getElementById("ai-cache-tokens").textContent = formatTokens(ai.cache_read_tokens);
  document.getElementById("ai-cache-sub").textContent =
    ai.est_cache_cost_usd > 0 ? `${ai.cache_hit_pct.toFixed(1)}% hit · ${formatUSD(ai.est_cache_cost_usd)}` : `${ai.cache_hit_pct.toFixed(1)}% hit`;

  document.getElementById("ai-output-tokens").textContent = formatTokens(ai.output_tokens);
  document.getElementById("ai-output-sub").textContent =
    ai.est_output_cost_usd > 0 ? `${pctOf(ai.output_tokens)} · ${formatUSD(ai.est_output_cost_usd)}` : pctOf(ai.output_tokens);

  const daysCount = Math.max(1, (ai.daily || []).length);
  document.getElementById("ai-est-cost").textContent = ai.est_cost_usd > 0 ? formatUSD(ai.est_cost_usd) : "—";
  document.getElementById("ai-est-cost-sub").textContent =
    ai.est_cost_usd > 0 ? `${formatUSD(ai.est_cost_usd / daysCount)}/d avg · Global API` : "No priced models";

  document.getElementById("ai-turns").textContent = `${ai.user_prompts.toLocaleString()} / ${ai.model_turns.toLocaleString()}`;
  document.getElementById("ai-tools-sub").textContent = `${ai.tool_calls.toLocaleString()} tool calls`;

  document.getElementById("ai-convs").textContent = `${ai.conversations.toLocaleString()}`;
  const topModel = (ai.models || [])[0];
  document.getElementById("ai-top-model").textContent = topModel ? `★ ${topModel.model}` : "—";

  renderCompactBarChart({
    svgId: "ai-daily-svg",
    wrapId: "ai-daily-wrap",
    tooltipId: "ai-daily-tooltip",
    items: ai.daily || [],
    getValue: (d) => d.est_cost_usd > 0 ? d.est_cost_usd : d.total_tokens,
    getLabel: (d) => d.date.slice(5),
    getColor: () => "var(--accent-mauve)",
    yFormatter: (v) => (ai.est_cost_usd > 0 ? `$${v >= 10 ? Math.round(v) : v.toFixed(1)}` : formatTokens(v)),
    formatTooltip: (d) =>
      `${d.date}${d.est_cost_usd > 0 ? ` · ${formatUSD(d.est_cost_usd)}` : ""}\nIn: ${formatTokens(d.input_tokens)} · Cache: ${formatTokens(d.cache_read_tokens)} · Out: ${formatTokens(d.output_tokens)}`,
    emptyText: "No AI activity recorded in this range.",
  });

  renderCompactBarChart({
    svgId: "ai-hour-svg",
    wrapId: "ai-hour-wrap",
    tooltipId: "ai-hour-tooltip",
    items: ai.by_hour || [],
    getValue: (h) => h.turns,
    getLabel: (h) => `${String(h.hour).padStart(2, "0")}h`,
    getColor: () => "var(--accent-charge)",
    yFormatter: (v) => String(Math.round(v)),
    formatTooltip: (h) => `${formatHourRange(h.hour)}\n${h.turns} model turns`,
    emptyText: "No hourly AI turns recorded yet.",
  });

  const modelsEl = document.getElementById("ai-models-list");
  modelsEl.replaceChildren();
  const models = ai.models || [];
  if (!models.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No model usage in this range.";
    modelsEl.appendChild(empty);
  } else {
    const colors = ["bar-fill-mauve", "", "bar-fill-green", "bar-fill-peach"];
    models.forEach((m, i) => {
      modelsEl.appendChild(createBarRow({
        label: m.model,
        value: m.est_cost_usd > 0
          ? `${formatUSD(m.est_cost_usd)} · ${m.share_pct.toFixed(0)}% · ${m.turns}t`
          : `${formatTokens(m.total_tokens)} (${m.share_pct.toFixed(0)}%) · ${m.turns}t`,
        pct: m.share_pct,
        fillClass: colors[i % colors.length],
        minPct: 3,
      }));
    });
  }

  const toolsEl = document.getElementById("ai-tools-list");
  toolsEl.replaceChildren();
  const tools = (ai.top_tools || []).slice(0, 6);
  const maxTool = tools.length ? tools[0].count : 1;
  for (const t of tools) {
    toolsEl.appendChild(createBarRow({
      label: t.name,
      value: `${t.count.toLocaleString()}×`,
      pct: (t.count / maxTool) * 100,
      fillClass: "bar-fill-green",
      minPct: 4,
    }));
  }

  renderKVGrid(
    document.getElementById("ai-workspaces-grid"),
    (ai.workspaces || []).slice(0, 6).map((w) => [
      w.workspace,
      `${w.est_cost_usd > 0 ? formatUSD(w.est_cost_usd) : formatTokens(w.tokens)} · ${w.conversations} ${w.conversations === 1 ? "conv" : "convs"}`,
    ])
  );

  const mount = document.getElementById("ai-convs-mount");
  mount.replaceChildren();
  const convs = ai.top_conversations || [];
  if (!convs.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No conversations in this range.";
    mount.appendChild(empty);
    return;
  }

  const wrap = document.createElement("div");
  wrap.className = "table-wrapper";
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", "Heaviest Antigravity conversations");

  const table = document.createElement("table");
  table.className = "sessions-table";
  table.style.setProperty("--label-2", '"Workspace"');
  table.style.setProperty("--label-3", '"Turns"');
  table.style.setProperty("--label-4", '"Est. API"');
  table.style.setProperty("--label-5", '"Active"');

  const thead = document.createElement("thead");
  thead.innerHTML = "<tr><th>Conversation</th><th>Workspace</th><th>Turns</th><th>Est. API</th><th>Active</th></tr>";
  const tbody = document.createElement("tbody");

  for (const c of convs) {
    const tr = document.createElement("tr");
    const th = document.createElement("th");
    th.className = "conv-title-cell";
    th.title = c.title;
    th.textContent = c.title;
    const tdWs = document.createElement("td");
    tdWs.textContent = c.workspace || "—";
    const tdTurns = document.createElement("td");
    tdTurns.className = "tabular";
    tdTurns.textContent = `${c.prompts}p / ${c.turns}t`;
    const tdTok = document.createElement("td");
    tdTok.className = "tabular";
    tdTok.textContent = c.est_cost_usd > 0 ? formatUSD(c.est_cost_usd) : formatTokens(c.total_tokens);
    tdTok.title = `In ${formatTokens(c.input_tokens)} · Cache ${formatTokens(c.cache_read_tokens)} · Out ${formatTokens(c.output_tokens)}`;
    const tdTime = document.createElement("td");
    tdTime.className = "tabular";
    tdTime.textContent = formatDateTime(c.last_ts);
    tr.append(th, tdWs, tdTurns, tdTok, tdTime);
    tbody.appendChild(tr);
  }

  table.append(thead, tbody);
  wrap.appendChild(table);
  mount.appendChild(wrap);
}

// --- Combined 5h & Weekly Quota Runway Chart ---

function renderCombinedQuotaRunway(group) {
  const svg = document.getElementById("ai-runway-svg");
  const wrap = document.getElementById("ai-runway-wrap");
  const tooltip = document.getElementById("ai-runway-tooltip");
  const summaryEl = document.getElementById("ai-runway-summary");
  svg.replaceChildren();
  summaryEl.replaceChildren();
  tooltip.hidden = true;

  const fc5 = group?.buckets?.find((b) => b.window === "5h")?.forecast || null;
  const fcWk = group?.buckets?.find((b) => b.window === "weekly")?.forecast || null;

  if (!fc5 && !fcWk) {
    svg.appendChild(svgEl("text", { x: 450, y: 110, "text-anchor": "middle", class: "chart-axis-text" }, "Full (100%) — no active reset window yet."));
    return;
  }

  const nowTs = fc5?.now_ts || fcWk.now_ts;
  const tStart = fc5 ? Math.min(fc5.window_start_ts, nowTs - 3 * 3600) : nowTs - 5 * 3600;
  const maxResetTs = Math.max(fc5?.reset_ts || 0, fcWk?.reset_ts || 0);
  const tEnd = Math.min(nowTs + 36 * 3600, maxResetTs);
  const totalSpan = Math.max(1800, tEnd - tStart);

  const W = 900, H = 215;
  const pad = { left: 42, right: 16, top: 20, bottom: 26 };
  const pw = W - pad.left - pad.right;
  const ph = H - pad.top - pad.bottom;

  const xOf = (ts) => pad.left + Math.max(0, Math.min(1, (ts - tStart) / totalSpan)) * pw;
  const yOf = (pct) => pad.top + ((100 - Math.max(0, Math.min(100, pct))) / 100) * ph;

  // Helpers to evaluate recorded past points and clip polylines cleanly to [tStart, nowTs]
  const RESET_JUMP_PCT = 5;
  const normalizeResetSteps = (pts) => {
    if (!pts || pts.length < 2) return pts || [];
    const out = [pts[0]];
    for (let i = 1; i < pts.length; i++) {
      const prev = out[out.length - 1];
      const cur = pts[i];
      if (cur.ts > prev.ts && cur.remaining_pct - prev.remaining_pct >= RESET_JUMP_PCT) {
        out.push({ ts: cur.ts, remaining_pct: prev.remaining_pct });
      }
      out.push(cur);
    }
    return out;
  };

  const evalPastPoints = (pts, ts) => {
    if (!pts.length || ts < pts[0].ts) return null;
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1];
      if (a.ts === b.ts) continue;
      if (a.ts <= ts && ts < b.ts) {
        return a.remaining_pct + ((ts - a.ts) / (b.ts - a.ts)) * (b.remaining_pct - a.remaining_pct);
      }
    }
    return pts[pts.length - 1].remaining_pct;
  };

  const buildPastPolyline = (pts, endPct) => {
    if (!pts.length) return [];
    const clipped = [];
    if (pts[0].ts < tStart) {
      const startVal = evalPastPoints(pts, tStart);
      if (startVal != null) clipped.push({ ts: tStart, remaining_pct: startVal });
    }
    for (const p of pts) {
      if (p.ts < tStart || p.ts > nowTs) continue;
      if (p.ts === tStart && clipped.length) {
        clipped[clipped.length - 1] = { ts: tStart, remaining_pct: p.remaining_pct };
      } else {
        clipped.push(p);
      }
    }
    if (clipped.length && clipped[clipped.length - 1].ts < nowTs) {
      clipped.push({ ts: nowTs, remaining_pct: endPct });
    }
    return clipped;
  };

  const normPts5 = normalizeResetSteps(fc5?.points || []);
  const normPtsWk = normalizeResetSteps(fcWk?.points || []);

  const eval5h = (ts) => {
    if (!fc5 || ts > fc5.reset_ts) return null;
    if (ts <= nowTs) return normPts5.length ? evalPastPoints(normPts5, ts) : fc5.remaining_pct;
    return Math.max(0, fc5.remaining_pct - fc5.burn_pct_per_hr * ((ts - nowTs) / 3600));
  };

  const evalWeekly = (ts) => {
    if (!fcWk || ts > fcWk.reset_ts) return null;
    if (ts <= nowTs) {
      if (normPtsWk.length >= 2) return evalPastPoints(normPtsWk, ts);
      return Math.min(100, fcWk.remaining_pct + fcWk.burn_pct_per_hr * ((nowTs - ts) / 3600));
    }
    return Math.max(0, fcWk.remaining_pct - fcWk.burn_pct_per_hr * ((ts - nowTs) / 3600));
  };

  for (const pct of [0, 25, 50, 75, 100]) {
    const y = yOf(pct);
    svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: W - pad.right, y2: y, class: "chart-grid-line" }));
    svg.appendChild(svgEl("text", { x: pad.left - 8, y: y + 3.5, "text-anchor": "end", class: "chart-axis-text" }, `${pct}%`));
  }

  const nowX = xOf(nowTs);
  const firstResetX = fc5 && fc5.reset_ts <= tEnd ? xOf(fc5.reset_ts) : Infinity;
  const labelsClose = firstResetX - nowX < 85;
  svg.appendChild(svgEl("line", {
    x1: nowX, y1: pad.top, x2: nowX, y2: H - pad.bottom,
    stroke: "var(--border)", "stroke-width": 1.3, "stroke-dasharray": "3 3",
  }));
  svg.appendChild(svgEl("text", {
    x: labelsClose ? nowX - 6 : nowX,
    y: pad.top - 6,
    "text-anchor": labelsClose ? "end" : "middle",
    class: "chart-axis-text",
  }, "Now"));

  if (fcWk) {
    const wkPastPts = buildPastPolyline(normPtsWk, fcWk.remaining_pct);
    const wkPastD = wkPastPts.length >= 2
      ? wkPastPts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.ts).toFixed(1)},${yOf(p.remaining_pct).toFixed(1)}`).join(" ")
      : `M${xOf(tStart).toFixed(1)},${yOf(evalWeekly(tStart) ?? fcWk.remaining_pct).toFixed(1)} L${nowX.toFixed(1)},${yOf(fcWk.remaining_pct).toFixed(1)}`;
    svg.appendChild(svgEl("path", {
      d: wkPastD, fill: "none", stroke: "var(--accent-mauve)", "stroke-width": 2.4, "stroke-linejoin": "round", "stroke-linecap": "round",
    }));

    const wkEndTs = Math.min(fcWk.reset_ts, tEnd);
    const wkSegs = [`M${nowX.toFixed(1)},${yOf(fcWk.remaining_pct).toFixed(1)}`];
    if (fcWk.will_run_out && fcWk.runout_ts && fcWk.runout_ts < wkEndTs) {
      wkSegs.push(`L${xOf(fcWk.runout_ts).toFixed(1)},${yOf(0).toFixed(1)}`);
      wkSegs.push(`L${xOf(wkEndTs).toFixed(1)},${yOf(0).toFixed(1)}`);
    } else {
      wkSegs.push(`L${xOf(wkEndTs).toFixed(1)},${yOf(evalWeekly(wkEndTs)).toFixed(1)}`);
    }
    svg.appendChild(svgEl("path", {
      d: wkSegs.join(" "), fill: "none", stroke: "var(--accent-mauve)",
      "stroke-width": 2.1, "stroke-dasharray": "6 5", "stroke-linejoin": "round",
    }));
    svg.appendChild(svgEl("circle", { cx: nowX, cy: yOf(fcWk.remaining_pct), r: 4, fill: "var(--accent-mauve)" }));
  }

  if (fc5) {
    const pts5 = buildPastPolyline(normPts5, fc5.remaining_pct);
    if (pts5.length >= 2) {
      const dPast = pts5.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.ts).toFixed(1)},${yOf(p.remaining_pct).toFixed(1)}`).join(" ");
      svg.appendChild(svgEl("path", {
        d: dPast, fill: "none", stroke: "var(--accent-battery)", "stroke-width": 2.4, "stroke-linejoin": "round", "stroke-linecap": "round",
      }));
    }

    const firstEndTs = Math.min(fc5.reset_ts, tEnd);
    const futureCmds = [`M${nowX.toFixed(1)},${yOf(fc5.remaining_pct).toFixed(1)}`];
    let endPct5 = 0;
    if (fc5.will_run_out && fc5.runout_ts && fc5.runout_ts < firstEndTs) {
      futureCmds.push(`L${xOf(fc5.runout_ts).toFixed(1)},${yOf(0).toFixed(1)}`);
      futureCmds.push(`L${xOf(firstEndTs).toFixed(1)},${yOf(0).toFixed(1)}`);
    } else {
      endPct5 = Math.max(0, fc5.remaining_pct - fc5.burn_pct_per_hr * ((firstEndTs - nowTs) / 3600));
      futureCmds.push(`L${xOf(firstEndTs).toFixed(1)},${yOf(endPct5).toFixed(1)}`);
    }

    const stroke5 = fc5.will_run_out ? "var(--accent-peach)" : "var(--accent-battery)";
    svg.appendChild(svgEl("path", {
      d: futureCmds.join(" "), fill: "none", stroke: stroke5,
      "stroke-width": 1.9, "stroke-dasharray": "5 4", "stroke-linejoin": "round", opacity: 0.88,
    }));
    svg.appendChild(svgEl("circle", { cx: nowX, cy: yOf(fc5.remaining_pct), r: 4.5, fill: "var(--accent-battery)" }));

    const resetX = xOf(firstEndTs);
    const resetNearRight = W - pad.right - resetX < 75;
    svg.appendChild(svgEl("line", {
      x1: resetX, y1: pad.top, x2: resetX, y2: H - pad.bottom,
      stroke: "var(--accent-charge)", "stroke-width": 1, "stroke-dasharray": "3 3", opacity: 0.45,
    }));
    svg.appendChild(svgEl("circle", { cx: resetX, cy: yOf(endPct5), r: 3.5, fill: stroke5 }));
    svg.appendChild(svgEl("text", {
      x: resetNearRight ? resetX : labelsClose ? resetX + 6 : resetX,
      y: pad.top - 6,
      "text-anchor": resetNearRight ? "end" : labelsClose ? "start" : "middle",
      fill: "var(--accent-charge)", "font-size": 10.5, "font-weight": 700,
    }, `Resets ${formatTime(fc5.reset_ts)}`));
  }

  if (fcWk) {
    const wkEndTs = Math.min(fcWk.reset_ts, tEnd);
    const wkEndY = yOf(evalWeekly(wkEndTs));
    const wkEndColor = fcWk.will_run_out ? "var(--accent-peach)" : "var(--accent-mauve)";
    const wkEndLabel = fcWk.will_run_out && fcWk.runout_ts
      ? `0% · ${formatSmartTime(fcWk.runout_ts, nowTs)}`
      : `${Math.round(fcWk.projected_end_pct)}% · ${formatSmartTime(fcWk.reset_ts, nowTs)}`;
    const endX = xOf(wkEndTs);
    const pillW = Math.max(76, wkEndLabel.length * 6.5 + 16);
    const pillH = 20;
    const pillX = Math.max(pad.left + 4, endX - pillW - 9);
    const pillY = Math.max(pad.top + 2, Math.min(H - pad.bottom - pillH - 2, wkEndY - pillH / 2));

    svg.appendChild(svgEl("rect", {
      x: pillX.toFixed(1), y: pillY.toFixed(1), width: pillW.toFixed(1), height: pillH,
      rx: 6, fill: "var(--surface)", stroke: wkEndColor, "stroke-width": 1, "stroke-opacity": 0.45,
    }));
    svg.appendChild(svgEl("text", {
      x: (pillX + pillW / 2).toFixed(1), y: (pillY + 13.5).toFixed(1),
      "text-anchor": "middle", fill: wkEndColor, "font-size": 10.5, "font-weight": 700,
    }, wkEndLabel));
    svg.appendChild(svgEl("circle", { cx: endX, cy: wkEndY, r: 4, fill: wkEndColor }));
  }

  const tickStepH = totalSpan <= 8 * 3600 ? 1 : totalSpan <= 16 * 3600 ? 2 : 6;
  const startDt = new Date(tStart * 1000);
  const firstTick = new Date(
    startDt.getFullYear(),
    startDt.getMonth(),
    startDt.getDate(),
    Math.ceil(startDt.getHours() / tickStepH) * tickStepH,
    0,
    0
  );
  if (firstTick.getTime() / 1000 <= tStart + tickStepH * 600) {
    firstTick.setHours(firstTick.getHours() + tickStepH);
  }
  for (let d = new Date(firstTick); d.getTime() / 1000 < tEnd - tickStepH * 600; d.setHours(d.getHours() + tickStepH)) {
    const ts = Math.round(d.getTime() / 1000);
    const tx = xOf(ts);
    if (tx < pad.left + 20 || tx > W - pad.right - 20) continue;
    const isMidnight = d.getHours() === 0;
    svg.appendChild(svgEl("text", {
      x: tx.toFixed(1), y: H - 6, "text-anchor": "middle",
      class: "chart-axis-text", "font-weight": isMidnight ? 700 : null,
    }, isMidnight ? shortDateFmt.format(d) : `${String(d.getHours()).padStart(2, "0")}:00`));
  }

  const hoverLine = svgEl("line", { x1: 0, y1: pad.top, x2: 0, y2: H - pad.bottom, class: "chart-hover-line", visibility: "hidden" });
  const overlay = svgEl("rect", { x: pad.left, y: pad.top, width: pw, height: ph, fill: "transparent", style: "cursor: crosshair;" });
  svg.append(hoverLine, overlay);

  overlay.addEventListener("pointermove", (e) => {
    const rect = svg.getBoundingClientRect();
    const rel = Math.max(0, Math.min(1, (((e.clientX - rect.left) / rect.width) * W - pad.left) / pw));
    const ts = Math.round(tStart + rel * totalSpan);
    const x = xOf(ts);
    hoverLine.setAttribute("x1", x);
    hoverLine.setAttribute("x2", x);
    hoverLine.setAttribute("visibility", "visible");

    const v5 = eval5h(ts);
    const vWk = evalWeekly(ts);
    const lines = [formatDateTime(ts) + (ts > nowTs ? " (proj.)" : "")];
    if (v5 != null) lines.push(`5-Hour: ${v5.toFixed(0)}%`);
    if (vWk != null) lines.push(`Weekly: ${vWk.toFixed(0)}%`);
    tooltip.textContent = lines.join("\n");
    tooltip.hidden = false;
    positionTooltip(tooltip, wrap, e.clientX, 8);
  });

  overlay.addEventListener("pointerleave", () => {
    hoverLine.setAttribute("visibility", "hidden");
    tooltip.hidden = true;
  });

  const formatPace = (secs, fallback) => (secs ? `${Math.round(secs / 3600)}h pace` : fallback);
  const notes = [];
  if (fc5) {
    const pace5 = formatPace(fc5.burn_window_s, "5h pace");
    notes.push(
      fc5.will_run_out && fc5.runout_ts
        ? `5h · ${fc5.burn_pct_per_hr.toFixed(1)}%/hr (${pace5}) → 0% ~${formatTime(fc5.runout_ts)} · ↻ ${formatTime(fc5.reset_ts)}`
        : `5h · ${fc5.burn_pct_per_hr.toFixed(1)}%/hr (${pace5}) → ~${Math.round(fc5.projected_end_pct)}% · ↻ ${formatTime(fc5.reset_ts)}`
    );
  }
  if (fcWk) {
    const paceWk = formatPace(fcWk.burn_window_s, "24h pace");
    notes.push(
      fcWk.will_run_out && fcWk.runout_ts
        ? `7d · ${(fcWk.burn_pct_per_hr * 24).toFixed(1)}%/d (${paceWk}) → 0% ~${formatDateTime(fcWk.runout_ts)} · ↻ ${formatDateTime(fcWk.reset_ts)}`
        : `7d · ${(fcWk.burn_pct_per_hr * 24).toFixed(1)}%/d (${paceWk}) → ~${Math.round(fcWk.projected_end_pct)}% · ↻ ${formatDateTime(fcWk.reset_ts)}`
    );
  }
  for (const n of notes) {
    const d = document.createElement("div");
    d.textContent = n;
    summaryEl.appendChild(d);
  }
}

// --- Data loading (static pre-generated JSON, with fallback to /api/dashboard) ---

async function loadDashboard({ animate = false } = {}) {
  const range = encodeURIComponent(state.range);
  try {
    let resp = await fetch(`/data/dashboard-${range}.json`, { cache: "no-store" });
    const isStatic = resp.ok;
    if (!resp.ok) {
      resp = await fetch(`/api/dashboard?range=${range}`, { cache: "no-store" });
    }
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();

    const applyData = () => {
      state.data = data;

      const jsonLink = document.getElementById("btn-export-json");
      if (isStatic) {
        jsonLink.href = `/data/dashboard-${range}.json`;
        jsonLink.download = `cadence-${state.range}.json`;
      } else {
        jsonLink.href = `/api/export?format=json&range=${range}`;
      }

      renderOverview(data);
      renderSecondaryKPIs(data);
      renderTimeline(data);
      renderWellbeingView(data);
      renderAIUsageView(data);
      renderTables(data);

      if (data.stats) {
        const updated = data.generated_ts ? `Updated ${formatTime(data.generated_ts)} · ` : "";
        document.getElementById("menu-db-info").textContent =
          `${updated}${data.stats.total_samples.toLocaleString()} samples`;
      }
    };

    if (animate) {
      runViewTransition(applyData, "data-refresh");
    } else {
      applyData();
    }
  } catch (err) {
    console.error("Dashboard load error:", err);
  }
}

function initControls() {
  const initialRange = parseRouteFromLocation().range;
  if (initialRange !== state.range) {
    state.range = initialRange;
    document.querySelectorAll(".range-btn").forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.range === state.range))
    );
  }

  document.querySelectorAll(".range-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.range === state.range) return;
      state.range = btn.dataset.range;
      document.querySelectorAll(".range-btn").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      updateBrowserUrl({ replace: true });
      loadDashboard({ animate: true });
    });
  });

  document.querySelectorAll("[data-jump-view]").forEach((card) => {
    card.addEventListener("click", () => selectViewByName(card.dataset.jumpView));
    card.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        selectViewByName(card.dataset.jumpView);
      }
    });
  });

  document.querySelectorAll(".filter-pill[data-filter]").forEach((pill) => {
    pill.addEventListener("click", () => {
      if (pill.dataset.filter === state.sessionsFilter) return;
      state.sessionsFilter = pill.dataset.filter;
      document.querySelectorAll(".filter-pill[data-filter]").forEach((p) => p.setAttribute("aria-pressed", String(p === pill)));
      if (state.data) {
        runViewTransition(() => renderTables(state.data), "data-refresh");
      }
    });
  });

  document.getElementById("btn-export-csv").addEventListener("click", () => {
    hideAppMenu();
    if (!state.data?.sessions) return;
    const header = ["id", "kind", "charged_while_asleep", "start_iso", "end_iso", "start_pct", "end_pct", "delta_pct", "active_s", "sleep_s", "avg_power_w", "peak_power_w"];
    const rows = state.data.sessions.map((s) => [
      s.id,
      s.kind,
      Boolean(s.charged_while_asleep),
      new Date(s.start_ts * 1000).toISOString(),
      new Date(s.end_ts * 1000).toISOString(),
      s.start_pct,
      s.end_pct,
      s.delta_pct,
      s.active_s ?? "",
      s.sleep_s ?? "",
      s.avg_power_w ?? "",
      s.peak_power_w ?? "",
    ].join(","));
    const blob = new Blob([[header.join(","), ...rows].join("\n") + "\n"], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `cadence-${state.range}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  document.getElementById("btn-refresh").addEventListener("click", async () => {
    hideAppMenu();
    await loadDashboard();
    showToast("Refreshed data");
  });
}

initThemeToggle();
initDialogFallback();
initViewTabs();
initControls();
loadDashboard();
