// Runs the REAL views/component.html frame script (the `process-card` kind) against a tiny stub
// DOM and a fake host parent window, then asserts the handshake, rendering and bridge traffic.
// A second, optional test loads the real page in headless Chrome at a 360px viewport to check
// that no process field is clipped; it is skipped (with a reason) when no Chrome is installed.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createServer } from "node:http";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const PAGE = fileURLToPath(new URL("../../views/component.html", import.meta.url));
const HTML = readFileSync(PAGE, "utf8");
const SCRIPT = HTML.match(/<script id="pm-frame">([\s\S]*?)<\/script>/)[1];
const STYLE = HTML.match(/<style>([\s\S]*?)<\/style>/)[1];
const NONCE = "0123456789abcdef0123456789abcdef";
const PAIR = "feedfacefeedface";

// ── stub DOM ──────────────────────────────────────────────────────────────────

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

class Text {
  constructor(t) {
    this.nodeType = 3;
    this.data = String(t);
  }
  get textContent() {
    return this.data;
  }
  get outerHTML() {
    return esc(this.data);
  }
}

class El {
  constructor(tag, ns) {
    this.nodeType = 1;
    this.tagName = tag.toUpperCase();
    this.ns = ns || null;
    this.children = [];
    this.attrs = {};
    this.listeners = {};
    this.disabled = false;
    this.style = { props: {}, setProperty: (k, v) => (this.style.props[k] = v) };
  }
  get className() {
    return this.attrs.class || "";
  }
  set className(v) {
    this.attrs.class = String(v);
  }
  get classes() {
    return this.className.split(/\s+/).filter(Boolean);
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
  }
  getAttribute(k) {
    return k in this.attrs ? this.attrs[k] : null;
  }
  get textContent() {
    return this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this.children = [new Text(v)];
  }
  set innerHTML(_v) {
    throw new Error("innerHTML must never be used");
  }
  get innerHTML() {
    return this.children.map((c) => c.outerHTML).join("");
  }
  get outerHTML() {
    const a = Object.entries(this.attrs).map(([k, v]) => ` ${k}="${esc(v)}"`).join("");
    const t = this.tagName.toLowerCase();
    return `<${t}${a}>${this.innerHTML}</${t}>`;
  }
  appendChild(n) {
    assert.ok(n instanceof El || n instanceof Text, "only real nodes are appended");
    this.children.push(n);
    return n;
  }
  replaceChildren(...nodes) {
    this.children = [];
    nodes.forEach((n) => this.appendChild(n));
  }
  addEventListener(type, fn) {
    (this.listeners[type] ||= []).push(fn);
  }
  click() {
    if (this.disabled) return;
    (this.listeners.click || []).forEach((fn) => fn({ target: this }));
  }
  all(pred, out = []) {
    for (const c of this.children) {
      if (c instanceof El) {
        if (pred(c)) out.push(c);
        c.all(pred, out);
      }
    }
    return out;
  }
  byClass(cls) {
    return this.all((n) => n.classes.includes(cls));
  }
  one(cls) {
    return this.byClass(cls)[0];
  }
  get scrollHeight() {
    return 240;
  }
}

/** Boot the real frame script. Returns the fake host plus helpers. */
function boot({ hash = `#pair=${PAIR}`, timers } = {}) {
  const posted = [];
  const parent = { postMessage: (msg, target) => posted.push({ msg: JSON.parse(JSON.stringify(msg)), target }) };
  const stranger = { postMessage() {} };
  const root = new El("div");
  const body = new El("body");
  const documentElement = new El("html");
  const listeners = [];
  const window = {
    parent,
    addEventListener: (type, fn) => type === "message" && listeners.push(fn),
  };
  const document = {
    documentElement,
    body,
    getElementById: (id) => (id === "pm-root" ? root : null),
    createElement: (t) => new El(t),
    createElementNS: (ns, t) => new El(t, ns),
    createTextNode: (t) => new Text(t),
  };
  const pending = [];
  const ctx = vm.createContext({
    window,
    document,
    location: { hash, pathname: "/plugins/process-manager/component" },
    setTimeout: timers?.setTimeout || ((fn, ms) => (pending.push({ fn, ms }), pending.length)),
    clearTimeout: () => {},
    Date,
    JSON,
    Math,
    Object,
    Array,
    String,
    Number,
    isFinite,
    isNaN,
  });
  vm.runInContext(SCRIPT, ctx, { filename: "component.html#pm-frame" });
  const deliver = (data, source = parent) => listeners.forEach((fn) => fn({ data, source }));
  const sent = (type) => posted.filter((p) => p.msg.type === type).map((p) => p.msg);
  return { posted, sent, deliver, root, documentElement, parent, stranger, pending };
}

