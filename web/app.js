// Battery Tracker — Calm historical runtime & charging tracker (Catppuccin Latte/Mocha)

const SVG_NS = "http://www.w3.org/2000/svg";

const state = {
  range: "7d",
  view: "overview",
  sessionsFilter: "all",
  showPower: false,
  data: null,
  lastSessionsSig: "",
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

function formatHourRange(h) {
  if (h == null) return "—";
  const pad = (n) => String(n % 24).padStart(2, "0");
  return `${pad(h)}:00–${pad(h + 1)}:00`;
}

function svgEl(tag, attrs = {}, text = null) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v != null) el.setAttribute(k, String(v));
  }
  if (text != null) el.textContent = text;
  return el;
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
    const menu = document.getElementById("app-menu");
    if (menu && typeof menu.hidePopover === "function") {
      try { menu.hidePopover(); } catch (_) {}
    }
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
    // Fallback for browsers supporting startViewTransition(cb) without types object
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
const VIEW_ORDER = ["overview", "charging", "sessions"];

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
  }

  function selectTab(tab, { focusTab = false, focusHeadingId = null, animate = true } = {}) {
    if (tab.dataset.view === state.view) return;
    const prevIdx = VIEW_ORDER.indexOf(state.view);
    const nextIdx = VIEW_ORDER.indexOf(tab.dataset.view);
    const direction = nextIdx >= prevIdx ? "forward" : "backward";

    const finalizeFocus = () => {
      if (focusTab) tab.focus();
      else if (focusHeadingId) document.getElementById(focusHeadingId)?.focus();
    };

    if (!animate) {
      applyTab(tab);
      finalizeFocus();
      return;
    }

    const vt = runViewTransition(() => applyTab(tab), direction);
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
}

// --- Render Overview (purely historical battery life & charging speed) ---

