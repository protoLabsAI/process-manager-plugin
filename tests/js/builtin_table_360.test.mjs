// 360px browser proof for the BUILT-IN chat cards (core `table` / `keyvalue`, builtin_cards.py).
//
// Renders the real payloads (built by running python against the real builtin_cards.py) with
// the host's real markup and CSS in headless Chrome, at a 360px phone width, and asserts that
// no table column is clipped and the cards never scroll horizontally.
//
// Network inputs, fetched at test time (no repo copies of host or DS files):
//   - @protolabsai/ui-css@0.76.0 (`npm pack` + `tar -xzf`): `.pl-table` th/td rules.
//   - @protolabsai/design@0.14.1 (same way): the `--pl-*` tokens + base layer. This is the exact
//     version ui-css 0.76.0 pins in its `dependencies`; without it every `var(--pl-space-*)`
//     padding would resolve to 0 and the measurement would be optimistic.
//   - protoAgent v0.263.0 (commit PROTOAGENT_SHA): apps/web/src/chat/chat-component.css (the
//     `.chat-comp` card: padding, border, `overflow-x: auto`) and ChatComponent.tsx, whose
//     TableComponent / KeyValueComponent markup is mirrored below and checked against it.
//   - @protolabsai/ui@0.76.0 (`npm pack`): src/data.tsx, whose Table/THead/TBody/Tr/Th/Td
//     elements and classes are mirrored below and checked against it.
//
// Layout assumption (documented in PROTO.md): a 360px-wide phone viewport whose chat transcript
// column has a 16px gutter on each side, so the `.chat-comp` card's border box is 328px wide.
// That is at least as tight as the console's mobile transcript; a looser gutter only helps.
//
// Fail closed: with env CI set, a missing Chrome, python, npm/network or CSS source FAILS this
// test with a clear message. Only a local run (CI unset) may skip.
import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, normalize } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../..", import.meta.url));
const PROTOAGENT_SHA = "824d1ea0ad69d587c5d4ccc7ec33b2d6fe9200dd"; // protoAgent v0.263.0
const RAW = `https://raw.githubusercontent.com/protoLabsAI/protoAgent/${PROTOAGENT_SHA}/apps/web/src/chat`;
const UI_CSS = "@protolabsai/ui-css@0.76.0";
const DESIGN = "@protolabsai/design@0.14.1"; // ui-css 0.76.0's pinned tokens dependency
const UI = "@protolabsai/ui@0.76.0";
const PHONE = 360; // viewport width
const GUTTER = 16; // transcript padding on each side (assumption, see header)
const IN_CI = !!process.env.CI;

/** A required input is missing: fail in CI, skip locally. */
class Unavailable extends Error {}
function need(ok, what) {
  if (!ok) throw new Unavailable(what);
}

function findChrome() {
  const candidates = [
    process.env.CHROME_PATH,
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
  ].filter(Boolean);
  return candidates.find((p) => existsSync(p)) || null;
}

function findPython() {
  for (const cmd of [process.env.PYTHON, "python3", "python"].filter(Boolean)) {
    const r = spawnSync(cmd, ["-I", "-c", "import sys; assert sys.version_info >= (3, 9)"], { encoding: "utf8" });
    if (r.status === 0) return cmd;
  }
  return null;
}