function init(host, props, { nonce = NONCE, theme = {} } = {}) {
  host.deliver({ type: "protoComponent:init", props, theme, nonce });
}

const SUMMARY = {
  count: 412, cpu_machine_pct: 49, cpu_cores: 10, mem_total_mb: 18227,
  top_cpu: { name: "WindowServer", pid: 151, cpu: 88.4 }, top_mem: { name: "Chrome Helper", pid: 902, mem_mb: 2150 },
};
const row = (over) => ({
  name: "node", pid: 4242, user: "alice", cpu: 12.5, mem_mb: 300, elapsed: "2h 03m",
  protected: null, owner_note: null, ...over,
});
const listProps = (over) => ({
  v: 1, mode: "list", captured_at: "2026-11-28T12:34:00Z", sort: "cpu", summary: SUMMARY,
  rows: [row(), row({ name: "launchd", pid: 1, user: "root", protected: "core OS process", owner_note: "owned by root" })],
  total: 412, ...over,
});
const detailProps = (over) => ({
  v: 1, mode: "detail", captured_at: 1795865424, pid: 4242, name: "node", user: "alice", status: "running",
  cpu: 12.5, mem_mb: 300, elapsed: "2h 03m", protected: null, owner_note: "owned by you",
  parent: { pid: 1, name: "launchd" }, children: [{ pid: 4300, name: "esbuild" }], children_total: 3, ...over,
});

// ── handshake ─────────────────────────────────────────────────────────────────

test("ready is posted once with the pair; only the parent's first init is accepted", () => {
  const host = boot();
  assert.deepEqual(host.sent("protoComponent:ready"), [{ type: "protoComponent:ready", pair: PAIR }]);
  assert.equal(host.posted[0].target, "*");

  // A non-parent window can't initialise the frame.
  host.deliver({ type: "protoComponent:init", props: listProps({ rows: [row({ name: "evil" })] }), nonce: NONCE }, host.stranger);
  assert.equal(host.root.children.length, 0);
  assert.equal(host.sent("protoComponent:height").length, 0);

  init(host, listProps());
  assert.match(host.root.textContent, /launchd/);
  // A second init — even from the parent — is ignored.
  init(host, listProps({ rows: [row({ name: "second-init" })] }));
  assert.doesNotMatch(host.root.textContent, /second-init/);
  assert.equal(host.sent("protoComponent:ready").length, 1);
  // Height is posted after a render.
  const h = host.sent("protoComponent:height");
  assert.ok(h.length >= 1 && typeof h[0].height === "number" && h[0].height > 0);
});

test("no #pair ⇒ no ready (pre-handshake host); an init still renders", () => {
  const host = boot({ hash: "" });
  assert.equal(host.sent("protoComponent:ready").length, 0);
  init(host, listProps());
  assert.match(host.root.textContent, /Processes/);
});