const ICONS = {
  // Stopwatch / actual run
  clock: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><circle cx="10" cy="10.5" r="6.5" fill="none" stroke="currentColor" stroke-width="1.7"/><path d="M10 7v3.8l2.5 1.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  // Full 100% battery
  fullBattery: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><rect x="2" y="5.5" width="13.5" height="9" rx="2" fill="none" stroke="currentColor" stroke-width="1.6"/><rect x="4.5" y="8" width="8.5" height="4" rx="0.8" fill="currentColor"/><path d="M17.5 8.2v3.6" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  // Power draw / activity wave
  watts: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><path d="M2.5 10h3l2-5 3 10 2-5h5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  // Peak arrow up-right
  peak: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><path d="M4.5 14.5l4-4 3 2.5 4.5-6.5M12.5 6.5H16V10" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  // Plug / typical charge window
  plug: `<svg class="meta-icon" viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><path d="M7.5 3v4M12.5 3v4M5.5 7h9v2.8a4.5 4.5 0 0 1-9 0V7ZM10 14.3V17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`,
  // Session row icons
  rowBattery: `<svg viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><rect x="2.5" y="6" width="12.5" height="8" rx="1.8" fill="none" stroke="currentColor" stroke-width="1.7"/><path d="M17 8.4v3.2" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`,
  rowBolt: `<svg viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><path d="M11 3L5 11h4.5l-.5 6 6-8h-4.5z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>`,
  rowMoon: `<svg viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><path d="M15.8 12.2A6.2 6.2 0 0 1 7.8 4.2a6.4 6.4 0 1 0 8 8Z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>`,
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

function renderOverview(data) {
  const bl = data.kpis.battery_life;
  const ch = data.kpis.charging;
  const upower = data.upower || {};
  const hasCap = upower.charge_threshold_enabled === "yes";

  // Card 1: Battery Life (healthy 80->20% primary when threshold is enabled)
  const mainEl = document.getElementById("ov-battery-main");
  const unitEl = document.getElementById("ov-battery-unit");
  const metaEl = document.getElementById("ov-battery-meta");

  if (hasCap && bl.avg_80_to_20_s) {
    mainEl.textContent = formatDuration(bl.avg_80_to_20_s);
    unitEl.textContent = "80 → 20%";
    unitEl.title = "Healthy usable screen-on range (80% to 20%)";
    renderMetaItems(metaEl, [
      { icon: "clock", value: bl.avg_session_active_s ? formatDuration(bl.avg_session_active_s) : null, title: "In practice — average active run between charges" },
      { icon: "fullBattery", value: bl.avg_full_runtime_s ? formatDuration(bl.avg_full_runtime_s) : null, title: "Theoretical max — 100% to 0% awake" },
      { icon: "watts", value: bl.avg_discharge_w != null ? `${bl.avg_discharge_w.toFixed(1)} W` : null, title: "Average awake power draw" },
    ]);
  } else {
    mainEl.textContent = formatDuration(bl.avg_full_runtime_s);
    unitEl.textContent = bl.avg_full_runtime_s ? "100 → 0%" : "";
    unitEl.title = "Theoretical full-charge awake runtime";
    renderMetaItems(metaEl, [
      { icon: "clock", value: bl.avg_session_active_s ? formatDuration(bl.avg_session_active_s) : null, title: "In practice — average active run between charges" },
      { icon: "fullBattery", value: bl.avg_80_to_20_s ? formatDuration(bl.avg_80_to_20_s) : null, title: "Healthy usable range (80% to 20%)" },
      { icon: "watts", value: bl.avg_discharge_w != null ? `${bl.avg_discharge_w.toFixed(1)} W` : null, title: "Average awake power draw" },
    ]);
  }

  // Card 2: Charging
  const chMain = document.getElementById("ov-charge-main");
  const chUnit = document.getElementById("ov-charge-unit");
  const chMeta = document.getElementById("ov-charge-meta");

  if (ch.avg_charge_w != null) {
    chMain.textContent = `${ch.avg_charge_w.toFixed(0)} W`;
    chUnit.textContent = ch.avg_charge_pct_per_hr != null ? `${ch.avg_charge_pct_per_hr.toFixed(0)}%/hr` : "";
    chUnit.title = "Average awake charging speed";
  } else if (ch.avg_charge_pct_per_hr != null) {
    chMain.textContent = `${ch.avg_charge_pct_per_hr.toFixed(0)}%/hr`;
    chUnit.textContent = "";
  } else {
    chMain.textContent = "—";
    chUnit.textContent = "";
  }

  renderMetaItems(chMeta, [
    { icon: "clock", value: ch.est_20_to_80_s ? formatDuration(ch.est_20_to_80_s) : null, title: "Estimated 20% → 80% charge time" },
    { icon: "peak", value: ch.peak_charge_w != null ? `${ch.peak_charge_w.toFixed(0)} W` : null, title: "Peak charging wattage" },
    {
      icon: "plug",
      value: ch.avg_plug_in_pct != null && ch.avg_unplug_pct != null
        ? `${ch.avg_plug_in_pct.toFixed(0)} → ${ch.avg_unplug_pct.toFixed(0)}%`
        : null,
      title: "Typical plug-in to unplug battery level",
    },
  ]);
}

function renderRecentSessions(data) {
  const mount = document.getElementById("recent-sessions-list");
  const sessions = (data.sessions || []).slice(0, 5);
  mount.replaceChildren();

  if (!sessions.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "No sessions yet in this range.";
    mount.appendChild(empty);
    return;
  }

  for (const s of sessions) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "session-row-btn";
    btn.addEventListener("click", () => openSessionDialog(s));

    const iconWrap = document.createElement("span");
    const kindClass = s.charged_while_asleep ? "asleep" : s.kind;
    iconWrap.className = `row-icon ${kindClass}`;
    iconWrap.innerHTML = s.charged_while_asleep
      ? ICONS.rowMoon
      : s.kind === "charge"
        ? ICONS.rowBolt
        : ICONS.rowBattery;

    const mid = document.createElement("div");
    const main = document.createElement("div");
    main.className = "row-main tabular";
    const label = s.kind === "charge"
      ? (s.charged_while_asleep ? "Charged while asleep" : "Charged")
      : "On battery";
    main.textContent = `${label} · ${s.start_pct.toFixed(0)}% → ${s.end_pct.toFixed(0)}%`;

    const sub = document.createElement("div");
    sub.className = "row-sub tabular";
    sub.textContent = `${formatDateTime(s.start_ts)}${s.ongoing ? " – now" : ` – ${formatTime(s.end_ts)}`}`;
    mid.append(main, sub);

    const right = document.createElement("div");
    right.className = "row-metric tabular";
    if (s.kind === "discharge") {
      right.textContent = `${formatDuration(s.active_s)} active`;
      const rsub = document.createElement("div");
      rsub.className = "row-sub";
      rsub.textContent = s.avg_power_w ? `${s.avg_power_w.toFixed(1)} W avg` : "";
      right.appendChild(rsub);
    } else if (s.charged_while_asleep) {
      right.textContent = `+${s.delta_pct.toFixed(0)}%`;
      const rsub = document.createElement("div");
      rsub.className = "row-sub";
      rsub.textContent = s.min_avg_power_w ? `≥ ${s.min_avg_power_w} W` : formatDuration(s.duration_s);
      right.appendChild(rsub);
    } else {
      right.textContent = s.avg_power_w ? `${s.avg_power_w.toFixed(0)} W` : formatDuration(s.active_s || s.duration_s);
      const rsub = document.createElement("div");
      rsub.className = "row-sub";
      rsub.textContent = [
        formatDuration(s.active_s || s.duration_s),
        s.pct_per_hr ? `${s.pct_per_hr.toFixed(0)}%/hr` : null,
      ].filter(Boolean).join(" · ");
      right.appendChild(rsub);
    }

    const chev = document.createElement("span");
    chev.className = "row-chevron";
    chev.setAttribute("aria-hidden", "true");
    chev.textContent = "›";

    btn.append(iconWrap, mid, right, chev);
    mount.appendChild(btn);
  }
}