// ── fixtures from the REAL builtin_cards.py ─────────────────────────────────────────────
const FIXTURES_PY = String.raw`
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("builtin_cards", sys.argv[1])
bc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bc)

WHEN = "2026-11-28T14:05:09+00:00"
NAMES = [
    "com.apple.WebKit.WebContent.extremely-long-process-name",
    "WWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWWW",
    "MMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMM",
    "\U0001F525" * 30,
    "\u6f22\u5b57\u30d7\u30ed\u30bb\u30b9" * 6,
    "Google Chrome Helper (Renderer) with a very long tail",
    "node_modules/.bin/some-extremely-long-tool-name",
    "a" * 80,
    "<script>alert(1)</script>WWWWWWWWWW",
    "launchd",
]
USERS = ["_windowserver_long_user", "WWWWWWWWWWWWWWWWWWWW", "\U0001F525" * 20, "root"]
ELAPSED = ["12d 03h 44m 59s", "WWWWWWWWWWWWWWWWWW", "999d 23h 59m", "1h 02m"]
CPUS = [1234.5, 999.9, 99999.0, 123456.0, 42.0, 3.5, 0.0, 100.0, 888.8, 1000.0]
MEMS = [999.0, 12595.2, 999.4, 1024.0 * 999, 1024.0 * 99.9, 9999999999.0, 0.0, 512.0, 12.3 * 1024, 999.0]

def proc(i):
    return {
        "pid": 99990 + i if i % 2 else 4194304 - i,
        "name": NAMES[i % len(NAMES)],
        "user": USERS[i % len(USERS)],
        "elapsed": ELAPSED[i % len(ELAPSED)],
        "cpu": CPUS[i],
        "mem_mb": MEMS[i],
        "protected": "core OS process" if i in (2, 9) else None,
        "owner_note": "owned by WWWWWWWWWWWWWWWWWWWWWWWW" if i in (3, 9) else None,
        "owned": i % 3 == 0,
        "status": "running",
        "command": "/Applications/Some Extremely Long Application Name.app/Contents/MacOS/" + "W" * 120 + " --flag=" + "x" * 90,
        "parent": {"pid": 1, "name": NAMES[1]},
        "children": [{"pid": 10 + k, "name": NAMES[k]} for k in range(5)],
    }

procs = [proc(i) for i in range(10)]
snap = {
    "processes": procs,
    "summary": {
        "count": 1234, "cpu_machine_pct": 99.9, "cpu_cores": 16, "mem_total_mb": 9999999.0,
        "top_cpu": {"name": NAMES[1], "pid": 1, "cpu": 123456.0},
        "top_mem": {"name": NAMES[2], "pid": 2, "mem_mb": 9999999999.0},
    },
}
cards = {
    "list": bc.list_props(snap, "memory", 10, captured_at=WHEN),
    "find": bc.find_props(snap, "W" * 40, 10, captured_at=WHEN),
    "info": bc.info_props(dict(procs[1], protected="core OS process " + "W" * 60)),
}
for name, card in cards.items():
    assert card is not None, name
    kind, props = card
    why = bc.validate(kind, props)
    assert why is None, (name, why)
print(json.dumps({k: {"kind": v[0], "props": v[1]} for k, v in cards.items()}, ensure_ascii=False))
`;

function buildFixtures(python) {
  const r = spawnSync(python, ["-I", "-c", FIXTURES_PY, join(ROOT, "builtin_cards.py")], { encoding: "utf8", timeout: 60000 });
  assert.equal(r.status, 0, `python fixtures failed: ${r.stderr}`);
  return JSON.parse(r.stdout);
}

// ── network inputs ─────────────────────────────────────────────────────────────────────
function npmUnpack(spec, dest) {
  mkdirSync(dest, { recursive: true });
  const npm = process.platform === "win32" ? "npm.cmd" : "npm";
  const pack = spawnSync(npm, ["pack", spec, "--silent", "--pack-destination", dest], { encoding: "utf8", timeout: 180000 });
  need(pack.status === 0, `npm pack ${spec} failed (${pack.error?.message || pack.stderr?.trim() || pack.status})`);
  const tgz = readdirSync(dest).find((f) => f.endsWith(".tgz"));
  need(tgz, `npm pack ${spec} produced no tarball`);
  const tar = spawnSync("tar", ["-xzf", join(dest, tgz), "-C", dest], { encoding: "utf8", timeout: 60000 });
  need(tar.status === 0, `tar -xzf ${tgz} failed (${tar.error?.message || tar.stderr?.trim()})`);
  return join(dest, "package");
}

async function fetchText(url) {
  let resp;
  try {
    resp = await fetch(url, { signal: AbortSignal.timeout(30000) });
  } catch (err) {
    need(false, `fetch ${url} failed (${err.message})`);
  }
  need(resp.ok, `fetch ${url} → HTTP ${resp.status}`);
  return resp.text();
}