test("theme tokens apply on init and on theme messages; non --pl-* or unsafe values are dropped", () => {
  const host = boot();
  init(host, listProps(), { theme: { "--pl-color-bg": "#101010", color: "red", "--pl-color-fg": "x;}<script>" } });
  assert.equal(host.documentElement.style.props["--pl-color-bg"], "#101010");
  assert.equal(host.documentElement.style.props.color, undefined);
  assert.equal(host.documentElement.style.props["--pl-color-fg"], undefined);
  const before = host.sent("protoComponent:height").length;
  host.deliver({ type: "protoComponent:theme", theme: { "--pl-color-bg": "#fafafa" } });
  assert.equal(host.documentElement.style.props["--pl-color-bg"], "#fafafa");
  assert.ok(host.sent("protoComponent:height").length > before);
  host.deliver({ type: "protoComponent:theme", theme: { "--pl-color-bg": "#000" } }, host.stranger);
  assert.equal(host.documentElement.style.props["--pl-color-bg"], "#fafafa");
});

// ── list / find ───────────────────────────────────────────────────────────────

test("list: stats show count, CPU of N cores, memory, busiest and largest", () => {
  const host = boot();
  init(host, listProps());
  const sec = host.root.children[0];
  assert.equal(sec.tagName, "SECTION");
  assert.ok(sec.classes.includes("pm"));
  assert.equal(sec.getAttribute("aria-label"), "Process list");
  const nums = sec.byClass("pl-stat__num").map((n) => n.textContent);
  assert.deepEqual(nums, ["412", "49% of 10 cores", "17.8 GB"]);
  assert.equal(sec.byClass("pl-stat").length, 3);
  assert.ok(sec.one("pl-stats") && sec.one("pl-card"));
  assert.equal(sec.one("pm-top-cpu").textContent, "WindowServer · PID 151 · 88% CPU");
  assert.equal(sec.one("pm-top-mem").textContent, "Chrome Helper · PID 902 · 2.1 GB");
});

test("list: accessible table with caption/headers, every field, protection and owner markers", () => {
  const host = boot();
  init(host, listProps());
  const sec = host.root.children[0];
  const table = sec.one("pl-table");
  assert.equal(table.tagName, "TABLE");
  const caption = table.children.find((c) => c.tagName === "CAPTION");
  assert.ok(caption.classes.includes("pl-table__caption"));
  assert.match(caption.textContent, /Top 2 of 412 processes by CPU/);
  const ths = table.all((n) => n.tagName === "TH");
  assert.deepEqual(ths.map((t) => t.textContent), ["Name", "PID", "User", "CPU", "Memory", "Running"]);
  assert.ok(ths.every((t) => t.getAttribute("scope") === "col"));
  const [mine, launchd] = table.byClass("pm-row");
  const cells = mine.children.map((c) => c.textContent);
  assert.equal(mine.one("pm-name").textContent, "node");
  assert.deepEqual(cells.slice(1), ["4242", "alice", "13%", "300 MB", "2h 03m"]);
  // The narrow-width subline carries the folded fields so nothing is lost at ≤520px.
  assert.equal(mine.one("pm-sub").textContent, "PID 4242 · alice · 300 MB · running 2h 03m");
  assert.equal(mine.byClass("pm-protected").length, 0);
  // Protected: a neutral (aria-hidden, currentColor) lock plus visible text and reason.
  const prot = launchd.one("pm-protected");
  assert.equal(prot.textContent, "protected: core OS process");
  const lock = prot.children[0];
  assert.equal(lock.tagName, "SVG");
  assert.equal(lock.getAttribute("aria-hidden"), "true");
  assert.equal(launchd.one("pm-owner").textContent, "owned by root");
  // Narrow-hidden columns are exactly PID, user, memory and running.
  assert.deepEqual(mine.byClass("pm-wide").map((c) => c.textContent), ["4242", "alice", "300 MB", "2h 03m"]);
});

test("find: query in title, rows capped at 10; empty find shows an empty state", () => {
  const host = boot();
  const many = Array.from({ length: 14 }, (_, i) => row({ pid: 100 + i, name: `p${i}` }));
  init(host, listProps({ mode: "find", query: "node", rows: many, total: 14 }));
  const sec = host.root.children[0];
  assert.equal(sec.getAttribute("aria-label"), "Process search results");
  assert.match(sec.one("pm-title").textContent, /Processes matching “node”/);
  assert.equal(sec.byClass("pm-row").length, 10);
  assert.match(sec.one("pl-table__caption-title").textContent, /Top 10 of 14/);

  const empty = boot();
  init(empty, listProps({ mode: "find", query: "nothing-here", rows: [], total: 0 }));
  const e = empty.root.children[0];
  assert.equal(e.one("pl-empty").textContent, "No processes match “nothing-here”.");
  assert.equal(e.byClass("pl-table").length, 0);
});

