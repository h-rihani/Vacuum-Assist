/*
 * Vacuum Assistant – Lovelace card + sidebar panel.
 * Plain web components, no build step, no dependencies.
 */

const VERSION = "0.1.0";
const WS = "vacuum_assistant/";

const MODES = [
  { id: "vacuum", label: "Vacuum", icon: "mdi:robot-vacuum" },
  { id: "mop", label: "Mop", icon: "mdi:water" },
  { id: "vacuum_and_mop", label: "Vac + Mop", icon: "mdi:layers-triple-outline" },
  { id: "vacuum_then_mop", label: "Vac → Mop", icon: "mdi:arrow-right-bold-outline" },
];
const MOBILE_BREAKPOINT = 600; // card width in px, used by layout: auto
const DEFAULT_MAP_REFRESH_S = 2; // live map refresh; configurable in the integration settings
const WIDE_BREAKPOINT = 1100; // desktop only: rooms | controls | robots side by side
const MODE_LABEL = Object.fromEntries(MODES.map((m) => [m.id, m.label]));

const STATE_INFO = {
  cleaning: { label: "Cleaning", color: "var(--primary-color)" },
  returning: { label: "Returning", color: "var(--primary-color)" },
  docked: { label: "Docked", color: "var(--success-color, #43a047)" },
  idle: { label: "Idle", color: "var(--secondary-text-color)" },
  paused: { label: "Paused", color: "var(--warning-color, #ffa600)" },
  error: { label: "Error", color: "var(--error-color, #db4437)" },
  unavailable: { label: "Unavailable", color: "var(--disabled-text-color, #999)" },
};

// Phases where the countdown runs (charging, paused and stuck freeze it).
const COUNTING_PHASES = ["starting", "active", "washing"];

const PHASE_LABEL = {
  starting: "Starting…",
  active: "Cleaning",
  paused: "Paused",
  stuck: "Stuck – needs help",
  charging: "Charging – resumes automatically",
  washing: "Washing mop",
  finishing: "Finishing…",
};

// ------------------------------------------------------------------ helpers --
const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function fmtClock(sec) {
  sec = Math.max(0, Math.round(sec));
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const mm = String(m).padStart(h ? 2 : 1, "0");
  return h ? `${h}:${mm}:${String(s).padStart(2, "0")}` : `${mm}:${String(s).padStart(2, "0")}`;
}

function fmtDuration(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const h = Math.floor(sec / 3600);
  const m = Math.round((sec % 3600) / 60);
  if (h) return `${h} h ${String(m).padStart(2, "0")} min`;
  return `${Math.max(1, m)} min`;
}

function roomColor(id, alpha = 1) {
  let h = 0;
  for (const c of String(id)) h = (h * 31 + c.charCodeAt(0)) % 360;
  return `hsla(${h}, 60%, 62%, ${alpha})`;
}

function iconHtml(item, size = 28, fallback = "mdi:floor-plan") {
  if (item && item.image) {
    return `<img class="pic" src="${esc(item.image)}" style="width:${size}px;height:${size}px" alt="">`;
  }
  return `<ha-icon icon="${esc((item && item.icon) || fallback)}" style="--mdc-icon-size:${size}px"></ha-icon>`;
}

// One shared subscription per HA connection; all cards/panels listen to it.
const stores = new WeakMap();
function getStore(hass) {
  let store = stores.get(hass.connection);
  if (store) return store;
  store = { state: null, offset: 0, listeners: new Set(), error: null };
  store.listen = (cb) => {
    store.listeners.add(cb);
    if (store.state) cb(store.state);
    return () => store.listeners.delete(cb);
  };
  hass.connection
    .subscribeMessage(
      (state) => {
        store.state = state;
        store.offset = state.now * 1000 - Date.now();
        store.listeners.forEach((cb) => cb(state));
      },
      { type: WS + "subscribe" }
    )
    .catch((err) => {
      store.error = err.message || String(err);
      store.listeners.forEach((cb) => cb(null));
    });
  stores.set(hass.connection, store);
  return store;
}

function jobRemaining(job, store) {
  if (!job) return 0;
  if (job.remaining == null) return null; // nothing to estimate (e.g. zone clean from Valetudo)
  if (!COUNTING_PHASES.includes(job.phase)) return job.remaining;
  const nowSrv = (Date.now() + store.offset) / 1000;
  return Math.max(0, job.remaining - (nowSrv - job.as_of));
}

/** Draw a normalized map. Returns a hit-tester (x, y) => segment|null. */
function drawMap(canvas, map, { fill, label, selected, maxHeight = 520, path = true } = {}) {
  const [minx, miny, maxx, maxy] = map.bounds;
  const w = maxx - minx + 1;
  const h = maxy - miny + 1;
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.parentElement.clientWidth || 400;
  let scale = cssW / w;
  if (h * scale > maxHeight) scale = maxHeight / h;
  canvas.style.width = `${w * scale}px`;
  canvas.style.height = `${h * scale}px`;
  canvas.width = Math.round(w * scale * dpr);
  canvas.height = Math.round(h * scale * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w * scale, h * scale);

  const runs = (arr, color) => {
    ctx.fillStyle = color;
    for (let i = 0; i < arr.length; i += 3) {
      ctx.fillRect((arr[i] - minx) * scale, (arr[i + 1] - miny) * scale, arr[i + 2] * scale + 0.6, scale + 0.6);
    }
  };
  runs(map.floor, "rgba(160,160,160,0.35)");
  for (const seg of map.segments) {
    runs(seg.runs, fill ? fill(seg) : roomColor(seg.id, 0.7));
  }
  if (selected) {
    const seg = map.segments.find((s) => s.id === selected);
    if (seg) runs(seg.runs, "rgba(255,255,255,0.45)");
  }
  runs(map.walls, "rgba(40,40,40,0.9)");

  // robot path (already thinned by the integration)
  if (path && map.paths?.length) {
    ctx.save();
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    const width = Math.max(1, Math.min(3, scale * 0.6));
    const trace = () => {
      ctx.beginPath();
      for (const p of map.paths) {
        if (p.length < 4) continue;
        ctx.moveTo((p[0] - minx) * scale, (p[1] - miny) * scale);
        for (let i = 2; i < p.length; i += 2) ctx.lineTo((p[i] - minx) * scale, (p[i + 1] - miny) * scale);
      }
    };
    // dark outline first so the white line reads on light floors too
    trace();
    ctx.lineWidth = width + 1.5;
    ctx.strokeStyle = "rgba(0,0,0,0.35)";
    ctx.stroke();
    ctx.lineWidth = width;
    ctx.strokeStyle = "rgba(255,255,255,0.9)";
    ctx.stroke();
    ctx.restore();
  }

  ctx.font = "600 12px sans-serif";
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (const seg of map.segments) {
    const text = label ? label(seg) : seg.name;
    if (!text) continue;
    const x = (seg.cx - minx) * scale;
    const y = (seg.cy - miny) * scale;
    const tw = ctx.measureText(text).width + 8;
    ctx.fillStyle = "rgba(0,0,0,0.6)";
    ctx.fillRect(x - tw / 2, y - 9, tw, 18);
    ctx.fillStyle = "#fff";
    ctx.fillText(text, x, y);
  }
  const dot = (p, color, r) => {
    if (!p) return;
    ctx.beginPath();
    ctx.arc((p.x - minx) * scale, (p.y - miny) * scale, r, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 2;
    ctx.stroke();
  };
  dot(map.charger, "#43a047", 5);
  dot(map.robot, "#1e88e5", 7);

  // hit testing index (per segment, y -> [[x0, x1], ...]), built on first click only
  let index = null;
  const buildIndex = () =>
    map.segments.map((seg) => {
      const rows = new Map();
      for (let i = 0; i < seg.runs.length; i += 3) {
        const y = seg.runs[i + 1];
        if (!rows.has(y)) rows.set(y, []);
        rows.get(y).push([seg.runs[i], seg.runs[i] + seg.runs[i + 2] - 1]);
      }
      return [seg, rows];
    });
  return (cssX, cssY) => {
    index = index || buildIndex();
    const px = Math.floor(cssX / scale + minx);
    const py = Math.floor(cssY / scale + miny);
    for (const [seg, rows] of index) {
      const row = rows.get(py);
      if (row && row.some(([a, b]) => px >= a && px <= b)) return seg;
    }
    return null;
  };
}

// ------------------------------------------------------- floor grids ----
const OTHER_FLOOR = "_other"; // layout key for rooms without a (known) floor
const MAX_GRID_COLUMNS = 12;
// Cell shapes for custom grids, width:height. The grid always fills the card width.
const CELL_SHAPES = { "1:1": 1, "4:3": 4 / 3, "3:2": 1.5, "2:1": 2 };
const cellRatio = (shape) => CELL_SHAPES[shape] || 1;
// Preset floor tints (any #rrggbb also works via the custom picker)
const TINTS = ["#2196f3", "#009688", "#4caf50", "#cddc39", "#ffc107", "#ff9800", "#f44336", "#9c27b0"];
const validTint = (c) => (typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c) ? c : null);

/** Rooms grouped by floor, in display order. Shared by the card and its editor. */
function floorGroups(state) {
  const groups = [];
  const floorIds = new Set(state.floors.map((f) => f.id));
  for (const f of state.floors) {
    groups.push({ key: f.id, id: f.id, name: f.name, rooms: state.rooms.filter((r) => r.floor_id === f.id) });
  }
  const other = state.rooms.filter((r) => !r.floor_id || !floorIds.has(r.floor_id));
  if (other.length) groups.push({ key: OTHER_FLOOR, id: "", name: state.floors.length ? "Other" : "", rooms: other });
  return groups.filter((g) => g.rooms.length);
}

/** Smallest row count that gives every room at least one cell. */
function minRows(columns, roomCount) {
  return Math.max(1, Math.ceil(roomCount / Math.max(1, columns)));
}

/**
 * Turn a stored floor layout into a valid grid for the given rooms:
 * columns 1..12, at least one cell per room (rows grow if needed), tiles
 * clamped to the grid, no overlaps, unknown rooms dropped, missing rooms
 * placed in the first free cells. `priorityId` keeps its spot when tiles
 * collide (the tile the user just moved/resized); others make way.
 */