// ── host markup, mirrored from the pinned sources ──────────────────────────────────────
// ChatComponent.tsx TableComponent: div.chat-comp.chat-comp-table > [div.chat-comp-title] >
// DS <Table source>. DS data.tsx Table: table.pl-table > caption.pl-table__caption >
// span.pl-table__source ("Source: " + source), then thead > tr > th, tbody > tr > td.
// KeyValueComponent: div.chat-comp.chat-comp-kv > [title] > dl > div.chat-comp-kv-row > dt + dd.
// Text is set with textContent (JSX escapes). Both sources are asserted to still contain these
// shapes before any measurement, so a drift in the pinned files can't silently pass.
const RENDER_JS = String.raw`
function el(tag, cls, text) {
  var n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}
function title(card, props) {
  var t = typeof props.title === "string" ? props.title : "";
  if (t) card.appendChild(el("div", "chat-comp-title", t));
}
function renderTable(props) {
  var card = el("div", "chat-comp chat-comp-table");
  title(card, props);
  var source = typeof props.source === "string" ? props.source.slice(0, 200) : "";
  var table = el("table", "pl-table");
  if (source) {
    var cap = el("caption", "pl-table__caption");
    cap.appendChild(el("span", "pl-table__source", "Source: " + source));
    table.appendChild(cap);
  }
  if (props.columns.length) {
    var thead = el("thead"), htr = el("tr");
    props.columns.forEach(function (c) { htr.appendChild(el("th", null, String(c))); });
    thead.appendChild(htr);
    table.appendChild(thead);
  }
  var tbody = el("tbody");
  props.rows.forEach(function (r) {
    var tr = el("tr");
    r.forEach(function (c) { tr.appendChild(el("td", null, String(c))); });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  card.appendChild(table);
  return card;
}
function renderKeyValue(props) {
  var card = el("div", "chat-comp chat-comp-kv");
  title(card, props);
  var dl = el("dl");
  props.items.forEach(function (it) {
    var row = el("div", "chat-comp-kv-row");
    row.appendChild(el("dt", null, String(it.label)));
    row.appendChild(el("dd", null, String(it.value)));
    dl.appendChild(row);
  });
  card.appendChild(dl);
  return card;
}
`;

const MEASURE_JS = String.raw`
function contentBox(n) {
  var b = n.getBoundingClientRect(), s = getComputedStyle(n);
  var px = function (v) { return parseFloat(v) || 0; };
  return {
    left: b.left + px(s.borderLeftWidth) + px(s.paddingLeft),
    right: b.right - px(s.borderRightWidth) - px(s.paddingRight),
  };
}
function textBox(n) {
  var r = document.createRange();
  r.selectNodeContents(n);
  var b = r.getBoundingClientRect();
  return { left: b.left, right: b.right, width: b.width };
}
function measure(name, card) {
  var box = contentBox(card), phone = document.getElementById("phone").getBoundingClientRect();
  var cb = card.getBoundingClientRect();
  var out = {
    name: name,
    cardLeft: cb.left, cardRight: cb.right, phoneLeft: phone.left, phoneRight: phone.right,
    box: box, scrollW: card.scrollWidth, clientW: card.clientWidth,
    overflowX: getComputedStyle(card).overflowX, bad: [], cells: 0,
  };
  var check = function (n, where) {
    out.cells++;
    var b = n.getBoundingClientRect(), t = textBox(n);
    var text = n.textContent.replace(/\u200b/g, "");
    if (b.left < box.left - 0.5 || b.right > box.right + 0.5)
      out.bad.push(where + " box [" + b.left.toFixed(1) + "," + b.right.toFixed(1) + "] outside content [" + box.left.toFixed(1) + "," + box.right.toFixed(1) + "]: " + text);
    if (t.width > 0 && (t.left < box.left - 0.5 || t.right > box.right + 0.5))
      out.bad.push(where + " text [" + t.left.toFixed(1) + "," + t.right.toFixed(1) + "] outside content: " + text);
    if (n.scrollWidth > n.clientWidth + 1) out.bad.push(where + " scrolls internally: " + text);
    if (text && t.width <= 0) out.bad.push(where + " text not rendered: " + text);
  };
  card.querySelectorAll("th, td").forEach(function (n) {
    var tr = n.parentElement, row = Array.prototype.indexOf.call(tr.parentElement.children, tr);
    var col = Array.prototype.indexOf.call(tr.children, n);
    check(n, (n.tagName === "TH" ? "th" : "td[" + row + "]") + "[" + col + "]");
  });
  card.querySelectorAll("dt, dd, .chat-comp-title, .pl-table__source").forEach(function (n, i) {
    check(n, n.tagName.toLowerCase() + (n.className ? "." + n.className : "") + "#" + i);
  });
  var t = card.querySelector("table");
  if (t) {
    out.tableRight = t.getBoundingClientRect().right;
    var w = t.style.width;
    t.style.width = "min-content";
    out.minTableW = Math.round(t.getBoundingClientRect().width);
    out.minCols = Array.prototype.map.call(card.querySelectorAll("th"), function (th) { return Math.round(th.getBoundingClientRect().width); });
    t.style.width = w;
    out.colWidths = Array.prototype.map.call(card.querySelectorAll("th"), function (th) { return Math.round(th.getBoundingClientRect().width); });
    var th = card.querySelector("th");
    out.kit = getComputedStyle(t).borderCollapse === "collapse" && /mono/i.test(getComputedStyle(th).fontFamily) &&
      getComputedStyle(th).textTransform === "uppercase" && parseFloat(getComputedStyle(th).paddingLeft) > 0;
    out.lastCols = Array.prototype.map.call(card.querySelectorAll("tbody tr"), function (tr) {
      return [2, 1].map(function (c) {
        var td = tr.children[c], tb = textBox(td);
        return { text: td.textContent, left: tb.left, right: tb.right };
      });
    });
  }
  return out;
}
`;