// --- Render Secondary KPIs (Charging & Sessions Views) ---

function renderSecondaryKPIs(data) {
  const bl = data.kpis.battery_life;
  const ch = data.kpis.charging;

  document.getElementById("chg-avg-w").textContent =
    ch.avg_charge_w != null ? `${ch.avg_charge_w.toFixed(1)} W` : "—";
  document.getElementById("chg-avg-sub").textContent = [
    ch.avg_charge_pct_per_hr != null ? `${ch.avg_charge_pct_per_hr.toFixed(0)}%/hr` : null,
    ch.peak_charge_w != null ? `Peak ${ch.peak_charge_w.toFixed(0)} W` : null,
  ].filter(Boolean).join(" · ") || "No awake charges in range";

  document.getElementById("chg-range").textContent =
    ch.avg_plug_in_pct != null && ch.avg_unplug_pct != null
      ? `${ch.avg_plug_in_pct.toFixed(0)}% → ${ch.avg_unplug_pct.toFixed(0)}%`
      : "—";
  document.getElementById("chg-range-sub").textContent = ch.est_20_to_80_s
    ? `~${formatDuration(ch.est_20_to_80_s)} for 20% → 80%`
    : "Average plug-in to unplug";

  document.getElementById("chg-peak-hour").textContent = formatHourRange(ch.peak_charge_hour);
  document.getElementById("chg-count-sub").textContent =
    `${ch.total_charges} charges (${ch.awake_charges} awake, ${ch.asleep_charges} asleep)`;

  document.getElementById("hist-usable-life").textContent = formatDuration(bl.avg_80_to_20_s);
  document.getElementById("hist-full-life").textContent =
    bl.avg_full_runtime_s ? `Theoretical 100%→0%: ${formatDuration(bl.avg_full_runtime_s)}` : "—";

  document.getElementById("hist-avg-run").textContent = formatDuration(bl.avg_session_active_s);
  document.getElementById("hist-longest-run").textContent =
    bl.longest_session_active_s ? `Longest: ${formatDuration(bl.longest_session_active_s)}` : "—";

  document.getElementById("hist-sleep-drain").textContent =
    bl.avg_sleep_drain_pct_per_hr != null ? `${bl.avg_sleep_drain_pct_per_hr.toFixed(2)}%/hr` : "—";
  document.getElementById("hist-avg-draw").textContent =
    bl.avg_discharge_w != null ? `Active draw: ${bl.avg_discharge_w.toFixed(1)} W` : "—";
}

// --- Interactive Timeline SVG ---