function resolveGrid(layout, roomIds, priorityId = null) {
  const columns = Math.min(MAX_GRID_COLUMNS, Math.max(1, Math.floor(Number(layout?.columns)) || 4));
  let rows = Math.max(Math.floor(Number(layout?.rows)) || 1, minRows(columns, roomIds.length));
  const stored = layout?.tiles || {};
  const occupied = new Set();
  const cellsOf = (t) => {
    const out = [];
    for (let y = t.y; y < t.y + t.h; y++) for (let x = t.x; x < t.x + t.w; x++) out.push(`${x},${y}`);
    return out;
  };
  const fits = (t) =>
    t.x >= 0 && t.y >= 0 && t.x + t.w <= columns && t.y + t.h <= rows && cellsOf(t).every((c) => !occupied.has(c));
  const findFree = (w, h) => {
    for (let y = 0; y + h <= rows; y++) {
      for (let x = 0; x + w <= columns; x++) if (fits({ x, y, w, h })) return { x, y, w, h };
    }
    return null;
  };
  const tiles = {};
  const pending = [];
  const order = priorityId && roomIds.includes(priorityId) ? [priorityId, ...roomIds.filter((id) => id !== priorityId)] : roomIds;
  for (const id of order) {
    const s = stored[id];
    const t = s && {
      x: Math.floor(Number(s.x)),
      y: Math.floor(Number(s.y)),
      w: Math.min(columns, Math.max(1, Math.floor(Number(s.w)) || 1)),
      h: Math.max(1, Math.floor(Number(s.h)) || 1),
    };
    if (t && Number.isFinite(t.x) && Number.isFinite(t.y) && fits(t)) {
      cellsOf(t).forEach((c) => occupied.add(c));
      tiles[id] = t;
    } else {
      pending.push(id);
    }
  }
  for (const id of pending) {
    const s = stored[id];
    const w = Math.min(columns, Math.max(1, Math.floor(Number(s?.w)) || 1));
    const h = Math.max(1, Math.floor(Number(s?.h)) || 1);
    let t = findFree(w, h) || findFree(1, 1);
    while (!t) {
      rows += 1; // only when big tiles leave no single free cell
      t = findFree(1, 1);
    }
    cellsOf(t).forEach((c) => occupied.add(c));
    tiles[id] = t;
  }
  const grid = { columns, rows, tiles };
  if (layout?.shape && layout.shape !== "1:1" && CELL_SHAPES[layout.shape]) grid.shape = layout.shape;
  return grid;
}

/** Inline style for a grid container; cells keep the given shape (square by default). */
function gridStyle(columns, rows, shape) {
  const ratio = Math.round(columns * cellRatio(shape) * 1000) / 1000;
  return `grid-template-columns:repeat(${columns},minmax(0,1fr));grid-template-rows:repeat(${rows},minmax(0,1fr));aspect-ratio:${ratio}/${rows}`;
}

function tileStyle(t) {
  return `grid-column:${t.x + 1} / span ${t.w};grid-row:${t.y + 1} / span ${t.h}`;
}

const BASE_CSS = `
  :host { display: block; }
  * { box-sizing: border-box; }
  button { font: inherit; color: inherit; cursor: pointer; }
  button:disabled { cursor: default; opacity: .45; }
  .pic { border-radius: 8px; object-fit: cover; }
  .btn { border: 1px solid var(--divider-color); background: var(--card-background-color, #fff);
         border-radius: 10px; padding: 6px 12px; display: inline-flex; align-items: center; gap: 6px; }
  .btn.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: transparent; }
  .btn.danger { color: var(--error-color, #db4437); }
  .btn ha-icon { --mdc-icon-size: 18px; }
  .icon-btn { border: none; background: none; padding: 6px; border-radius: 50%; display: inline-flex; }
  .icon-btn:hover { background: var(--secondary-background-color); }
  .muted { color: var(--secondary-text-color); font-size: .85em; }
  .err { color: var(--error-color, #db4437); padding: 8px 16px; }
  .map-wrap { width: 100%; display: flex; justify-content: center; }
  canvas { touch-action: manipulation; }
  table { border-collapse: collapse; width: 100%; font-size: .9em; }
  th, td { text-align: left; padding: 4px 6px; border-bottom: 1px solid var(--divider-color); }
`;