// Negative control: the pre-fix shaping (16-char runs, long header, wide cells) must be seen
// overflowing, proving the harness detects clipping rather than passing vacuously.
const CONTROL = {
  kind: "table",
  props: {
    title: "control",
    columns: ["Process · PID · user · running", "CPU", "Memory"],
    rows: [["W".repeat(16) + "\u200b" + "W".repeat(16) + " · 4194304", ">99999%", ">999999 GB"]],
    source: "control",
  },
};

function page(fixtures) {
  return `<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=${PHONE}">
<link rel="stylesheet" href="/design/package/css/index.css">
<link rel="stylesheet" href="/ui-css/package/styles.css">
<link rel="stylesheet" href="/chat-component.css">
<style>
  /* The phone: a ${PHONE}px column with a ${GUTTER}px transcript gutter on each side. */
  #phone { width: ${PHONE}px; padding: 0 ${GUTTER}px; box-sizing: border-box; }
</style></head><body>
<div id="phone"></div>
<script>${RENDER_JS}${MEASURE_JS}
var FIX = ${JSON.stringify({ ...fixtures, control: CONTROL })};
window.addEventListener("load", function () {
  var phone = document.getElementById("phone"), cards = {};
  Object.keys(FIX).forEach(function (k) {
    var f = FIX[k];
    cards[k] = phone.appendChild(f.kind === "table" ? renderTable(f.props) : renderKeyValue(f.props));
  });
  var res = Object.keys(cards).map(function (k) { return measure(k, cards[k]); });
  var x = new XMLHttpRequest();
  x.open("POST", "/result");
  x.send(JSON.stringify(res));
});
</script></body></html>`;
}

async function runChrome(chrome, dir) {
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
    const file = normalize(join(dir, path));
    if (!file.startsWith(dir) || !existsSync(file)) return resp.writeHead(404).end();
    resp.writeHead(200, { "content-type": file.endsWith(".css") ? "text/css" : "text/html; charset=utf-8" });
    resp.end(readFileSync(file));
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const url = `http://127.0.0.1:${server.address().port}/index.html`;
  const child = spawn(
    chrome,
    ["--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars", "--no-first-run",
      "--no-default-browser-check", `--user-data-dir=${join(dir, "profile")}`, "--window-size=800,3000", url],
    { stdio: ["ignore", "ignore", "pipe"] },
  );
  let stderr = "";
  child.stderr.on("data", (c) => (stderr += c));
  const exited = new Promise((r) => child.on("close", r));
  let timer;
  const timeout = new Promise((_, rej) => (timer = setTimeout(() => rej(new Error("no measurement from Chrome in 60s: " + stderr.slice(-1500))), 60000)));
  try {
    return JSON.parse(await Promise.race([reported, timeout]));
  } finally {
    clearTimeout(timer);
    child.kill("SIGKILL");
    await exited;
    server.close();
  }
}