function renderTimeline(data) {
  const svg = document.getElementById("timeline-svg");
  const tooltip = document.getElementById("timeline-tooltip");
  svg.replaceChildren();

  const pts = data.timeline || [];
  const sleepBands = data.sleep_bands || [];

  const W = 900, H = 245;
  const pad = { top: 14, right: state.showPower ? 46 : 16, bottom: 28, left: 40 };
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
  const maxPower = Math.max(15, ...pts.map((p) => (p.power_w != null ? p.power_w : 0)));
  const powerAxisMax = Math.ceil(maxPower / 10) * 10;

  const xOf = (ts) => pad.left + ((ts - minTs) / (maxTs - minTs)) * plotW;
  const yPct = (pct) => pad.top + (1 - Math.min(100, Math.max(0, pct)) / 100) * plotH;
  const yPow = (w) => pad.top + (1 - Math.min(powerAxisMax, Math.max(0, w)) / powerAxisMax) * plotH;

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
    if (state.showPower) {
      svg.appendChild(svgEl("text", { x: W - pad.right + 8, y: y + 4, "text-anchor": "start", class: "chart-axis-text" }, `${Math.round((pct / 100) * powerAxisMax)}W`));
    }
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

  if (state.showPower) {
    let pPath = "", prevTs = null;
    for (const p of pts) {
      if (p.power_w == null) continue;
      const gap = prevTs != null && ((p.sleep_before_s || 0) >= 60 || p.ts - prevTs >= 1200);
      pPath += `${!pPath || gap ? "M" : "L"}${xOf(p.ts).toFixed(1)},${yPow(p.power_w).toFixed(1)} `;
      prevTs = p.ts;
    }
    if (pPath) {
      svg.appendChild(svgEl("path", {
        d: pPath.trim(), fill: "none", stroke: "var(--accent-mauve)", "stroke-width": 1.6, opacity: 0.85,
      }));
    }
  }

  // X-axis ticks: midnight day markers when multi-day, evenly spaced times for <= 30h
  const multiDay = (maxTs - minTs) > 30 * 3600;
  if (multiDay) {
    const startDate = new Date(minTs * 1000);
    const cur = new Date(startDate.getFullYear(), startDate.getMonth(), startDate.getDate() + 1);
    const ticks = [];
    while (cur.getTime() / 1000 < maxTs) {
      ticks.push(Math.floor(cur.getTime() / 1000));
      cur.setDate(cur.getDate() + 1);
    }
    const step = Math.max(1, Math.ceil(ticks.length / 7));
    for (let i = 0; i < ticks.length; i += step) {
      const ts = ticks[i];
      svg.appendChild(svgEl("text", {
        x: xOf(ts), y: H - 6, "text-anchor": "middle", class: "chart-axis-text",
      }, shortDateFmt.format(new Date(ts * 1000))));
    }
  } else {
    const tickCount = 5;
    for (let i = 0; i <= tickCount; i++) {
      const ts = Math.round(minTs + (i / tickCount) * (maxTs - minTs));
      svg.appendChild(svgEl("text", {
        x: xOf(ts), y: H - 6,
        "text-anchor": i === 0 ? "start" : i === tickCount ? "end" : "middle",
        class: "chart-axis-text",
      }, formatTime(ts)));
    }
  }

  const crosshair = svgEl("line", {
    x1: 0, y1: pad.top, x2: 0, y2: pad.top + plotH,
    stroke: "var(--muted)", "stroke-width": 1, "stroke-dasharray": "3 3", visibility: "hidden",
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

    const rows = [
      ["Level", `${pt.capacity.toFixed(0)}% · ${pt.status}`],
      ["Power", pt.power_w != null ? `${pt.power_w.toFixed(1)} W` : "—"],
    ];
    if (pt.sleep_before_s >= 60) rows.push(["Prior sleep", formatDuration(pt.sleep_before_s)]);
    for (const [k, v] of rows) {
      const r = document.createElement("div");
      r.className = "tooltip-row tabular";
      r.innerHTML = `<span>${k}</span><strong>${v}</strong>`;
      tooltip.appendChild(r);
    }

    tooltip.hidden = false;
    const wr = wrap.getBoundingClientRect();
    const lx = e.clientX - wr.left;
    tooltip.style.left = lx > wr.width * 0.65 ? `${Math.max(8, lx - tooltip.offsetWidth - 14)}px` : `${lx + 14}px`;
    tooltip.style.top = "10px";
  });

  overlay.addEventListener("pointerleave", () => {
    crosshair.setAttribute("visibility", "hidden");
    marker.setAttribute("visibility", "hidden");
    tooltip.hidden = true;
  });
}

// --- 24-Hour Charging Habits Chart ---