test("hostile strings render as text, never as HTML", () => {
  const host = boot();
  const evil = '<img src=x onerror="alert(1)">';
  init(host, listProps({
    mode: "find", query: evil,
    rows: [row({ name: evil, user: "<b>u</b>", protected: "<script>x</script>", owner_note: "<i>o</i>" })],
  }));
  const sec = host.root.children[0];
  assert.equal(sec.all((n) => ["IMG", "SCRIPT", "B", "I"].includes(n.tagName)).length, 0);
  assert.equal(sec.one("pm-name").textContent, evil);
  const html = host.root.innerHTML;
  assert.ok(html.includes("&lt;img src=x onerror=&quot;alert(1)&quot;&gt;"));
  assert.ok(!html.includes("<img"));
});

test("invalid props (bad v or mode) render a safe fallback, no reads", () => {
  const host = boot();
  init(host, { v: 2, mode: "detail", pid: 1 });
  assert.match(host.root.textContent, /can’t be shown/);
  assert.equal(host.sent("protoComponent:read").length, 0);
});

// ── detail ────────────────────────────────────────────────────────────────────

test("detail: one correlated card/<pid> read with the nonce; skeleton then command", () => {
  const host = boot();
  init(host, detailProps());
  const reads = host.sent("protoComponent:read");
  assert.equal(reads.length, 1);
  assert.equal(reads[0].path, "card/4242");
  assert.equal(reads[0].nonce, NONCE);
  assert.equal(typeof reads[0].cid, "number");
  let sec = host.root.children[0];
  assert.equal(sec.getAttribute("aria-label"), "Process details");
  assert.ok(sec.byClass("pl-skel").length >= 1, "loading skeleton");
  // Snapshot facts are visible while loading.
  assert.match(sec.textContent, /launchd \(PID 1\)/);
  assert.match(sec.textContent, /esbuild \(PID 4300\)/);
  assert.match(sec.textContent, /and 2 more/);
  assert.equal(sec.one("pm-owner").textContent, "owned by you");

  // An uncorrelated result is ignored.
  host.deliver({ type: "protoComponent:readResult", cid: reads[0].cid + 99, ok: true, status: 200, json: { command: "WRONG" } });
  assert.ok(host.root.children[0].byClass("pl-skel").length >= 1);
  // A non-parent result is ignored too.
  host.deliver({ type: "protoComponent:readResult", cid: reads[0].cid, ok: true, status: 200, json: { command: "WRONG" } }, host.stranger);
  assert.ok(host.root.children[0].byClass("pl-skel").length >= 1);

  const long = "<b>node</b> " + "x".repeat(2500);
  host.deliver({ type: "protoComponent:readResult", cid: reads[0].cid, ok: true, status: 200, json: { command: long.slice(0, 2000), command_truncated: true } });
  sec = host.root.children[0];
  const pre = sec.one("pm-cmd");
  assert.equal(pre.tagName, "PRE");
  assert.equal(pre.textContent.length, 2000);
  assert.ok(pre.textContent.startsWith("<b>node</b>"));
  assert.equal(sec.all((n) => n.tagName === "B").length, 0);
  assert.match(sec.textContent, /first 2000 characters/);
  assert.equal(sec.byClass("pl-skel").length, 0);
  // One-time: no further read, and no timer-driven polling.
  assert.equal(host.sent("protoComponent:read").length, 1);
});