// =============================================================== THE CARD ====
class VacuumAssistantCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._state = null;
    this._error = null;
    this._modal = null;
  }

  static getStubConfig() {
    return { title: "Cleaning" };
  }

  static getConfigElement() {
    return document.createElement("vacuum-assistant-card-editor");
  }

  setConfig(config) {
    this._config = { robots: {}, ...config };
    this._render();
  }

  getCardSize() {
    return 8;
  }

  // Sections dashboards: fill the whole section width (HA 2024.11+)
  getGridOptions() {
    return { columns: "full", rows: "auto", min_columns: 6 };
  }

  // Same for HA 2024.3 – 2024.10 (older sections API)
  getLayoutOptions() {
    return { grid_columns: "full", grid_rows: "auto", grid_min_columns: 2 };
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first && this.isConnected) this._subscribe();
  }

  connectedCallback() {
    if (this._hass) this._subscribe();
    this._timer = setInterval(() => this._tick(), 1000);
    this._resize = new ResizeObserver(() => {
      const before = this._layoutClass();
      this._width = this.clientWidth;
      if (this._layoutClass() !== before) this._render();
    });
    this._resize.observe(this);
  }

  /** Layout plus "wide" (desktop with room for three columns). */
  _layoutClass() {
    const layout = this._layout();
    const wide = layout === "desktop" && (this._width || this.clientWidth || 0) >= WIDE_BREAKPOINT;
    return wide ? "desktop wide" : layout;
  }

  /** "mobile" or "desktop": from the config, or (auto) from the card's own width. */
  _layout() {
    const wanted = this._config?.layout || "auto";
    if (wanted === "mobile" || wanted === "desktop") return wanted;
    return (this._width || this.clientWidth || 0) < MOBILE_BREAKPOINT ? "mobile" : "desktop";
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    if (this._resize) this._resize.disconnect();
    this._resize = null;
    if (this._unsub) this._unsub();
    this._unsub = null;
    this._closeModal();
  }

  _subscribe() {
    if (this._unsub) return;
    this._store = getStore(this._hass);
    this._unsub = this._store.listen((state) => {
      this._state = state;
      this._render();
    });
  }

  async _ws(msg) {
    try {
      this._error = null;
      return await this._hass.callWS(msg);
    } catch (err) {
      this._error = err.message || String(err);
      this._render();
      clearTimeout(this._errTimer);
      this._errTimer = setTimeout(() => {
        this._error = null;
        this._render();
      }, 8000);
      return null;
    }
  }

  // ------------------------------------------------------------- actions ---
  _setSelection(patch) {
    const sel = { ...this._state.selection, ...patch };
    this._state = { ...this._state, selection: sel }; // optimistic
    this._render();
    this._ws({ type: WS + "set_selection", ...patch });
  }

  _onClick(ev) {
    const el = ev.composedPath().find((n) => n.dataset && n.dataset.action);
    if (!el || el.disabled) return;
    const { action, id } = el.dataset;
    const s = this._state;
    switch (action) {
      case "room": {
        const rooms = new Set(s.selection.rooms);
        rooms.has(id) ? rooms.delete(id) : rooms.add(id);
        this._setSelection({ rooms: [...rooms] });
        break;
      }
      case "floor": {
        const ids = s.rooms.filter((r) => (r.floor_id || "") === id && !this._robot(r.robot_id)?.busy).map((r) => r.id);
        const rooms = new Set(s.selection.rooms);
        const all = ids.every((r) => rooms.has(r));
        ids.forEach((r) => (all ? rooms.delete(r) : rooms.add(r)));
        this._setSelection({ rooms: [...rooms] });
        break;
      }
      case "mode":
        this._setSelection({ mode: id });
        break;
      case "passes":
        this._setSelection({ passes: Number(id) });
        break;
      case "clear":
        this._setSelection({ rooms: [] });
        break;
      case "last":
        this._ws({ type: WS + "use_last" });
        break;
      case "start":
        this._ws({ type: WS + "start" });
        break;
      case "pause":
      case "resume":
      case "stop": {
        if (action === "stop" && !confirm("Stop cleaning and send the robot(s) back to the dock?")) return;
        const msg = { type: WS + "control", action };
        if (id) msg.robot_id = id;
        this._ws(msg);
        break;
      }
      case "map":
        this._openMap(id);
        break;
      case "stats":
        this._openStats(id);
        break;
      case "more-info":
        // HA opens its standard more-info dialog for the vacuum entity
        this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId: id }, bubbles: true, composed: true }));
        break;
    }
  }

  _robot(id) {
    return this._state?.robots.find((r) => r.id === id);
  }

  // ------------------------------------------------------------ rendering ---
  _tick() {
    if (!this._state) return;
    this.shadowRoot.querySelectorAll("[data-countdown]").forEach((el) => {
      const robot = this._robot(el.dataset.countdown);
      if (!robot?.job) return;
      const left = jobRemaining(robot.job, this._store);
      el.textContent = left == null ? "" : fmtClock(left);
    });
    // Progress bars live here (not in the HTML) so server pushes during a job
    // don't change the markup and trigger a full re-render.
    this.shadowRoot.querySelectorAll("[data-bar]").forEach((el) => {
      const job = this._robot(el.dataset.bar)?.job;
      if (!job) return;
      let pct;
      if (job.progress == null && !job.predicted) {
        el.style.width = "0%"; // no estimate: empty bar
        return;
      }
      if (job.progress != null) {
        pct = job.progress * 100;
      } else {
        const counting = COUNTING_PHASES.includes(job.phase);
        const elapsed = job.active_seconds + (counting ? (Date.now() + this._store.offset) / 1000 - job.as_of : 0);
        pct = (100 * elapsed) / Math.max(1, job.predicted);
      }
      el.style.width = `${Math.min(100, Math.max(0, pct))}%`;
    });
    const total = this.shadowRoot.querySelector("[data-total-countdown]");
    if (total) {
      const left = this._state.robots.filter((r) => r.job).map((r) => jobRemaining(r.job, this._store));
      const max = Math.max(0, ...left.filter((x) => x != null));
      total.textContent = fmtClock(max);
    }
  }

  _render() {
    if (!this._config) return;
    const root = this.shadowRoot;
    if (!root.querySelector("ha-card")) {
      root.innerHTML = `<style>${BASE_CSS}${CARD_CSS}</style><ha-card><div class="content"></div></ha-card>`;
      root.querySelector("ha-card").addEventListener("click", (e) => this._onClick(e));
    }
    const content = root.querySelector(".content");
    const layout = this._layoutClass();
    content.className = `content ${layout}`;
    const s = this._state;
    if (!s) {
      const err = this._store?.error;
      this._html = null;
      content.innerHTML = `${this._titleHtml() ? `<div class="header">${this._titleHtml()}</div>` : ""}
        <div class="${err ? "err" : "muted pad"}">${esc(err || "Loading…")}</div>`;
      return;
    }
    const html = `
      ${this._renderHeader(s)}
      ${this._error ? `<div class="err">${esc(this._error)}</div>` : ""}
      <div class="layout">
        <div class="col-rooms">${this._renderRooms(s)}</div>
        <div class="col-side">
          ${this._renderControls(s)}
          ${this._config.show_robots === false ? "" : this._renderRobots(s)}
        </div>
      </div>`;
    // Skip the DOM rebuild when nothing visible changed (e.g. the server echo
    // of an optimistic selection, or a push that only moved the countdown).
    if (html !== this._html) {
      this._html = html;
      content.innerHTML = html;
    }
    this._tick();
  }

  _titleHtml() {
    const title = (this._config.title || "").trim();
    return title ? `<span class="title">${esc(title)}</span>` : "";
  }

  _renderHeader(s) {
    const anyJob = s.robots.some((r) => r.job);
    const allPaused = anyJob && s.robots.filter((r) => r.job).every((r) => r.job.phase === "paused");
    return `<div class="header">
      ${this._titleHtml()}
      <span class="spacer"></span>
      ${anyJob ? `<span class="total"><ha-icon icon="mdi:timer-sand"></ha-icon><b data-total-countdown></b></span>
        <button class="icon-btn" data-action="${allPaused ? "resume" : "pause"}" title="${allPaused ? "Resume all" : "Pause all"}">
          <ha-icon icon="${allPaused ? "mdi:play" : "mdi:pause"}"></ha-icon></button>
        <button class="icon-btn" data-action="stop" title="Stop all & return to dock"><ha-icon icon="mdi:home-import-outline"></ha-icon></button>` : ""}
      <button class="icon-btn" data-action="last" title="Repeat last job" ${s.last_used ? "" : "disabled"}>
        <ha-icon icon="mdi:history"></ha-icon></button>
    </div>`;
  }

  _renderRooms(s) {
    if (!s.rooms.length) {
      return `<div class="muted pad">No rooms mapped yet. Open <b>Vacuum Assistant</b> in the sidebar to map Valetudo segments to rooms.</div>`;
    }
    const selected = new Set(s.selection.rooms);
    const multiRobot = s.robots.length > 1;
    const layoutKey = this._layout(); // "mobile" | "desktop"
    const roomButton = (room, tile, ratio = 1) => {
      const robot = this._robot(room.robot_id);
      const busy = robot?.busy;
      const running = robot?.job?.rooms.includes(room.id);
      // bigger tiles get bigger icons; sizes are in cell widths (a cell is 1 wide, 1/ratio high)
      const side = tile ? Math.min(tile.w, tile.h / ratio) : 1;
      const iconSize = tile
        ? Math.round(Math.min(64, Math.max(20, 30 + 12 * (side - 1))))
        : layoutKey === "mobile" ? 24 : 30;
      // clearly wider than tall: icon beside the name so short cells don't clip
      const flat = tile && (tile.w * ratio) / tile.h >= 1.5;
      return `<button class="room ${selected.has(room.id) ? "sel" : ""} ${running ? "running" : ""} ${flat ? "flat" : ""}"
          data-action="room" data-id="${esc(room.id)}" ${busy ? "disabled" : ""}
          ${tile ? `style="${tileStyle(tile)}"` : ""}
          title="${busy ? `${esc(robot.name)} is busy` : esc(room.name)}">
        ${iconHtml(room, iconSize)}
        <span class="name">${esc(room.name)}</span>
        ${multiRobot && robot ? `<span class="robot-tag">${esc(robot.name)}</span>` : ""}
      </button>`;
    };
    return floorGroups(s)
      .map((g) => {
        const layout = this._config.floor_layouts?.[g.key]?.[layoutKey];
        let body;
        if (layout) {
          const grid = resolveGrid(layout, g.rooms.map((r) => r.id));
          const ratio = cellRatio(grid.shape);
          body = `<div class="rooms grid" style="${gridStyle(grid.columns, grid.rows, grid.shape)}">${g.rooms
            .map((room) => roomButton(room, grid.tiles[room.id], ratio))
            .join("")}</div>`;
        } else {
          body = `<div class="rooms">${g.rooms.map((room) => roomButton(room, null)).join("")}</div>`;
        }
        const tint = validTint(this._config.floor_tints?.[g.key]);
        return `<div class="floor ${tint ? "tinted" : ""}" ${tint ? `style="--tint:${tint}"` : ""}>
          ${g.name ? `<button class="floor-title" data-action="floor" data-id="${esc(g.id)}">${esc(g.name)}</button>` : ""}
          ${body}</div>`;
      })
      .join("");
  }

  _renderControls(s) {
    const sel = s.selection;
    const est = s.estimate;
    const hasRooms = sel.rooms.length > 0;
    const plans = Object.entries(est.robots || {});
    const maxPasses = Math.max(1, Math.min(3, ...s.robots.map((r) => r.max_passes || 1)));
    const lines = plans
      .map(([rid, p]) => {
        const robot = this._robot(rid);
        const fallback = p.mode !== sel.mode ? ` · uses ${esc(MODE_LABEL[p.mode] || p.mode)}` : "";
        const passes = p.passes !== sel.passes ? ` · ${p.passes} pass(es) max` : "";
        const quality = p.samples ? `learned from ${p.samples} run${p.samples > 1 ? "s" : ""}` : "rough estimate";
        return `<div class="plan ${p.busy ? "busy" : ""}">
          <span>${esc(robot?.name || rid)}: ${p.rooms.length} room${p.rooms.length > 1 ? "s" : ""}${fallback}${passes}</span>
          <span>${p.busy ? "busy" : `≈ ${fmtDuration(p.seconds)}`} <span class="muted">(${quality})</span></span>
        </div>`;
      })
      .join("");
    return `<div class="controls">
      <div class="seg">${MODES.map(
        (m) => `<button class="${sel.mode === m.id ? "on" : ""}" data-action="mode" data-id="${m.id}">
          <ha-icon icon="${m.icon}"></ha-icon><span>${m.label}</span></button>`
      ).join("")}</div>
      <div class="row">
        <div class="pseg" role="radiogroup" aria-label="Passes">${[1, 2, 3]
          .map((n) => {
            const on = sel.passes === n;
            const title = n > maxPasses ? "Not supported by the robot(s)" : `${n} pass${n > 1 ? "es" : ""}`;
            return `<button class="${on ? "on" : ""}" role="radio" aria-checked="${on}" data-action="passes" data-id="${n}"
                title="${title}" ${n > maxPasses ? "disabled" : ""}>${n}×</button>`;
          })
          .join("")}</div>
        ${hasRooms ? `<button class="icon-btn" data-action="clear" title="Clear selection"><ha-icon icon="mdi:selection-off"></ha-icon></button>` : ""}
      </div>
      ${hasRooms ? `<div class="estimate">
          <div class="est-total"><ha-icon icon="mdi:clock-outline"></ha-icon> Estimated <b>≈ ${fmtDuration(est.total)}</b></div>
          ${lines}</div>` : ""}
      <button class="btn primary start" data-action="start" ${hasRooms && plans.some(([, p]) => !p.busy) ? "" : "disabled"}>
        <ha-icon icon="mdi:play"></ha-icon> Start</button>
    </div>`;
  }

  _renderRobots(s) {
    const roomName = Object.fromEntries(s.rooms.map((r) => [r.id, r.name]));
    return `<div class="robots">${s.robots
      .map((r) => {
        const conf = this._config.robots?.[r.entity_id] || {};
        const st = STATE_INFO[r.state] || { label: r.state, color: "var(--secondary-text-color)" };
        const job = r.job;
        const img = conf.image
          ? `<img class="pic robot-img ${r.state === "docked" ? "dim" : ""}" src="${esc(conf.image)}" alt="">`
          : `<ha-icon class="robot-img" icon="mdi:robot-vacuum"></ha-icon>`;
        const badge = job?.phase === "stuck" || r.state === "error" ? `<span class="badge err-badge"><ha-icon icon="mdi:alert"></ha-icon></span>` : "";
        let jobHtml = "";
        if (job) {
          const pct = job.progress != null ? Math.round(job.progress * 100) : null;
          const paused = job.phase === "paused";
          jobHtml = `<div class="job ${job.phase}">
            <div class="job-line">
              <span class="phase">${esc(PHASE_LABEL[job.phase] || job.phase)}</span>
              <span class="countdown" data-countdown="${esc(r.id)}"></span>
            </div>
            <div class="bar"><div data-bar="${esc(r.id)}"></div></div>
            ${job.source === "valetudo" ? `<div class="origin"><ha-icon icon="mdi:open-in-app"></ha-icon>Started in Valetudo</div>` : ""}
            <div class="muted">${
              job.rooms.length
                ? job.rooms.map((x) => esc(roomName[x] || "?")).join(", ")
                : job.kind === "zone" ? "Zone / spot cleanup" : "Unmapped area"
            } · ${esc(MODE_LABEL[job.mode] || job.mode)}${job.rooms.length ? ` · ${job.passes_guessed ? "≈ " : ""}${job.passes}×` : ""}${pct != null ? ` · ${pct}%` : ""}</div>
            <div class="job-actions">
              <button class="btn" data-action="${paused ? "resume" : "pause"}" data-id="${esc(r.id)}">
                <ha-icon icon="${paused ? "mdi:play" : "mdi:pause"}"></ha-icon>${paused ? "Resume" : "Pause"}</button>
              <button class="btn danger" data-action="stop" data-id="${esc(r.id)}"><ha-icon icon="mdi:home-import-outline"></ha-icon>Stop & dock</button>
            </div></div>`;
        }
        return `<div class="robot">
          <div class="robot-head">
            <button class="img-wrap" data-action="more-info" data-id="${esc(r.entity_id)}" title="${esc(r.name)} details">${img}${badge}</button>
            <div class="robot-info">
              <div class="robot-name">${esc(r.name)}</div>
              <div class="muted"><span class="dot" style="background:${st.color}"></span>${esc(st.label)}${r.battery != null ? ` · ${r.battery}%` : ""}${r.online ? "" : " · Valetudo unreachable"}</div>
            </div>
            <button class="icon-btn" data-action="map" data-id="${esc(r.id)}" title="Map"><ha-icon icon="mdi:map-outline"></ha-icon></button>
            <button class="icon-btn" data-action="stats" data-id="${esc(r.id)}" title="Statistics"><ha-icon icon="mdi:chart-box-outline"></ha-icon></button>
          </div>
          ${jobHtml}
        </div>`;
      })
      .join("")}</div>`;
  }

  // -------------------------------------------------------------- modals ---
  // The popup lives on document.body (not inside the card), so it isn't
  // clipped or moved by the dashboard. It owns one history entry: the
  // Android/browser back button closes it instead of acting on the page
  // behind. It also closes on Escape, the X, a backdrop tap, or a swipe down.
  _showModal(title, bodyHtml) {
    this._closeModal();
    const el = document.createElement("div");
    const root = el.attachShadow({ mode: "open" });
    root.innerHTML = `<style>${BASE_CSS}${MODAL_CSS}</style>
      <div class="modal ${this._layout()}"><div class="box" role="dialog" aria-label="${esc(title)}">
        <div class="grab"></div>
        <div class="head"><h2>${esc(title)}</h2>
          <button class="icon-btn" data-close title="Close"><ha-icon icon="mdi:close"></ha-icon></button></div>
        <div class="body">${bodyHtml}</div></div></div>`;
    root.addEventListener("click", (e) => {
      const path = e.composedPath();
      if (path[0].classList?.contains("modal") || path.some((n) => n.dataset && "close" in n.dataset)) this._closeModal();
    });
    document.body.appendChild(el);
    this._modal = el;

    history.pushState({ vaModal: true }, "");
    this._onPop = () => this._closeModal(true);
    this._onKey = (e) => e.key === "Escape" && this._closeModal();
    window.addEventListener("popstate", this._onPop);
    window.addEventListener("keydown", this._onKey);
    this._enableSwipeToClose(root.querySelector(".box"));
    return root.querySelector(".body");
  }

  /** Drag the sheet down (from its top, or when scrolled to the top) to close it. */
  _enableSwipeToClose(box) {
    let startY = null;
    let dy = 0;
    box.addEventListener(
      "touchstart",
      (e) => {
        if (box.scrollTop > 0 || e.touches.length !== 1) return;
        startY = e.touches[0].clientY;
        dy = 0;
        box.style.transition = "none";
      },
      { passive: true }
    );
    box.addEventListener(
      "touchmove",
      (e) => {
        if (startY === null) return;
        dy = e.touches[0].clientY - startY;
        if (dy > 0) {
          e.preventDefault(); // pull the sheet, don't scroll the page
          box.style.transform = `translateY(${dy}px)`;
        }
      },
      { passive: false }
    );
    const end = () => {
      if (startY === null) return;
      startY = null;
      box.style.transition = "";
      if (dy > Math.min(140, box.offsetHeight / 4)) this._closeModal();
      else box.style.transform = "";
    };
    box.addEventListener("touchend", end);
    box.addEventListener("touchcancel", end);
  }

  /** popped: the history entry is already gone (back button was used). */
  _closeModal(popped = false) {
    clearInterval(this._mapTimer);
    this._mapTimer = null;
    if (!this._modal) return;
    window.removeEventListener("popstate", this._onPop);
    window.removeEventListener("keydown", this._onKey);
    this._modal.remove();
    this._modal = null;
    if (!popped && history.state?.vaModal) history.back();
  }

  async _openMap(robotId) {
    const robot = this._robot(robotId);
    // optional camera entity (e.g. MQTT Vacuum Camera), set in the integration
    const camera = robot?.camera && this._hass.states[robot.camera] ? robot.camera : null;
    const body = this._showModal(
      `${robot?.name || ""} – Map`,
      `${camera ? `<div class="view-switch">
          <button class="on" data-view="camera"><ha-icon icon="mdi:cctv"></ha-icon>Camera</button>
          <button data-view="map"><ha-icon icon="mdi:floor-plan"></ha-icon>Map</button></div>` : ""}
        <div class="view" data-view-pane="camera" ${camera ? "" : "hidden"}>
          <img class="cam" alt=""></div>
        <div class="view" data-view-pane="map" ${camera ? "hidden" : ""}><div class="map-wrap"><canvas></canvas></div></div>
        <div class="muted loading">Loading map…</div>`
    );
    const seconds = Number(this._state?.settings?.map_refresh) || DEFAULT_MAP_REFRESH_S;
    let view = camera ? "camera" : "map";

    // built-in map, re-fetched from Valetudo at each refresh
    let mapBusy = false;
    const loadMap = async () => {
      if (mapBusy) return; // never stack requests on a slow robot
      mapBusy = true;
      try {
        const map = await this._ws({ type: WS + "map", robot_id: robotId });
        if (!map || !body.isConnected) return;
        drawMap(body.querySelector("canvas"), map, {
          fill: (seg) => (seg.room_id ? roomColor(seg.room_id, 0.75) : "rgba(150,150,150,.5)"),
          label: (seg) => seg.room_name || seg.name,
        });
        body.querySelector(".loading")?.remove();
      } finally {
        mapBusy = false;
      }
    };

    // camera image, polled through HA's camera proxy (the camera draws its own path)
    const img = body.querySelector("img.cam");
    let camBusy = false;
    const loadCam = () => {
      const pic = this._hass.states[camera]?.attributes?.entity_picture;
      if (camBusy || !pic) return;
      camBusy = true;
      img.src = `${pic}${pic.includes("?") ? "&" : "?"}_=${Date.now()}`;
    };
    if (camera) {
      img.onload = () => {
        camBusy = false;
        body.querySelector(".loading")?.remove();
      };
      img.onerror = () => {
        camBusy = false;
      };
    }

    const refresh = () => (view === "camera" ? loadCam() : loadMap());
    body.querySelector(".view-switch")?.addEventListener("click", (e) => {
      const btn = e.composedPath().find((n) => n.dataset && n.dataset.view);
      if (!btn || btn.dataset.view === view) return;
      view = btn.dataset.view;
      body.querySelectorAll("[data-view]").forEach((b) => b.classList.toggle("on", b.dataset.view === view));
      body.querySelectorAll("[data-view-pane]").forEach((p) => (p.hidden = p.dataset.viewPane !== view));
      refresh();
    });
    await refresh();
    if (body.isConnected) this._mapTimer = setInterval(refresh, Math.max(1, seconds) * 1000);
  }

  async _openStats(robotId) {
    const robot = this._robot(robotId);
    const body = this._showModal(`${robot?.name || ""} – Statistics`, `<div class="muted">Loading…</div>`);
    const st = await this._ws({ type: WS + "stats", robot_id: robotId });
    if (!st) return;
    const val = (list, type) => list?.find((x) => x.type === type)?.value;
    const tot = st.valetudo_total;
    const cur = st.valetudo_current;
    const learnedRows = Object.entries(st.learned || {})
      .map(([room, modes]) => `<tr><td>${esc(room)}</td>${MODES.map((m) => `<td>${modes[m.id] ? fmtDuration(modes[m.id]) : "–"}</td>`).join("")}</tr>`)
      .join("");
    const hist = (st.history || [])
      .map(
        (h) => `<tr><td>${new Date(h.ts * 1000).toLocaleString()}</td><td>${esc(h.room_names.join(", "))}</td>
          <td>${esc(MODE_LABEL[h.mode] || h.mode)} ${h.source === "valetudo" ? "≈ " : ""}${h.passes}×${h.source === "valetudo" ? ' <span class="muted" title="Started in Valetudo; passes guessed">(Valetudo)</span>' : ""}</td><td>${fmtDuration(h.duration)}</td>
          <td class="muted">${fmtDuration(h.predicted)}</td></tr>`
      )
      .join("");
    body.innerHTML = `
      <h3>Valetudo</h3>
      ${tot ? `<div class="kpis">
        <div><b>${val(tot, "count") ?? "–"}</b><span class="muted">runs</span></div>
        <div><b>${val(tot, "time") != null ? Math.round(val(tot, "time") / 3600) + " h" : "–"}</b><span class="muted">total time</span></div>
        <div><b>${val(tot, "area") != null ? Math.round(val(tot, "area") / 10000) + " m²" : "–"}</b><span class="muted">total area</span></div>
        ${cur ? `<div><b>${val(cur, "area") != null ? (val(cur, "area") / 10000).toFixed(1) + " m²" : "–"}</b><span class="muted">current/last run</span></div>` : ""}
      </div>` : `<div class="muted">Not available for this robot.</div>`}
      <h3>Learned cleaning times</h3>
      <div class="muted">${st.runs} completed run${st.runs === 1 ? "" : "s"} recorded · each extra pass ≈ ${Math.round(st.pass_factor * 100)}% of the first${
        Object.keys(st.overheads || {}).length ? " · overhead " + Object.entries(st.overheads).map(([m, s]) => `${MODE_LABEL[m] || m}: ${fmtDuration(s)}`).join(", ") : ""
      }</div>
      ${learnedRows ? `<table><tr><th>Room</th>${MODES.map((m) => `<th>${m.label}</th>`).join("")}</tr>${learnedRows}</table>` : `<div class="muted">No completed runs yet – estimates use room area.</div>`}
      <h3>Recent runs</h3>
      ${hist ? `<table><tr><th>When</th><th>Rooms</th><th>Mode</th><th>Took</th><th>Predicted</th></tr>${hist}</table>` : `<div class="muted">None yet.</div>`}`;
  }
}