function renderHabitsChart(data) {
  const svg = document.getElementById("habits-svg");
  const tooltip = document.getElementById("habits-tooltip");
  const wrap = document.getElementById("habits-wrap");
  svg.replaceChildren();

  const hours = data.hourly_habits || [];
  const W = 430, H = 190;
  const pad = { top: 12, right: 10, bottom: 26, left: 32 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  const maxMin = Math.max(15, ...hours.map((h) => h.minutes || 0));
  const barSlot = plotW / 24;
  const barW = Math.max(6, barSlot - 4);

  for (const frac of [0, 0.5, 1]) {
    const y = pad.top + (1 - frac) * plotH;
    svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: W - pad.right, y2: y, class: "chart-grid-line" }));
    svg.appendChild(svgEl("text", { x: pad.left - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, `${Math.round(maxMin * frac)}m`));
  }

  for (const h of hours) {
    const x = pad.left + h.hour * barSlot + (barSlot - barW) / 2;
    const bh = h.minutes > 0 ? Math.max(4, (h.minutes / maxMin) * plotH) : 0;
    const isAsleep = h.asleep_starts > 0 && h.asleep_starts >= h.starts;
    const fill = h.minutes > 0 ? (isAsleep ? "var(--accent-mauve)" : "var(--accent-charge)") : "var(--border)";

    const rect = svgEl("rect", {
      x, y: bh > 0 ? pad.top + plotH - bh : pad.top + plotH - 2,
      width: barW, height: bh > 0 ? bh : 2, rx: 3, fill,
      opacity: bh > 0 ? 0.92 : 0.65, style: "cursor: pointer;",
    });

    rect.addEventListener("pointerenter", (e) => {
      tooltip.replaceChildren();
      const title = document.createElement("div");
      title.className = "tooltip-title";
      title.textContent = formatHourRange(h.hour);
      const r1 = document.createElement("div");
      r1.className = "tooltip-row tabular";
      r1.innerHTML = `<span>Charges</span><strong>${h.starts} (${h.asleep_starts} asleep)</strong>`;
      const r2 = document.createElement("div");
      r2.className = "tooltip-row tabular";
      r2.innerHTML = `<span>Time</span><strong>${h.minutes.toFixed(0)} min</strong>`;
      tooltip.append(title, r1, r2);
      tooltip.hidden = false;
      const wr = wrap.getBoundingClientRect();
      const lx = e.clientX - wr.left;
      tooltip.style.left = lx > wr.width * 0.55 ? `${Math.max(6, lx - 170)}px` : `${lx + 10}px`;
      tooltip.style.top = "8px";
    });
    rect.addEventListener("pointerleave", () => { tooltip.hidden = true; });
    svg.appendChild(rect);

    if (h.hour % 6 === 0) {
      svg.appendChild(svgEl("text", { x: x + barW / 2, y: H - 6, "text-anchor": "middle", class: "chart-axis-text" }, `${String(h.hour).padStart(2, "0")}:00`));
    }
  }
}

// --- Charge Speed by 10% Band ---

function renderSpeedChart(data) {
  const svg = document.getElementById("speed-svg");
  const tooltip = document.getElementById("speed-tooltip");
  const wrap = document.getElementById("speed-wrap");
  svg.replaceChildren();

  const bands = data.charge_speed_by_band || [];
  const W = 430, H = 190;
  const pad = { top: 12, right: 10, bottom: 26, left: 36 };
  const plotW = W - pad.left - pad.right;
  const plotH = H - pad.top - pad.bottom;

  if (!bands.some((b) => b.avg_w != null)) {
    svg.appendChild(svgEl("text", { x: W / 2, y: H / 2, "text-anchor": "middle", class: "chart-axis-text" }, "No awake charging data yet"));
    return;
  }

  const maxW = Math.ceil(Math.max(20, ...bands.map((b) => b.peak_w || b.avg_w || 0)) / 10) * 10;
  const slot = plotW / bands.length;
  const barW = Math.max(14, slot - 10);

  for (const frac of [0, 0.5, 1]) {
    const y = pad.top + (1 - frac) * plotH;
    svg.appendChild(svgEl("line", { x1: pad.left, y1: y, x2: W - pad.right, y2: y, class: "chart-grid-line" }));
    svg.appendChild(svgEl("text", { x: pad.left - 6, y: y + 4, "text-anchor": "end", class: "chart-axis-text" }, `${Math.round(maxW * frac)}W`));
  }

  bands.forEach((b, i) => {
    const x = pad.left + i * slot + (slot - barW) / 2;
    if (b.peak_w != null) {
      const ph = (b.peak_w / maxW) * plotH;
      svg.appendChild(svgEl("rect", {
        x, y: pad.top + plotH - ph, width: barW, height: ph, rx: 4,
        fill: "var(--accent-charge)", opacity: 0.25,
      }));
    }
    const ah = b.avg_w != null ? Math.max(3, (b.avg_w / maxW) * plotH) : 2;
    const rect = svgEl("rect", {
      x, y: pad.top + plotH - ah, width: barW, height: ah, rx: 4,
      fill: b.avg_w != null ? "var(--accent-charge)" : "var(--border)",
      opacity: b.avg_w != null ? 0.92 : 0.65, style: "cursor: pointer;",
    });
    rect.addEventListener("pointerenter", (e) => {
      tooltip.replaceChildren();
      const title = document.createElement("div");
      title.className = "tooltip-title";
      title.textContent = `Battery ${b.band}`;
      const r1 = document.createElement("div");
      r1.className = "tooltip-row tabular";
      r1.innerHTML = `<span>Avg</span><strong>${b.avg_w != null ? `${b.avg_w.toFixed(1)} W` : "—"}</strong>`;
      const r2 = document.createElement("div");
      r2.className = "tooltip-row tabular";
      r2.innerHTML = `<span>Peak</span><strong>${b.peak_w != null ? `${b.peak_w.toFixed(1)} W` : "—"}</strong>`;
      tooltip.append(title, r1, r2);
      tooltip.hidden = false;
      const wr = wrap.getBoundingClientRect();
      const lx = e.clientX - wr.left;
      tooltip.style.left = lx > wr.width * 0.55 ? `${Math.max(6, lx - 170)}px` : `${lx + 10}px`;
      tooltip.style.top = "8px";
    });
    rect.addEventListener("pointerleave", () => { tooltip.hidden = true; });
    svg.appendChild(rect);

    if (i % 2 === 0) {
      svg.appendChild(svgEl("text", { x: x + barW / 2, y: H - 6, "text-anchor": "middle", class: "chart-axis-text" }, `${b.min_pct}%`));
    }
  });
}