test("detail: 404 ⇒ exited state with the snapshot kept", () => {
  const host = boot();
  init(host, detailProps());
  const [r] = host.sent("protoComponent:read");
  host.deliver({ type: "protoComponent:readResult", cid: r.cid, ok: false, status: 404, error: "not found" });
  const sec = host.root.children[0];
  const ex = sec.one("pm-exited");
  assert.ok(ex.classes.includes("pl-callout"));
  assert.match(ex.textContent, /Process 4242 has exited/);
  assert.match(sec.textContent, /2h 03m/);
  assert.equal(sec.byClass("pl-alert").length, 0);
});

test("detail: error ⇒ alert with Try again, which sends one fresh correlated read", () => {
  const host = boot();
  init(host, detailProps());
  const [r1] = host.sent("protoComponent:read");
  host.deliver({ type: "protoComponent:readResult", cid: r1.cid, ok: false, status: 500, json: { detail: "engine <exploded>" } });
  let sec = host.root.children[0];
  const alert = sec.one("pm-read-error");
  assert.equal(alert.getAttribute("role"), "alert");
  assert.ok(alert.classes.includes("pl-alert--error"));
  assert.match(alert.textContent, /engine <exploded>/);
  assert.match(sec.textContent, /launchd \(PID 1\)/, "snapshot stays visible");
  const retry = alert.all((n) => n.tagName === "BUTTON")[0];
  assert.equal(retry.textContent, "Try again");
  retry.click();
  const reads = host.sent("protoComponent:read");
  assert.equal(reads.length, 2);
  assert.notEqual(reads[1].cid, r1.cid);
  assert.equal(reads[1].path, "card/4242");
  sec = host.root.children[0];
  assert.ok(sec.byClass("pl-skel").length >= 1);
  // The stale first cid can no longer land.
  host.deliver({ type: "protoComponent:readResult", cid: r1.cid, ok: true, status: 200, json: { command: "stale" } });
  assert.ok(host.root.children[0].byClass("pl-skel").length >= 1);
  host.deliver({ type: "protoComponent:readResult", cid: reads[1].cid, ok: true, status: 200, json: { command: "node server.js" } });
  assert.equal(host.root.children[0].one("pm-cmd").textContent, "node server.js");
});

test("detail: a read that never answers times out into the error state", () => {
  const host = boot();
  init(host, detailProps());
  assert.equal(host.pending.length, 1);
  host.pending[0].fn();
  assert.match(host.root.children[0].one("pm-read-error").textContent, /timed out/);
});

test("detail: no nonce ⇒ no read, no Open button, a quiet note instead", () => {
  const host = boot();
  init(host, detailProps(), { nonce: null });
  assert.equal(host.sent("protoComponent:read").length, 0);
  const sec = host.root.children[0];
  assert.equal(sec.byClass("pm-open").length, 0);
  assert.match(sec.textContent, /command line is not available/);
});

test("detail props never carry a command into the rendered snapshot", () => {
  const host = boot();
  init(host, detailProps({ command: "SECRET --token=abc" }));
  assert.doesNotMatch(host.root.textContent, /SECRET/);
});

// ── stop ──────────────────────────────────────────────────────────────────────

test("stop: success, still running and refused callouts", () => {
  const cases = [
    [{ ok: true, exited: true, action: "quit", message: "Stopped." }, "success", /Stopped node \(PID 4242\)/],
    [{ ok: true, exited: true, action: "force quit", message: "" }, "success", /Force quit node/],
    [{ ok: true, exited: false, action: "quit", message: "Still alive after 3s." }, "warning", /still running/],
    [{ ok: false, exited: null, action: null, message: "launchd is protected <core>" }, "error", /Stop refused/],
  ];
  for (const [over, kind, re] of cases) {
    const host = boot();
    init(host, { v: 1, mode: "stop", captured_at: "2026-11-28T12:00:00Z", pid: 4242, name: "node", ...over });
    const sec = host.root.children[0];
    assert.equal(sec.getAttribute("aria-label"), "Stop result");
    const c = sec.one("pm-stop");
    assert.ok(c.classes.includes("pl-callout") && c.classes.includes(`pl-callout--${kind}`), kind);
    assert.match(c.textContent, re);
    if (over.message) assert.ok(c.textContent.includes(over.message));
    // No destructive buttons in any mode.
    const labels = sec.all((n) => n.tagName === "BUTTON").map((b) => b.textContent);
    assert.deepEqual(labels, ["Open in Processes"]);
  }
});