// ========================================================= CARD EDITOR ====
class VacuumAssistantCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._robots = [];
    this._state = null;
    this._editMode = "desktop";
    this._drag = false;
  }

  setConfig(config) {
    this._config = { ...config };
    this._update();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) {
      // Robots come from the integration, so the editor lists the real ones.
      this._unsub = getStore(hass).listen((state) => {
        const roomsKey = state ? JSON.stringify([state.floors, state.rooms]) : "";
        if (roomsKey !== this._roomsKey) {
          this._roomsKey = roomsKey;
          this._state = state;
          this._renderLayouts();
        }
        const robots = (state?.robots || []).map((r) => ({ entity_id: r.entity_id, name: r.name }));
        if (JSON.stringify(robots) !== JSON.stringify(this._robots)) {
          this._robots = robots;
          this._update();
        }
      });
    }
    if (this._form) this._form.hass = hass;
  }

  disconnectedCallback() {
    if (this._unsub) this._unsub();
    this._unsub = null;
    this._hass = null; // resubscribe when HA hands us hass again
  }

  // ------------------------------------------------------ floor layouts ---
  // Stored as config.floor_layouts[floorKey][mobile|desktop] =
  //   { columns, rows, tiles: { roomId: { x, y, w, h } } }

  _floorLayout(key) {
    return this._config.floor_layouts?.[key]?.[this._editMode];
  }

  _setFloorLayout(key, layout) {
    this._commit(); // flush a pending text edit first
    const all = { ...(this._config.floor_layouts || {}) };
    const floor = { ...(all[key] || {}) };
    if (layout) floor[this._editMode] = layout;
    else delete floor[this._editMode];
    if (Object.keys(floor).length) all[key] = floor;
    else delete all[key];
    const config = { ...this._config };
    if (Object.keys(all).length) config.floor_layouts = all;
    else delete config.floor_layouts;
    this._config = config;
    this._renderLayouts();
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }

  _renderLayouts() {
    const host = this.shadowRoot.querySelector(".layouts");
    if (!host || this._drag) return; // never rebuild under a dragging finger
    const groups = this._state ? floorGroups(this._state) : [];
    if (!groups.length) {
      host.innerHTML = `<h3>Floors</h3><div class="muted">Map rooms in the Vacuum Assistant panel to arrange them here.</div>`;
      return;
    }
    const mode = this._editMode;
    host.innerHTML = `
      <h3>Floors</h3>
      <div class="muted">Arrange each floor's area buttons on a grid. Drag a tile to move it, drag its corner to resize it.
        Mobile and desktop have separate grids; floors without one use the automatic layout.
        The tint applies to both.</div>
      <div class="modes">
        <button class="${mode === "desktop" ? "on" : ""}" data-act="mode" data-mode="desktop">Desktop</button>
        <button class="${mode === "mobile" ? "on" : ""}" data-act="mode" data-mode="mobile">Mobile</button>
      </div>
      ${groups
        .map((g) => {
          const layout = this._floorLayout(g.key);
          const ids = g.rooms.map((r) => r.id);
          const fkey = esc(g.key);
          const tint = validTint(this._config.floor_tints?.[g.key]);
          const custom = tint && !TINTS.includes(tint.toLowerCase());
          const tintRow = `<div class="tints">
            <span class="muted">Tint</span>
            <button class="sw none ${tint ? "" : "on"}" data-act="tint" data-floor="${fkey}" data-color="" title="Default (no tint)">
              <ha-icon icon="mdi:cancel"></ha-icon></button>
            ${TINTS.map(
              (c) => `<button class="sw ${tint?.toLowerCase() === c ? "on" : ""}" style="background:${c}"
                data-act="tint" data-floor="${fkey}" data-color="${c}" title="${c}"></button>`
            ).join("")}
            <label class="sw pick ${custom ? "on" : ""}" title="Custom color" ${custom ? `style="background:${tint}"` : ""}>
              ${custom ? "" : `<ha-icon icon="mdi:palette"></ha-icon>`}
              <input type="color" data-act="tint-custom" data-floor="${fkey}" value="${tint || "#2196f3"}"></label>
          </div>`;
          const head = `<div class="fhead">
            <b>${esc(g.name || "Rooms")}</b>
            <label><input type="checkbox" data-act="toggle" data-floor="${fkey}" ${layout ? "checked" : ""}> Custom grid</label>`;
          if (!layout) return `<div class="fblock">${head}</div>${tintRow}</div>`;
          const grid = resolveGrid(layout, ids);
          const cells = [];
          for (let y = 0; y < grid.rows; y++) {
            for (let x = 0; x < grid.columns; x++) cells.push(`<div class="cell" style="grid-column:${x + 1};grid-row:${y + 1}"></div>`);
          }
          const tiles = g.rooms
            .map((r) => {
              const t = grid.tiles[r.id];
              return `<div class="etile" data-floor="${esc(g.key)}" data-room="${esc(r.id)}" style="${tileStyle(t)}">
                ${iconHtml(r, 22)}<span>${esc(r.name)}</span><div class="handle" title="Drag to resize"></div></div>`;
            })
            .join("");
          return `<div class="fblock">${head}
              <span class="spacer"></span>
              <label>Columns <input type="number" min="1" max="${MAX_GRID_COLUMNS}" value="${grid.columns}" data-act="cols" data-floor="${esc(g.key)}"></label>
              <label>Rows <input type="number" min="${minRows(grid.columns, ids.length)}" value="${grid.rows}" data-act="rows" data-floor="${esc(g.key)}"></label>
              <label>Shape <select data-act="shape" data-floor="${fkey}" title="Cell width:height">${Object.keys(CELL_SHAPES)
                .map((sh) => `<option value="${sh}" ${(grid.shape || "1:1") === sh ? "selected" : ""}>${sh === "1:1" ? "Square" : sh}</option>`)
                .join("")}</select></label>
              <button class="link" data-act="reset" data-floor="${esc(g.key)}">Reset</button>
            </div>
            ${tintRow}
            <div class="egrid" data-floor="${esc(g.key)}" style="${gridStyle(grid.columns, grid.rows, grid.shape)}">${cells.join("")}${tiles}</div>
            <div class="muted small">${ids.length} area${ids.length > 1 ? "s" : ""}: at least ${minRows(grid.columns, ids.length)} row(s) with ${grid.columns} column(s).</div>
          </div>`;
        })
        .join("")}`;
  }

  _groupFor(key) {
    return (this._state ? floorGroups(this._state) : []).find((g) => g.key === key);
  }

  _onLayoutClick(ev) {
    const el = ev.composedPath().find((n) => n.dataset && n.dataset.act);
    if (!el) return;
    const key = el.dataset.floor;
    if (el.dataset.act === "mode") {
      this._editMode = el.dataset.mode;
      this._renderLayouts();
    } else if (el.dataset.act === "reset") {
      const g = this._groupFor(key);
      if (g) this._setFloorLayout(key, this._defaultLayout(g));
    } else if (el.dataset.act === "tint") {
      this._setFloorTint(key, el.dataset.color || null);
    }
  }

  /** config.floor_tints[floorKey] = "#rrggbb"; null removes it (default look). */
  _setFloorTint(key, color) {
    this._commit(); // flush a pending text edit first
    const tints = { ...(this._config.floor_tints || {}) };
    if (validTint(color)) tints[key] = color.toLowerCase();
    else delete tints[key];
    const config = { ...this._config };
    if (Object.keys(tints).length) config.floor_tints = tints;
    else delete config.floor_tints;
    this._config = config;
    this._renderLayouts();
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }

  _defaultLayout(group) {
    const columns = Math.min(this._editMode === "mobile" ? 4 : 6, Math.max(1, group.rooms.length));
    return resolveGrid({ columns, rows: 1, tiles: {} }, group.rooms.map((r) => r.id));
  }

  _onLayoutChange(ev) {
    const el = ev.composedPath()[0];
    const { act, floor: key } = el.dataset || {};
    const g = key && this._groupFor(key);
    if (!g) return;
    const ids = g.rooms.map((r) => r.id);
    if (act === "toggle") {
      this._setFloorLayout(key, el.checked ? this._defaultLayout(g) : null);
      return;
    }
    if (act === "tint-custom") {
      this._setFloorTint(key, el.value);
      return;
    }
    const current = resolveGrid(this._floorLayout(key), ids);
    if (act === "cols") {
      const columns = Math.min(MAX_GRID_COLUMNS, Math.max(1, Math.floor(Number(el.value)) || 1));
      // fewer columns: rows grow so every area keeps at least one cell
      this._setFloorLayout(key, resolveGrid({ ...current, columns, rows: Math.max(current.rows, minRows(columns, ids.length)) }, ids));
    } else if (act === "rows") {
      const rows = Math.max(minRows(current.columns, ids.length), Math.floor(Number(el.value)) || 1);
      this._setFloorLayout(key, resolveGrid({ ...current, rows }, ids));
    } else if (act === "shape") {
      this._setFloorLayout(key, resolveGrid({ ...current, shape: el.value }, ids));
    }
  }

  // --- drag to move / drag the corner to resize (mouse, pen and touch) ---
  _onPointerDown(ev) {
    const tile = ev.composedPath().find((n) => n.classList && n.classList.contains("etile"));
    if (!tile || ev.button > 0) return;
    const key = tile.dataset.floor;
    const g = this._groupFor(key);
    const gridEl = tile.parentElement;
    if (!g || !gridEl) return;
    ev.preventDefault();
    const ids = g.rooms.map((r) => r.id);
    const grid = resolveGrid(this._floorLayout(key), ids);
    const id = tile.dataset.room;
    const start = grid.tiles[id];
    const resizing = ev.composedPath().some((n) => n.classList && n.classList.contains("handle"));
    const cellAt = (e) => {
      const rect = gridEl.getBoundingClientRect();
      return {
        x: Math.min(grid.columns - 1, Math.max(0, Math.floor(((e.clientX - rect.left) / rect.width) * grid.columns))),
        y: Math.min(grid.rows - 1, Math.max(0, Math.floor(((e.clientY - rect.top) / rect.height) * grid.rows))),
      };
    };
    const grab = cellAt(ev);
    const offset = { x: grab.x - start.x, y: grab.y - start.y };
    let next = { ...start };
    this._drag = true;
    tile.classList.add("dragging");
    tile.setPointerCapture(ev.pointerId);

    const move = (e) => {
      const c = cellAt(e);
      if (resizing) {
        next = {
          ...start,
          w: Math.min(grid.columns - start.x, Math.max(1, c.x - start.x + 1)),
          h: Math.min(grid.rows - start.y, Math.max(1, c.y - start.y + 1)),
        };
      } else {
        next = {
          ...start,
          x: Math.min(grid.columns - start.w, Math.max(0, c.x - offset.x)),
          y: Math.min(grid.rows - start.h, Math.max(0, c.y - offset.y)),
        };
      }
      tile.style.cssText = tileStyle(next); // live preview
    };
    const up = () => {
      tile.removeEventListener("pointermove", move);
      tile.removeEventListener("pointerup", up);
      tile.removeEventListener("pointercancel", up);
      this._drag = false;
      // the moved/resized tile wins; tiles it now covers move to free cells
      const layout = resolveGrid({ ...grid, tiles: { ...grid.tiles, [id]: next } }, ids, id);
      this._setFloorLayout(key, layout);
    };
    tile.addEventListener("pointermove", move);
    tile.addEventListener("pointerup", up);
    tile.addEventListener("pointercancel", up);
  }

  _schema() {
    return [
      { name: "title", selector: { text: {} } },
      {
        name: "layout",
        selector: {
          select: {
            mode: "dropdown",
            options: [
              { value: "auto", label: "Auto (based on card width)" },
              { value: "mobile", label: "Mobile" },
              { value: "desktop", label: "Desktop" },
            ],
          },
        },
      },
      { name: "show_robots", selector: { boolean: {} } },
      ...this._robots.map((r) => ({ name: `image__${r.entity_id}`, selector: { text: {} } })),
    ];
  }

  _data() {
    const data = {
      title: this._config.title || "",
      layout: this._config.layout || "auto",
      show_robots: this._config.show_robots !== false,
    };
    for (const r of this._robots) {
      data[`image__${r.entity_id}`] = this._config.robots?.[r.entity_id]?.image || "";
    }
    return data;
  }

  _label(schema) {
    if (schema.name === "title") return "Title (optional)";
    if (schema.name === "layout") return "Optimized for";
    if (schema.name === "show_robots") return "Show robots (status, countdown, map & stats)";
    const entity = schema.name.slice("image__".length);
    const robot = this._robots.find((r) => r.entity_id === entity);
    return `Picture for ${robot?.name || entity} (e.g. /local/robots/robot.png)`;
  }

  async _update() {
    if (!this._hass) return;
    if (!this._form) {
      await customElements.whenDefined("ha-form");
      if (this._form) return;
      this.shadowRoot.innerHTML = `<style>${EDITOR_CSS}</style><div class="hint"></div>`;
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (s) => this._label(s);
      this._form.addEventListener("value-changed", (ev) => this._onValue(ev.detail.value));
      // text fields are saved when they lose focus, not on every keystroke
      this._form.addEventListener("focusout", () => this._commit());
      this.shadowRoot.appendChild(this._form);
      const layouts = document.createElement("div");
      layouts.className = "layouts";
      layouts.addEventListener("click", (e) => this._onLayoutClick(e));
      layouts.addEventListener("change", (e) => this._onLayoutChange(e));
      layouts.addEventListener("pointerdown", (e) => this._onPointerDown(e));
      this.shadowRoot.appendChild(layouts);
    }
    this._renderLayouts();
    this._form.hass = this._hass;
    this._form.schema = this._schema();
    this._form.data = this._pending || this._data();
    const hint = this.shadowRoot.querySelector(".hint");
    hint.textContent = this._robots.length
      ? ""
      : "Robot pictures can be set once robots are added to Vacuum Assistant.";
    hint.style.cssText = this._robots.length ? "display:none" : "color:var(--secondary-text-color);padding-bottom:8px";
  }

  /** Buffer edits; dropdowns and toggles apply at once, text waits for blur. */
  _onValue(value) {
    const before = this._pending || this._data();
    this._pending = value;
    this._form.data = value; // keep the form showing what was typed
    const isText = (key) => key === "title" || key.startsWith("image__");
    const keys = new Set([...Object.keys(before), ...Object.keys(value)]);
    if ([...keys].some((k) => !isText(k) && before[k] !== value[k])) this._commit();
  }

  _commit() {
    if (!this._pending) return;
    const value = this._pending;
    this._pending = null;
    if (JSON.stringify(value) !== JSON.stringify(this._data())) this._changed(value);
  }

  _changed(value) {
    const config = { ...this._config };
    if ((value.title || "").trim()) config.title = value.title;
    else delete config.title;
    if (value.layout && value.layout !== "auto") config.layout = value.layout;
    else delete config.layout;
    if (value.show_robots === false) config.show_robots = false;
    else delete config.show_robots;
    const robots = { ...(this._config.robots || {}) };
    for (const r of this._robots) {
      const image = (value[`image__${r.entity_id}`] || "").trim();
      if (image) robots[r.entity_id] = { ...(robots[r.entity_id] || {}), image };
      else delete robots[r.entity_id];
    }
    if (Object.keys(robots).length) config.robots = robots;
    else delete config.robots;
    this._config = config;
    this.dispatchEvent(new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true }));
  }
}