// --- Clean 5-Column Responsive Table ---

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

  document.getElementById("charging-sessions-mount").replaceChildren(
    buildCleanTable(charges, "Charging sessions", "cap-charging-tab")
  );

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

// --- Data loading (static pre-generated JSON, with fallback to /api/dashboard) ---

async function loadDashboard({ animate = false } = {}) {
  const range = encodeURIComponent(state.range);
  try {
    let resp = await fetch(`/data/dashboard-${range}.json`, { cache: "no-store" });
    let isStatic = resp.ok;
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
        jsonLink.download = `battery-tracker-${state.range}.json`;
      } else {
        jsonLink.href = `/api/export?format=json&range=${range}`;
      }

      renderOverview(data);
      renderSecondaryKPIs(data);
      renderTimeline(data);
      renderHabitsChart(data);
      renderSpeedChart(data);

      const sig = JSON.stringify(
        (data.sessions || []).map((s) => [s.id, s.end_ts, s.end_pct, s.active_s, s.avg_power_w])
      ) + `|${state.sessionsFilter}`;
      if (sig !== state.lastSessionsSig) {
        state.lastSessionsSig = sig;
        renderRecentSessions(data);
        renderTables(data);
      }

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
  document.querySelectorAll(".range-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.dataset.range === state.range) return;
      state.range = btn.dataset.range;
      state.lastSessionsSig = "";
      document.querySelectorAll(".range-btn").forEach((b) => b.setAttribute("aria-pressed", String(b === btn)));
      loadDashboard({ animate: true });
    });
  });

  document.getElementById("toggle-power").addEventListener("change", (e) => {
    state.showPower = e.target.checked;
    if (state.data) renderTimeline(state.data);
  });

  document.getElementById("btn-see-all").addEventListener("click", () => {
    selectViewByName("sessions", { focusHeadingId: "sessions-list-heading" });
  });

  document.querySelectorAll(".filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      if (pill.dataset.filter === state.sessionsFilter) return;
      state.sessionsFilter = pill.dataset.filter;
      state.lastSessionsSig = "";
      document.querySelectorAll(".filter-pill").forEach((p) => p.setAttribute("aria-pressed", String(p === pill)));
      if (state.data) {
        runViewTransition(() => renderTables(state.data), "data-refresh");
      }
    });
  });

  document.getElementById("btn-export-csv").addEventListener("click", () => {
    const menu = document.getElementById("app-menu");
    if (menu && typeof menu.hidePopover === "function") {
      try { menu.hidePopover(); } catch (_) {}
    }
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
    a.download = `battery-tracker-${state.range}.csv`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  document.getElementById("btn-refresh").addEventListener("click", async () => {
    const menu = document.getElementById("app-menu");
    if (menu && typeof menu.hidePopover === "function") {
      try { menu.hidePopover(); } catch (_) {}
    }
    state.lastSessionsSig = "";
    await loadDashboard();
    showToast("Refreshed data");
  });
}

initThemeToggle();
initDialogFallback();
initViewTabs();
initControls();
loadDashboard();