test("real browser: built-in process cards keep every column visible at 360px", { timeout: 240000 }, async (t) => {
  const dir = mkdtempSync(join(tmpdir(), "pm-builtin-360-"));
  let fixtures, results;
  try {
    const chrome = findChrome();
    need(chrome, "no Chrome/Chromium found (set CHROME_PATH)");
    const python = findPython();
    need(python, "no python3 found (set PYTHON)");
    fixtures = buildFixtures(python);

    npmUnpack(DESIGN, join(dir, "design"));
    const uiCss = npmUnpack(UI_CSS, join(dir, "ui-css"));
    const ui = npmUnpack(UI, join(dir, "ui"));
    need(existsSync(join(uiCss, "styles.css")) && existsSync(join(uiCss, "styles", "data.css")), `${UI_CSS} has no styles.css/styles/data.css`);
    need(existsSync(join(dir, "design", "package", "css", "index.css")), `${DESIGN} has no css/index.css`);
    const css = await fetchText(`${RAW}/chat-component.css`);
    const tsx = await fetchText(`${RAW}/ChatComponent.tsx`);
    writeFileSync(join(dir, "chat-component.css"), css);

    // The mirrored markup must still match the pinned sources.
    const dataCss = readFileSync(join(uiCss, "styles", "data.css"), "utf8");
    const dataTsx = readFileSync(join(ui, "src", "data.tsx"), "utf8");
    assert.match(css, /\.chat-comp\s*\{[^}]*overflow-x:\s*auto/, "chat-component.css still makes .chat-comp scroll");
    assert.match(dataCss, /\.pl-table th\s*\{/, "ui-css styles .pl-table th");
    for (const shape of ['className="chat-comp chat-comp-table"', 'className="chat-comp chat-comp-kv"', 'className="chat-comp-kv-row"',
      'className="chat-comp-title"', "<Table source={source || undefined}>", "<dt>{asString(it.label)}</dt>", "<dd>{asString(it.value)}</dd>"]) {
      assert.ok(tsx.includes(shape), `ChatComponent.tsx still contains ${shape}`);
    }
    for (const shape of ['<table className={cx("pl-table", className)}', '<caption className="pl-table__caption">',
      '<span className="pl-table__source">', "{sourceLabel} {source}", 'sourceLabel = "Source:"']) {
      assert.ok(dataTsx.includes(shape), `@protolabsai/ui data.tsx still contains ${shape}`);
    }

    writeFileSync(join(dir, "index.html"), page(fixtures));
    results = await runChrome(chrome, dir);
  } catch (err) {
    if (!(err instanceof Unavailable)) throw err;
    if (IN_CI) assert.fail(`CI is set, so this browser proof may not skip: ${err.message}`);
    t.skip(`${err.message} — this test fails instead of skipping when CI is set`);
    return;
  }

  assert.equal(fixtures.list.kind, "table");
  assert.equal(fixtures.find.kind, "table");
  assert.equal(fixtures.info.kind, "keyvalue");
  assert.equal(fixtures.list.props.rows.length, 10, "hostile list keeps all 10 rows");
  assert.equal(fixtures.find.props.rows.length, 10, "hostile find keeps all 10 rows");

  for (const r of results) t.diagnostic(`${r.name}: card ${r.clientW}px, scroll ${r.scrollW}px, min-content table ${r.minTableW ?? "-"}px ${JSON.stringify(r.minCols || [])}, columns ${JSON.stringify(r.colWidths || [])}`);
  const byName = Object.fromEntries(results.map((r) => [r.name, r]));
  for (const name of ["list", "find", "info"]) {
    const r = byName[name];
    const where = `${name} card`;
    assert.equal(r.overflowX, "auto", `${where}: real chat-component.css loaded`);
    assert.ok(r.cardLeft >= r.phoneLeft + GUTTER - 0.5 && r.cardRight <= r.phoneRight - GUTTER + 0.5,
      `${where} stays inside the ${PHONE}px phone: [${r.cardLeft}, ${r.cardRight}]`);
    assert.ok(r.cardRight - r.cardLeft <= PHONE, `${where} is at most ${PHONE}px wide`);
    assert.ok(r.scrollW <= r.clientW, `${where}: .chat-comp scrollWidth ${r.scrollW} <= clientWidth ${r.clientW}`);
    assert.deepEqual(r.bad, [], `${where}: every cell lies inside the .chat-comp content box`);
    assert.ok(r.cells > 0, `${where}: measured cells`);
  }
  const control = byName.control;
  assert.ok(control.scrollW > control.clientW || control.bad.length > 0,
    `control: an unshaped wide row is detected as overflowing (${control.scrollW} vs ${control.clientW})`);
  for (const name of ["list", "find"]) {
    const r = byName[name];
    assert.ok(r.kit, `${name}: real @protolabsai/ui-css .pl-table rules applied (mono uppercase th, padding)`);
    assert.ok(r.tableRight <= r.box.right + 0.5, `${name}: table ends inside the card (${r.tableRight} > ${r.box.right})`);
    assert.equal(r.cells, 3 + 10 * 3 + 2, `${name}: 3 headers + 10×3 cells + title + source measured`);
    // CPU and Memory text is fully visible in every row.
    for (const cols of r.lastCols) {
      for (const c of cols) {
        assert.ok(c.text.length > 0 && c.left >= r.box.left - 0.5 && c.right <= r.box.right + 0.5,
          `${name}: "${c.text}" fully visible ([${c.left}, ${c.right}] within [${r.box.left}, ${r.box.right}])`);
      }
    }
  }
});