const EDITOR_CSS = `
  .layouts { margin-top: 20px; }
  .layouts h3 { margin: 0 0 4px; font-size: 1.05em; }
  .muted { color: var(--secondary-text-color); font-size: .85em; }
  .small { margin-top: 4px; }
  .modes { display: inline-flex; border: 1px solid var(--divider-color); border-radius: 10px; overflow: hidden; margin: 10px 0; }
  .modes button { border: none; background: none; padding: 6px 14px; font: inherit; color: inherit; cursor: pointer; }
  .modes button.on { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .fblock { border: 1px solid var(--divider-color); border-radius: 12px; padding: 10px; margin-bottom: 10px; }
  .fhead { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; }
  .fhead .spacer { flex: 1; }
  .fhead label { display: inline-flex; align-items: center; gap: 4px; font-size: .9em; }
  .fhead input[type=number] { width: 56px; font: inherit; padding: 4px; border-radius: 6px;
    border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
  .fhead select { font: inherit; padding: 4px; border-radius: 6px;
    border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
  .link { border: none; background: none; color: var(--primary-color); cursor: pointer; font: inherit; }
  .tints { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
  .tints .muted { margin-right: 4px; }
  .sw { position: relative; width: 24px; height: 24px; border-radius: 50%; padding: 0; cursor: pointer;
    border: 1px solid var(--divider-color); display: inline-flex; align-items: center; justify-content: center;
    background: none; color: var(--secondary-text-color); --mdc-icon-size: 16px; box-sizing: border-box; }
  .sw.on { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .sw.pick input { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; cursor: pointer; border: none; padding: 0; }
  .egrid { display: grid; gap: 4px; user-select: none; }
  .cell { border: 1px dashed var(--divider-color); border-radius: 8px; }
  .etile { position: relative; z-index: 1; display: flex; flex-direction: column; align-items: center; justify-content: center;
    gap: 2px; background: var(--secondary-background-color); border: 2px solid var(--primary-color); border-radius: 10px;
    font-size: .75em; text-align: center; overflow: hidden; cursor: grab; touch-action: none; min-width: 0; min-height: 0; }
  .etile span { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding: 0 2px; }
  .etile.dragging { cursor: grabbing; opacity: .85; z-index: 2; box-shadow: 0 4px 12px rgba(0,0,0,.3); }
  .handle { position: absolute; right: 0; bottom: 0; width: 16px; height: 16px; cursor: nwse-resize;
    background: linear-gradient(135deg, transparent 50%, var(--primary-color) 50%); border-bottom-right-radius: 8px; }
  .pic { border-radius: 6px; object-fit: cover; }
`;