// ── open in Processes ──────────────────────────────────────────────────────────

test("Open in Processes: openView main with nonce, no focus payload; refusal shows a quiet note", () => {
  const host = boot();
  init(host, listProps());
  const btn = () => host.root.children[0].one("pm-open");
  btn().click();
  const ov = host.sent("protoComponent:openView");
  assert.equal(ov.length, 1);
  assert.equal(ov[0].view, "main");
  assert.equal(ov[0].nonce, NONCE);
  assert.deepEqual(Object.keys(ov[0].message), ["type"], "no pid / focus target");
  assert.ok(btn().disabled, "pending while the host decides");
  btn().click();
  assert.equal(host.sent("protoComponent:openView").length, 1);

  // Mismatched cid / stranger are ignored.
  host.deliver({ type: "protoComponent:bridgeResult", cid: ov[0].cid + 5, ok: false, error: "nope" });
  host.deliver({ type: "protoComponent:bridgeResult", cid: ov[0].cid, ok: false, error: "nope" }, host.stranger);
  assert.ok(btn().disabled);

  const mobile = "Open this view from the menu — a component can't switch the screen on mobile.";
  host.deliver({ type: "protoComponent:bridgeResult", cid: ov[0].cid, ok: false, error: mobile });
  const note = host.root.children[0].one("pm-foot").one("pm-note");
  assert.equal(note.textContent, mobile);
  assert.equal(note.getAttribute("role"), "status");
  assert.ok(!btn().disabled);

  btn().click();
  const ov2 = host.sent("protoComponent:openView")[1];
  host.deliver({ type: "protoComponent:bridgeResult", cid: ov2.cid, ok: true });
  assert.equal(host.root.children[0].one("pm-foot").byClass("pm-note").length, 0);
});

test("Open in Processes is hidden without a nonce", () => {
  const host = boot();
  init(host, listProps(), { nonce: "" });
  assert.equal(host.root.children[0].byClass("pm-open").length, 0);
});

// ── static page checks ──────────────────────────────────────────────────────────