const MODAL_CSS = `
  .view-switch { display: inline-flex; border: 1px solid var(--divider-color); border-radius: 10px; overflow: hidden; margin-bottom: 10px; }
  .view-switch button { border: none; background: none; padding: 6px 12px; display: inline-flex; align-items: center; gap: 4px; }
  .view-switch button.on { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .view-switch ha-icon { --mdc-icon-size: 18px; }
  img.cam { display: block; margin: 0 auto; max-width: 100%; max-height: 70vh; border-radius: 8px; }
  .modal { position: fixed; inset: 0; background: rgba(0,0,0,.5); display: flex; align-items: center;
           justify-content: center; z-index: 9999; padding: 16px;
           font-family: var(--ha-font-family-body, var(--paper-font-body1_-_font-family, Roboto, sans-serif));
           color: var(--primary-text-color); }
  .box { background: var(--card-background-color, #fff); border-radius: 16px; width: min(760px, 100%);
         max-height: 92vh; overflow: auto; padding: 16px; transition: transform .2s ease;
         overscroll-behavior: contain; }
  .grab { display: none; width: 40px; height: 5px; border-radius: 3px; background: var(--divider-color); margin: -6px auto 10px; }
  .head { display: flex; align-items: center; justify-content: space-between; margin-bottom: 8px; }
  h2 { margin: 0; font-size: 1.2em; }
  h3 { margin: 16px 0 6px; font-size: 1em; }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; }
  .kpis div { display: flex; flex-direction: column; background: var(--secondary-background-color); border-radius: 10px; padding: 8px; }
  .kpis b { font-size: 1.3em; }
  /* mobile: bottom sheet you can swipe down */
  .modal.mobile { align-items: flex-end; padding: 0; }
  .modal.mobile .box { width: 100%; max-height: 92vh; border-radius: 16px 16px 0 0; padding-bottom: calc(16px + env(safe-area-inset-bottom)); }
  .modal.mobile .grab { display: block; }
  .modal.mobile table { font-size: .8em; }
`;

const CARD_CSS = `
  /* ---- desktop: rooms on the left, controls + robots on the right ---- */
  .desktop .layout { display: grid; grid-template-columns: minmax(0, 3fr) minmax(300px, 2fr); gap: 20px; align-items: start; }
  .desktop .col-side { position: sticky; top: 8px; }
  .desktop .controls { margin-top: 0; }
  .desktop .rooms { grid-template-columns: repeat(auto-fill, minmax(110px, 1fr)); gap: 10px; }
  .desktop .room { padding: 14px 8px 10px; }
  .desktop .room:not(:disabled):hover { border-color: var(--divider-color); }
  .desktop .room.sel:not(:disabled):hover { border-color: var(--primary-color); }
  /* wide desktop: controls and robots side by side next to the rooms */
  .desktop.wide .layout { grid-template-columns: minmax(0, 1fr) minmax(560px, 1fr); }
  .desktop.wide .col-side { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; align-items: start; }
  .desktop.wide .robots { margin-top: 0; }

  /* ---- mobile: single column, big touch targets ---- */
  .mobile.content { padding: 10px 12px 12px; }
  .mobile .rooms { grid-template-columns: repeat(auto-fill, minmax(72px, 1fr)); gap: 6px; }
  .mobile .room { padding: 6px 4px 5px; border-radius: 12px; min-height: 58px; gap: 2px; }
  .mobile .room .name { font-size: .8em; }
  .mobile .icon-btn { padding: 10px; }
  .mobile .seg { grid-template-columns: repeat(2, 1fr); }
  .mobile .seg button { flex-direction: row; justify-content: center; gap: 6px; padding: 12px 4px;
                                    font-size: .9em; border-bottom: 1px solid var(--divider-color); }
  .mobile .seg button:nth-child(2n) { border-right: none; }
  .mobile .seg button:nth-last-child(-n+2) { border-bottom: none; }
  .mobile .pseg button { padding: 10px 4px; }
  .mobile .plan { flex-direction: column; gap: 0; margin-top: 4px; }
  .mobile .start { position: sticky; bottom: 8px; z-index: 1; padding: 14px; box-shadow: 0 2px 8px rgba(0,0,0,.25); }
  .mobile .robots { margin-top: 12px; }
  .mobile .job-actions .btn { flex: 1; justify-content: center; padding: 10px; }
  .mobile .countdown { font-size: 1.4em; }
  .mobile .header .title { font-size: 1.15em; }
  .content { padding: 12px 16px 16px; }
  .pad { padding: 8px 0; }
  .header { display: flex; align-items: center; gap: 4px; margin-bottom: 8px; }
  .title { font-size: 1.3em; font-weight: 500; }
  .spacer { flex: 1; }
  .total { display: inline-flex; align-items: center; gap: 4px; margin-right: 4px; font-variant-numeric: tabular-nums; }
  .total ha-icon { --mdc-icon-size: 18px; }
  .floor { margin-bottom: 10px; }
  .floor-title { border: none; background: none; padding: 2px 0; font-weight: 600; color: var(--secondary-text-color);
                 text-transform: uppercase; font-size: .78em; letter-spacing: .06em; }
  .rooms { display: grid; grid-template-columns: repeat(auto-fill, minmax(96px, 1fr)); gap: 8px; margin-top: 4px; }
  .room { display: flex; flex-direction: column; align-items: center; gap: 4px; padding: 10px 6px 8px;
          border-radius: 14px; border: 2px solid transparent; background: var(--secondary-background-color);
          transition: all .15s; position: relative; }
  .room .name { font-size: .85em; text-align: center; line-height: 1.15; }
  .room .robot-tag { font-size: .68em; color: var(--secondary-text-color); }
  /* custom floor grid: square cells, tiles stretch over their span */
  .rooms.grid { display: grid; }
  .rooms.grid .room { min-height: 0; min-width: 0; height: 100%; justify-content: center; overflow: hidden; }
  .rooms.grid .room .name { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rooms.grid .room.flat { flex-direction: row; gap: 6px; padding: 4px 8px; }
  .rooms.grid .room.flat .name { flex: 0 1 auto; min-width: 0; }
  .rooms.grid .room.flat .robot-tag { display: none; }
  /* optional light tint to group a floor's rooms */
  .floor.tinted { background: color-mix(in srgb, var(--tint) 10%, transparent); border-radius: 16px; padding: 6px 10px 10px; }
  .room.sel { border-color: var(--primary-color); background: rgba(var(--rgb-primary-color, 3,169,244), .15); }
  .room.sel ha-icon { color: var(--primary-color); }
  .room.running::after { content: ""; position: absolute; top: 6px; right: 6px; width: 8px; height: 8px;
          border-radius: 50%; background: var(--primary-color); animation: pulse 1.4s infinite; }
  @keyframes pulse { 50% { opacity: .2; } }
  .controls { display: flex; flex-direction: column; gap: 10px; margin-top: 6px; }
  .row { display: flex; align-items: center; gap: 8px; }
  .seg { display: grid; grid-template-columns: repeat(4, 1fr); border-radius: 12px; overflow: hidden;
         border: 1px solid var(--divider-color); }
  .pseg { flex: 1; display: grid; grid-template-columns: repeat(3, 1fr); border-radius: 12px; overflow: hidden;
          border: 1px solid var(--divider-color); }
  .pseg button { border: none; border-right: 1px solid var(--divider-color); background: none; padding: 8px 4px;
                 font: inherit; font-weight: 600; transition: background .15s, color .15s; }
  .pseg button:last-child { border-right: none; }
  .pseg button.on { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .seg button { border: none; background: none; padding: 8px 4px; display: flex; flex-direction: column;
                align-items: center; gap: 2px; font-size: .8em; border-right: 1px solid var(--divider-color); }
  .seg button:last-child { border-right: none; }
  .seg button.on { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .seg ha-icon { --mdc-icon-size: 20px; }
  .estimate { background: var(--secondary-background-color); border-radius: 12px; padding: 8px 12px; font-size: .9em; }
  .est-total { display: flex; align-items: center; gap: 6px; margin-bottom: 4px; }
  .est-total ha-icon { --mdc-icon-size: 18px; }
  .plan { display: flex; justify-content: space-between; gap: 8px; }
  .plan.busy { opacity: .5; }
  .start { justify-content: center; padding: 10px; font-size: 1.05em; }
  .robots { margin-top: 14px; display: flex; flex-direction: column; gap: 10px; }
  .robot { border: 1px solid var(--divider-color); border-radius: 14px; padding: 10px; }
  .robot-head { display: flex; align-items: center; gap: 10px; }
  .img-wrap { border: none; background: none; padding: 0; cursor: pointer; border-radius: 12px; position: relative; width: 52px; height: 52px; display: flex; align-items: center; justify-content: center; }
  .robot-img { width: 52px; height: 52px; --mdc-icon-size: 40px; }
  .robot-img.dim { filter: grayscale(.5) opacity(.75); }
  .badge { position: absolute; right: -4px; bottom: -4px; border-radius: 50%; padding: 2px; display: flex; }
  .err-badge { background: var(--error-color, #db4437); color: #fff; animation: pulse 1.2s infinite; }
  .err-badge ha-icon { --mdc-icon-size: 14px; }
  .robot-info { flex: 1; min-width: 0; }
  .robot-name { font-weight: 500; }
  .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; }
  .job { margin-top: 8px; }
  .origin { display: inline-flex; align-items: center; gap: 4px; font-size: .75em; color: var(--secondary-text-color);
            border: 1px solid var(--divider-color); border-radius: 999px; padding: 1px 8px; margin: 2px 0; }
  .origin ha-icon { --mdc-icon-size: 14px; }
  .job-line { display: flex; justify-content: space-between; align-items: baseline; }
  .phase { font-weight: 500; }
  .job.stuck .phase { color: var(--error-color, #db4437); }
  .job.paused .phase { color: var(--warning-color, #ffa600); }
  .countdown { font-size: 1.6em; font-variant-numeric: tabular-nums; font-weight: 300; }
  .job.charging .phase { color: var(--success-color, #43a047); }
  .job.stuck .countdown, .job.paused .countdown, .job.charging .countdown { opacity: .55; }
  .bar { height: 6px; border-radius: 3px; background: var(--secondary-background-color); overflow: hidden; margin: 4px 0; }
  .bar div { height: 100%; background: var(--primary-color); transition: width 1s; }
  .job.stuck .bar div { background: var(--error-color, #db4437); }
  .job-actions { display: flex; gap: 8px; margin-top: 8px; }
`;

// ============================================================== THE PANEL ====
class VacuumAssistantPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._tab = "rooms";
    this._cfg = null;
    this._robotId = null;
    this._map = null;
    this._selectedSeg = null;
    this._iconPickerFor = null;
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) {
      this._render();
      this._load();
    }
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.hass = hass;
  }

  set narrow(v) {
    this._narrow = v;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.narrow = v;
  }

  async _ws(msg) {
    try {
      return await this._hass.callWS(msg);
    } catch (err) {
      alert(err.message || String(err));
      return null;
    }
  }

  async _load(refresh = false) {
    const cfg = await this._ws({ type: WS + (refresh ? "config/refresh" : "config/get") });
    if (!cfg) return;
    this._cfg = cfg;
    if (!this._robotId && cfg.robots.length) this._robotId = cfg.robots[0].id;
    this._render();
    if (this._tab === "mapping") this._loadMap();
  }

  async _loadMap() {
    if (!this._robotId) return;
    this._map = null;
    this._renderMap();
    this._map = await this._ws({ type: WS + "map", robot_id: this._robotId });
    this._renderMap();
  }

  // ------------------------------------------------------------ rendering ---
  _render() {
    const root = this.shadowRoot;
    if (!root.querySelector(".page")) {
      root.innerHTML = `<style>${BASE_CSS}${PANEL_CSS}</style>
        <div class="toolbar"><ha-menu-button></ha-menu-button><span>Vacuum Assistant</span></div>
        <div class="page"></div>`;
      const mb = root.querySelector("ha-menu-button");
      mb.hass = this._hass;
      mb.narrow = this._narrow;
      root.addEventListener("click", (e) => this._onClick(e));
      root.addEventListener("change", (e) => this._onChange(e));
    }
    const page = root.querySelector(".page");
    if (!this._cfg) {
      page.innerHTML = `<div class="muted">Loading…</div>`;
      return;
    }
    page.innerHTML = `
      <div class="tabs">
        <button class="${this._tab === "rooms" ? "on" : ""}" data-action="tab" data-id="rooms">Rooms & floors</button>
        <button class="${this._tab === "mapping" ? "on" : ""}" data-action="tab" data-id="mapping">Segment mapping</button>
      </div>
      <div class="tab-body">${this._tab === "rooms" ? this._renderRooms() : this._renderMapping()}</div>`;
    if (this._tab === "mapping") this._renderMap();
  }

  _floorOptions(selected) {
    return `<option value="">— No floor —</option>${this._cfg.floors
      .map((f) => `<option value="${esc(f.id)}" ${f.id === selected ? "selected" : ""}>${esc(f.name)}</option>`)
      .join("")}`;
  }

  _renderRooms() {
    const c = this._cfg;
    const robotName = Object.fromEntries(c.robots.map((r) => [r.id, r.name]));
    const floors = c.floors
      .map(
        (f) => `<div class="line">
          <ha-icon icon="mdi:home-floor-${f.level != null && f.level >= 0 && f.level <= 3 ? f.level : "a"}"></ha-icon>
          <input data-kind="floor" data-field="name" data-id="${esc(f.id)}" value="${esc(f.name)}">
          <input class="narrow" type="number" data-kind="floor" data-field="level" data-id="${esc(f.id)}" value="${f.level ?? ""}" placeholder="level">
          <button class="icon-btn" data-action="del-floor" data-id="${esc(f.id)}" title="Delete floor"><ha-icon icon="mdi:delete-outline"></ha-icon></button>
        </div>`
      )
      .join("");
    const rooms = c.rooms
      .map((r, i) => {
        const picker =
          this._iconPickerFor === r.id
            ? `<div class="picker">
              <div class="presets">${c.icon_presets
                .map((p) => `<button class="preset ${r.icon === p.icon && !r.image ? "on" : ""}" data-action="set-icon" data-id="${esc(r.id)}" data-icon="${esc(p.icon)}" title="${esc(p.label)}">
                  <ha-icon icon="${esc(p.icon)}"></ha-icon><span>${esc(p.label)}</span></button>`)
                .join("")}</div>
              <div class="line">
                <label>Custom MDI icon</label>
                <input data-kind="room" data-field="icon" data-id="${esc(r.id)}" value="${esc(r.icon || "")}" placeholder="mdi:sofa-outline">
              </div>
              <div class="line">
                <label>Custom image</label>
                <input data-kind="room" data-field="image" data-id="${esc(r.id)}" value="${esc(r.image || "")}" placeholder="/local/rooms/kitchen.png (overrides icon)">
              </div></div>`
            : "";
        return `<div class="room-row">
          <div class="line">
            <button class="icon-btn big" data-action="picker" data-id="${esc(r.id)}" title="Change icon">${iconHtml(r, 26)}</button>
            <input data-kind="room" data-field="name" data-id="${esc(r.id)}" value="${esc(r.name)}">
            <select data-kind="room" data-field="floor_id" data-id="${esc(r.id)}">${this._floorOptions(r.floor_id)}</select>
            <span class="muted owner">${r.robot_id ? esc(robotName[r.robot_id]) : "not mapped"}</span>
            <button class="icon-btn" data-action="move" data-id="${esc(r.id)}" data-dir="-1" ${i === 0 ? "disabled" : ""}><ha-icon icon="mdi:arrow-up"></ha-icon></button>
            <button class="icon-btn" data-action="move" data-id="${esc(r.id)}" data-dir="1" ${i === c.rooms.length - 1 ? "disabled" : ""}><ha-icon icon="mdi:arrow-down"></ha-icon></button>
            <button class="icon-btn" data-action="del-room" data-id="${esc(r.id)}" title="Delete room"><ha-icon icon="mdi:delete-outline"></ha-icon></button>
          </div>${picker}</div>`;
      })
      .join("");
    return `
      <div class="card"><h2>Floors</h2>${floors || `<div class="muted">No floors.</div>`}
        <button class="btn" data-action="add-floor"><ha-icon icon="mdi:plus"></ha-icon>Add floor</button></div>
      <div class="card"><h2>Rooms</h2>
        <div class="muted">These rooms belong to Vacuum Assistant only — your Home Assistant areas are never changed. Order here is the cleaning order and the order on the card.</div>
        ${rooms || `<div class="muted">No rooms.</div>`}
        <div class="line">
          <button class="btn" data-action="add-room"><ha-icon icon="mdi:plus"></ha-icon>Add room</button>
          <button class="btn" data-action="import"><ha-icon icon="mdi:import"></ha-icon>Import new HA areas</button>
        </div></div>`;
  }

  _renderMapping() {
    const c = this._cfg;
    if (!c.robots.length) {
      return `<div class="card muted">No robots yet. Add one from Settings → Devices & services → Vacuum Assistant → Configure.</div>`;
    }
    const robot = c.robots.find((r) => r.id === this._robotId) || c.robots[0];
    const roomsAvail = c.rooms.filter((r) => !r.robot_id || r.robot_id === robot.id);
    const segs = robot.segments
      .slice()
      .sort((a, b) => a.name.localeCompare(b.name))
      .map(
        (s) => `<div class="line seg-row ${this._selectedSeg === s.id ? "sel" : ""}" data-seg="${esc(s.id)}">
          <span class="swatch" style="background:${s.room_id ? roomColor(s.room_id) : "#aaa"}"></span>
          <span class="seg-name" data-action="pick-seg" data-id="${esc(s.id)}">${esc(s.name)} <span class="muted">#${esc(s.id)}${s.area_m2 ? ` · ${s.area_m2} m²` : ""}</span></span>
          <select data-kind="mapping" data-id="${esc(s.id)}">
            <option value="">— Unassigned —</option>
            <option value="__new__">➕ New room “${esc(s.name)}”</option>
            ${roomsAvail.map((r) => `<option value="${esc(r.id)}" ${r.id === s.room_id ? "selected" : ""}>${esc(r.name)}</option>`).join("")}
          </select></div>`
      )
      .join("");
    return `
      <div class="line robots-pick">
        ${c.robots
          .map((r) => `<button class="btn ${r.id === robot.id ? "primary" : ""}" data-action="robot" data-id="${esc(r.id)}">${esc(r.name)}${r.online ? "" : " ⚠"}</button>`)
          .join("")}
        <span class="spacer"></span>
        <button class="btn" data-action="refresh"><ha-icon icon="mdi:refresh"></ha-icon>Reload from Valetudo</button>
      </div>
      ${robot.online ? "" : `<div class="err">Valetudo unreachable: ${esc(robot.error || "")}</div>`}
      <div class="mapping">
        <div class="card map-card"><div class="map-wrap"><canvas></canvas></div>
          <div class="muted map-msg">Click a segment on the map to pick it.</div></div>
        <div class="card seg-list"><h2>Segments</h2>
          <div class="muted">Several segments may point to the same room. Rooms already cleaned by another robot aren't listed.</div>
          ${segs || `<div class="muted">No segments reported by Valetudo.</div>`}</div>
      </div>`;
  }

  _renderMap() {
    const canvas = this.shadowRoot.querySelector(".map-card canvas");
    const msg = this.shadowRoot.querySelector(".map-msg");
    if (!canvas) return;
    if (!this._map) {
      if (msg) msg.textContent = "Loading map…";
      return;
    }
    const robot = this._cfg.robots.find((r) => r.id === this._robotId);
    const mapping = Object.fromEntries((robot?.segments || []).map((s) => [s.id, s.room_id]));
    const roomName = Object.fromEntries(this._cfg.rooms.map((r) => [r.id, r.name]));
    const hit = drawMap(canvas, this._map, {
      path: false, // the path only clutters segment mapping
      fill: (seg) => (mapping[seg.id] ? roomColor(mapping[seg.id], 0.75) : "rgba(150,150,150,.55)"),
      label: (seg) => (mapping[seg.id] ? `${seg.name} → ${roomName[mapping[seg.id]]}` : seg.name),
      selected: this._selectedSeg,
    });
    if (msg) msg.textContent = "Click a segment on the map to pick it. Grey = unassigned.";
    canvas.onclick = (e) => {
      const rect = canvas.getBoundingClientRect();
      const seg = hit(e.clientX - rect.left, e.clientY - rect.top);
      if (seg) this._pickSegment(seg.id);
    };
  }

  _pickSegment(id) {
    this._selectedSeg = id;
    this.shadowRoot.querySelectorAll(".seg-row").forEach((el) => el.classList.toggle("sel", el.dataset.seg === id));
    const row = this.shadowRoot.querySelector(`.seg-row[data-seg="${CSS.escape(id)}"]`);
    if (row) {
      row.scrollIntoView({ block: "nearest", behavior: "smooth" });
      row.querySelector("select")?.focus();
    }
    this._renderMap();
  }

  // ------------------------------------------------------------- events ----
  async _onClick(ev) {
    const el = ev.composedPath().find((n) => n.dataset && n.dataset.action);
    if (!el || el.disabled) return;
    const { action, id } = el.dataset;
    const c = this._cfg;
    switch (action) {
      case "tab":
        this._tab = id;
        this._render();
        if (id === "mapping") this._loadMap();
        break;
      case "robot":
        this._robotId = id;
        this._selectedSeg = null;
        this._render();
        this._loadMap();
        break;
      case "refresh":
        await this._load(true);
        break;
      case "pick-seg":
        this._pickSegment(id);
        break;
      case "picker":
        this._iconPickerFor = this._iconPickerFor === id ? null : id;
        this._render();
        break;
      case "set-icon":
        await this._ws({ type: WS + "config/save_room", room: { id, icon: el.dataset.icon, image: null } });
        await this._load();
        break;
      case "add-room": {
        const name = prompt("Room name");
        if (name) {
          await this._ws({ type: WS + "config/save_room", room: { name } });
          await this._load();
        }
        break;
      }
      case "del-room":
        if (confirm("Delete this room? Its segments become unassigned.")) {
          await this._ws({ type: WS + "config/delete_room", room_id: id });
          await this._load();
        }
        break;
      case "move": {
        const order = c.rooms.map((r) => r.id);
        const i = order.indexOf(id);
        const j = i + Number(el.dataset.dir);
        if (j < 0 || j >= order.length) return;
        [order[i], order[j]] = [order[j], order[i]];
        await Promise.all(order.map((rid, idx) => this._ws({ type: WS + "config/save_room", room: { id: rid, order: idx } })));
        await this._load();
        break;
      }
      case "add-floor": {
        const name = prompt("Floor name");
        if (name) {
          await this._ws({ type: WS + "config/save_floor", floor: { name } });
          await this._load();
        }
        break;
      }
      case "del-floor":
        if (confirm("Delete this floor? Its rooms keep existing without a floor.")) {
          await this._ws({ type: WS + "config/delete_floor", floor_id: id });
          await this._load();
        }
        break;
      case "import": {
        const res = await this._ws({ type: WS + "config/import_ha" });
        if (res) alert(res.added ? `Imported ${res.added} new floor(s)/area(s).` : "Nothing new to import.");
        await this._load();
        break;
      }
    }
  }

  async _onChange(ev) {
    const el = ev.composedPath()[0];
    const { kind, field, id } = el.dataset || {};
    if (!kind) return;
    if (kind === "room") {
      const value = el.value.trim() || null;
      const room = { id, [field]: field === "floor_id" ? value : value };
      if (field === "name" && !value) return;
      await this._ws({ type: WS + "config/save_room", room });
      await this._load();
    } else if (kind === "floor") {
      const value = field === "level" ? (el.value === "" ? null : Number(el.value)) : el.value.trim();
      if (field === "name" && !value) return;
      await this._ws({ type: WS + "config/save_floor", floor: { id, [field]: value } });
      await this._load();
    } else if (kind === "mapping") {
      this._selectedSeg = id;
      const res = await this._ws({
        type: WS + "config/set_mapping",
        robot_id: this._robotId,
        segment_id: id,
        target: el.value || null,
      });
      await this._load();
      if (res) this._renderMap();
    }
  }
}