test("page: slug-aware kit stylesheet, DS classes, tokens only, no fetch/auth/destructive paths", () => {
  assert.match(HTML, /location\.pathname\.split\('\/plugins\/'\)\[0\]/);
  assert.match(HTML, /\/_ds\/plugin-kit\.css/);
  for (const forbidden of [/\bfetch\s*\(/, /XMLHttpRequest/, /localStorage/, /sessionStorage/, /Authorization/i, /[Bb]earer/, /innerHTML/, /setInterval/, /\/stop\b/, /eval\(/]) {
    assert.doesNotMatch(SCRIPT, forbidden, String(forbidden));
  }
  // Colours come only from --pl-* tokens: no hex / rgb / named colours in the frame CSS.
  assert.doesNotMatch(STYLE, /#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(/);
  for (const m of STYLE.matchAll(/(?:^|[;{\s])(color|background|background-color|border-color)\s*:\s*([^;}]+)/g)) {
    assert.match(m[2], /^\s*var\(--pl-|^\s*none\b|^\s*transparent\b/, `${m[1]}: ${m[2]}`);
  }
  // Secondary text is fg-muted, never fg-subtle.
  assert.doesNotMatch(HTML, /fg-subtle/);
  // Layout classes are pm-*; DS classes used are real kit classes.
  for (const cls of ["pl-card", "pl-stats", "pl-stat__num", "pl-stat__label", "pl-table", "pl-table__caption", "pl-callout", "pl-empty", "pl-btn", "pl-alert", "pl-skel"]) {
    assert.ok(SCRIPT.includes(`'${cls}`) || SCRIPT.includes(` ${cls}`) || SCRIPT.includes(`${cls}'`), cls);
  }
  assert.match(STYLE, /@media \(max-width: 520px\)/);
});

// ── real browser: 360px layout ─────────────────────────────────────────────────

function findChrome() {
  const candidates = [
    process.env.CHROME_PATH,
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p)) || null;
}

const CHROME = findChrome();

test(
  "real browser: at 360px every process field stays visible with no horizontal clipping",
  { skip: CHROME ? false : "no Chrome/Chromium found (set CHROME_PATH) — the stub-DOM tests above still cover the subline content" },
  async () => {
    // Serve the real page from <tmp>/plugins/process-manager/component.html so the slug-aware
    // base resolves the kit at <tmp>/_ds/plugin-kit.css (a minimal stand-in for the DS table
    // rules: the real kit isn't vendored here). A host harness page frames it exactly like the
    // console does — sandbox="allow-scripts", 360px wide, `#pair=` — answers the paired ready
    // with one init, and the frame-side probe reports its layout back over postMessage.
    const dir = mkdtempSync(join(tmpdir(), "pm-frame-"));
    mkdirSync(join(dir, "_ds"));
    mkdirSync(join(dir, "plugins", "process-manager"), { recursive: true });
    writeFileSync(
      join(dir, "_ds", "plugin-kit.css"),
      ".pl-table{width:100%;border-collapse:collapse;font-size:13px}.pl-table th,.pl-table td{padding:8px 12px}" +
        ".pl-stats{display:grid;grid-template-columns:repeat(2,1fr);gap:1.5rem 2rem}.pl-card{padding:16px;border:1px solid}" +
        "@media (min-width:640px){.pl-stats{grid-template-columns:repeat(var(--pl-stats-cols,4),1fr)}}",
    );
    const props = listProps({
      rows: [
        row({ name: "com.apple.WebKit.WebContent.extremely-long-process-name-without-breaks", user: "_windowserver_long_user", elapsed: "12d 03h 44m" }),
        row({ name: "launchd", pid: 1, user: "root", protected: "core OS process", owner_note: "owned by root" }),
      ],
    });
    const probe = `<script>
      window.addEventListener("message", function (e) {
        if (!e.data || e.data.type !== "protoComponent:init") return;
        // Our listener runs after the frame's own, so the card is already rendered; measure
        // once the page (and its kit stylesheet) has loaded.
        var measure = function () {
          var vw = document.documentElement.clientWidth;
          var out = { vw: vw, scrollW: document.documentElement.scrollWidth, rows: [] };
          document.querySelectorAll(".pm-row").forEach(function (tr) {
            var r = { visible: {}, clipped: [] };
            tr.querySelectorAll(".pm-name, .pm-sub, .pm-c-cpu, .pm-protected, .pm-owner").forEach(function (n) {
              var b = n.getBoundingClientRect();
              var shown = getComputedStyle(n).display !== "none" && b.width > 0 && b.height > 0;
              r.visible[n.className] = shown;
              if (shown && (b.left < 0 || b.right > vw + 0.5 || n.scrollWidth > n.clientWidth + 1)) r.clipped.push(n.className);
            });
            r.sub = (tr.querySelector(".pm-sub") || {}).textContent;
            out.rows.push(r);
          });
          var t = document.querySelector(".pl-table");
          out.kitLoaded = !!t && getComputedStyle(t).borderCollapse === "collapse";
          out.wideHidden = Array.prototype.every.call(document.querySelectorAll(".pm-wide"), function (n) {
            return getComputedStyle(n).display === "none";
          });
          parent.postMessage({ type: "probe:result", out: out }, "*");
        };
        if (document.readyState === "complete") measure();
        else window.addEventListener("load", measure);
      });
    </script>`;
    const page = join(dir, "plugins", "process-manager", "component.html");
    writeFileSync(page, HTML.replace("</body>", probe + "</body>"));
    const harness = join(dir, "host.html");
    writeFileSync(
      harness,
      `<!doctype html><html><body style="margin:0">
      <script>
        // Listen first, then mount the frame, so its ready can never beat the listener.
        var f = document.createElement("iframe"), got = { ready: 0, heights: 0 };
        f.setAttribute("sandbox", "allow-scripts");
        f.style.cssText = "width:360px;height:900px;border:0";
        window.addEventListener("message", function (e) {
          if (e.source !== f.contentWindow || !e.data) return;
          var d = e.data;
          if (d.type === "protoComponent:ready" && d.pair === "${PAIR}") {
            got.ready++;
            f.contentWindow.postMessage({ type: "protoComponent:init", props: ${JSON.stringify(props)}, theme: {}, nonce: "${NONCE}" }, "*");
          } else if (d.type === "protoComponent:height") { got.heights++; got.height = d.height; }
          else if (d.type === "probe:result") {
            d.out.ready = got.ready; d.out.heights = got.heights; d.out.height = got.height;
            // Report to the test's server (the harness is a normal same-origin page; only
            // the framed component is sandboxed and never makes a request of its own).
            var x = new XMLHttpRequest();
            x.open("POST", "/result");
            x.send(JSON.stringify(d.out));
          }
        });
        f.src = "/plugins/process-manager/component.html#pair=${PAIR}";
        document.body.insertBefore(f, document.body.firstChild);
      </script></body></html>`,
    );
    let report;
    const reported = new Promise((r) => (report = r));
    const server = createServer((req, resp) => {
      const path = decodeURIComponent(new URL(req.url, "http://x").pathname);
      if (req.method === "POST" && path === "/result") {
        let body = "";
        req.on("data", (c) => (body += c));
        req.on("end", () => {
          resp.writeHead(204).end();
          report(body);
        });
        return;
      }
      const file = join(dir, path);
      if (!file.startsWith(dir) || !existsSync(file)) return resp.writeHead(404).end();
      resp.writeHead(200, { "content-type": file.endsWith(".css") ? "text/css" : "text/html; charset=utf-8" });
      resp.end(readFileSync(file));
    });
    await new Promise((r) => server.listen(0, "127.0.0.1", r));
    const url = `http://127.0.0.1:${server.address().port}/host.html`;
    const child = spawn(
      CHROME,
      ["--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars", "--no-first-run",
        "--no-default-browser-check", `--user-data-dir=${join(dir, "profile")}`, "--window-size=800,1200", url],
      { stdio: ["ignore", "ignore", "pipe"] },
    );
    let stderr = "";
    child.stderr.on("data", (c) => (stderr += c));
    const exited = new Promise((r) => child.on("close", r));
    let timer;
    const timeout = new Promise((_, rej) => (timer = setTimeout(() => rej(new Error("no probe result in 45s: " + stderr.slice(-1500))), 45000)));
    let body;
    try {
      body = await Promise.race([reported, timeout]);
    } finally {
      clearTimeout(timer);
      child.kill("SIGKILL");
      await exited;
      server.close();
    }
    const out = JSON.parse(body);
    assert.ok(out.vw <= 360, `viewport ${out.vw}`);
    assert.ok(out.scrollW <= out.vw, `no horizontal overflow (${out.scrollW} > ${out.vw})`);
    assert.equal(out.rows.length, 2);
    for (const r of out.rows) {
      assert.ok(r.visible["pm-name"] && r.visible["pm-sub"] && r.visible["pm-c-cpu pm-num"], JSON.stringify(r));
      assert.deepEqual(r.clipped, [], JSON.stringify(r));
    }
    assert.equal(out.rows[0].sub, "PID 4242 · _windowserver_long_user · 300 MB · running 12d 03h 44m");
    assert.ok(out.rows[1].visible["pm-protected"] && out.rows[1].visible["pm-owner"]);
    assert.ok(out.wideHidden, "PID/user/memory/running columns fold into the subline at 360px");
    assert.equal(out.ready, 1, "one ready from the sandboxed frame");
    assert.ok(out.kitLoaded, "slug-aware base resolved <root>/_ds/plugin-kit.css from /plugins/process-manager/");
    assert.ok(out.heights >= 1, "height posted after render");
    assert.ok(out.height > 0 && out.height < 900, `content height, not the viewport (${out.height})`);
  },
);