const PANEL_CSS = `
  :host { background: var(--primary-background-color); min-height: 100vh; color: var(--primary-text-color); }
  .toolbar { display: flex; align-items: center; gap: 8px; height: 56px; padding: 0 12px; font-size: 20px;
             background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); }
  .page { padding: 16px; max-width: 1200px; margin: 0 auto; }
  .tabs { display: flex; gap: 8px; margin-bottom: 12px; }
  .tabs button { border: none; background: none; padding: 8px 14px; border-bottom: 2px solid transparent; font-weight: 500; }
  .tabs button.on { border-color: var(--primary-color); color: var(--primary-color); }
  .card { background: var(--card-background-color, #fff); border-radius: 12px; padding: 14px 16px; margin-bottom: 14px;
          box-shadow: var(--ha-card-box-shadow, 0 1px 3px rgba(0,0,0,.15)); }
  .card h2 { margin: 0 0 8px; font-size: 1.1em; }
  .line { display: flex; align-items: center; gap: 8px; margin: 6px 0; flex-wrap: wrap; }
  .spacer { flex: 1; }
  input, select { font: inherit; padding: 6px 8px; border-radius: 8px; border: 1px solid var(--divider-color);
                  background: var(--card-background-color, #fff); color: var(--primary-text-color); min-width: 0; }
  input { flex: 1; min-width: 140px; }
  input.narrow { flex: 0 0 80px; min-width: 80px; }
  label { width: 130px; font-size: .9em; color: var(--secondary-text-color); }
  .room-row { border-bottom: 1px solid var(--divider-color); padding: 2px 0; }
  .owner { width: 110px; }
  .icon-btn.big { width: 44px; height: 44px; justify-content: center; align-items: center; }
  .picker { padding: 8px 0 8px 52px; }
  .presets { display: grid; grid-template-columns: repeat(auto-fill, minmax(86px, 1fr)); gap: 6px; }
  .preset { border: 1px solid var(--divider-color); background: none; border-radius: 10px; padding: 6px;
            display: flex; flex-direction: column; align-items: center; gap: 2px; font-size: .72em; }
  .preset.on { border-color: var(--primary-color); color: var(--primary-color); }
  .mapping { display: grid; grid-template-columns: minmax(0, 3fr) minmax(280px, 2fr); gap: 14px; }
  @media (max-width: 900px) { .mapping { grid-template-columns: 1fr; } }
  .seg-list { max-height: 640px; overflow: auto; }
  .seg-row { padding: 4px 6px; border-radius: 8px; flex-wrap: nowrap; }
  .seg-row.sel { background: rgba(var(--rgb-primary-color, 3,169,244), .15); }
  .seg-name { flex: 1; cursor: pointer; }
  .seg-row select { max-width: 50%; }
  .swatch { width: 14px; height: 14px; border-radius: 4px; flex: 0 0 14px; }
  .robots-pick .btn { margin-right: 4px; }
`;

customElements.get("vacuum-assistant-card") || customElements.define("vacuum-assistant-card", VacuumAssistantCard);
customElements.get("vacuum-assistant-panel") || customElements.define("vacuum-assistant-panel", VacuumAssistantPanel);
customElements.get("vacuum-assistant-card-editor") ||
  customElements.define("vacuum-assistant-card-editor", VacuumAssistantCardEditor);

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "vacuum-assistant-card")) {
  window.customCards.push({
    type: "vacuum-assistant-card",
    name: "Vacuum Assistant",
    description: "Pick rooms, mode and passes, start/pause/stop Valetudo robots with live ETA.",
    preview: true,
  });
}
console.info(`%c VACUUM-ASSISTANT %c ${VERSION} `, "background:#03a9f4;color:#fff", "");
