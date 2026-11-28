// Runs the REAL views/index.html module script against a tiny stub DOM and a stubbed
// plugin kit, then asserts what each row renders. apiFetch is a stub: no process is
// ever signalled from here.
import assert from "node:assert/strict";
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const HTML = readFileSync(fileURLToPath(new URL("../../views/index.html", import.meta.url)), "utf8");
const SCRIPT = HTML.match(/<script type="module">([\s\S]*?)<\/script>/)[1];

class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.className = "";
    this.style = {};
    this.dataset = {};
    this.classList = { toggle() {} };
    this._text = "";
    this.opened = false;
  }
  get textContent() {
    return this.children.length ? this.children.map((c) => c.textContent).join("") : this._text;
  }
  set textContent(v) {
    this.children = [];
    this._text = String(v);
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n.isFragment) this.children.push(...n.children);
      else this.children.push(typeof n === "string" ? { textContent: n } : n);
    }
  }
  replaceChildren(...nodes) {
    this.children = [];
    this.append(...nodes);
  }
  showModal() {
    this.opened = true;
  }
  close() {
    this.opened = false;
  }
  findAll(pred, out = []) {
    for (const c of this.children) {
      if (c instanceof El) {
        if (pred(c)) out.push(c);
        c.findAll(pred, out);
      }
    }
    return out;
  }
}

async function runView(fixture) {
  const ids = new Map();
  const byId = (id) => {
    if (!ids.has(id)) ids.set(id, Object.assign(new El("div"), { value: "", checked: id === "auto" }));
    return ids.get(id);
  };
  const calls = [];
  const dir = mkdtempSync(join(tmpdir(), "pm-view-"));
  mkdirSync(join(dir, "_ds"));
  writeFileSync(
    join(dir, "_ds", "plugin-kit.js"),
    "export function initPluginView() {}\n" +
      "export async function apiFetch(url, opts) { return globalThis.__apiFetch(url, opts); }\n",
  );
  const page = join(dir, "page.mjs");
  writeFileSync(page, SCRIPT);
  globalThis.window = { __base: pathToFileURL(dir).href };
  globalThis.document = {
    getElementById: byId,
    createElement: (t) => new El(t),
    createTextNode: (t) => ({ textContent: String(t) }),
    createDocumentFragment: () => Object.assign(new El("#fragment"), { isFragment: true }),
    querySelectorAll: () => [],
  };
  globalThis.setInterval = () => 0;
  globalThis.clearInterval = () => {};
  globalThis.__apiFetch = async (url, opts) => {
    calls.push({ url, opts });
    const body = url.includes("/stop") ? { ok: true, message: "stopped (stub)" } : fixture;
    return { ok: true, status: 200, json: async () => body };
  };
  await import(pathToFileURL(page).href);
  await new Promise((r) => setTimeout(r, 0));
  const rows = byId("rows").children.map((tr) => {
    const actions = tr.children.at(-1);
    return {
      name: tr.children[0].children[0].textContent,
      buttons: actions.findAll((n) => n.tagName === "BUTTON"),
      note: actions.findAll((n) => n.tagName === "SPAN").map((s) => ({ cls: s.className, text: s.textContent })),
    };
  });
  return { byId, rows, calls };
}

const proc = (over) => ({
  pid: 100, ppid: 1, name: "x", user: "alice", uid: 501, cpu: 1, mem_mb: 10, elapsed: "1m",
  command: "x", protected: null, owned: true, owner_note: null, ...over,
});
const SUMMARY = {
  count: 4, cpu_total: 928, cpu_cores: 16, cpu_machine_pct: 58, mem_total_mb: 40,
  top_cpu: { name: "mine", pid: 102, cpu: 900 }, top_mem: { name: "mine", pid: 102, mem_mb: 10 },
};

test("rows: protected > other user's > own/unknown; CPU card shows the machine share", async () => {
  const { byId, rows, calls } = await runView({
    user: "alice", backend: "ps", summary: SUMMARY,
    processes: [
      proc({ pid: 1, name: "launchd", user: "root", uid: 0, protected: "core OS process", owned: false, owner_note: "owned by root" }),
      proc({ pid: 101, name: "rootd", user: "root", uid: 0, owned: false, owner_note: "owned by root" }),
      proc({ pid: 102, name: "mine" }),
      proc({ pid: 103, name: "unknown-owner", user: "", uid: null, owned: null }),
    ],
  });
  assert.match(byId("stats").textContent, /58% of 16 cores/);
  const [prot, other, mine, unknown] = rows;
  assert.deepEqual(prot.buttons, []);
  assert.equal(prot.note[0].cls, "lock"); // protected wins over "owned by root"
  assert.match(prot.note[0].text, /core OS process/);
  assert.deepEqual(other.buttons, []);
  assert.deepEqual(other.note, [{ cls: "owner", text: "owned by root" }]);
  for (const r of [mine, unknown]) {
    assert.deepEqual(r.buttons.map((b) => [b.textContent, b.className]), [
      ["Stop", "pl-btn pl-btn--sm"],
      ["Force quit", "pl-btn pl-btn--sm"],
    ]);
  }

  // Confirm dialog: Force quit is danger, Stop is primary; confirming POSTs to the (stubbed) API.
  const ok = byId("cOk");
  mine.buttons[1].onclick();
  assert.equal(ok.className, "pl-btn pl-btn--danger");
  assert.equal(ok.textContent, "Force quit");
  assert.ok(byId("confirm").opened);
  mine.buttons[0].onclick();
  assert.equal(ok.className, "pl-btn pl-btn--primary");
  assert.equal(ok.textContent, "Stop");
  await ok.onclick();
  const stop = calls.find((c) => c.url.endsWith("/processes/102/stop"));
  assert.equal(stop.opts.method, "POST");
  assert.deepEqual(JSON.parse(stop.opts.body), { force: false });
});

test("an agent running as root keeps actions on root's own rows", async () => {
  const { rows } = await runView({
    user: "root", backend: "ps", summary: { ...SUMMARY, count: 2 },
    processes: [
      proc({ pid: 201, name: "rootjob", user: "root", uid: 0, owned: true }),
      proc({ pid: 202, name: "aliceapp", user: "alice", uid: 501, owned: false, owner_note: "owned by alice" }),
    ],
  });
  assert.deepEqual(rows[0].buttons.map((b) => b.textContent), ["Stop", "Force quit"]);
  assert.deepEqual(rows[1].buttons, []);
  assert.deepEqual(rows[1].note, [{ cls: "owner", text: "owned by alice" }]);
});

test("narrow-width (<=640px) rules exist and base rules hide the mobile-only bits", () => {
  const css = HTML.match(/<style>([\s\S]*?)<\/style>/)[1];
  const at = css.indexOf("@media (max-width: 640px)");
  assert.ok(at >= 0, "missing @media (max-width: 640px) block");
  const base = css.slice(0, at);
  const mobile = css.slice(at);
  for (const rule of ["thead { display: none", "grid-template-columns: repeat(2", ".bar .sortby { display: flex"]) {
    assert.ok(mobile.includes(rule), `mobile block lacks ${rule}`);
  }
  assert.match(mobile, /td\.actions \.pl-btn \{[^}]*min-height: calc\(var\(--pl-space-8\) \+ var\(--pl-space-2\)\)/);
  assert.ok(base.includes(".bar .sortby { display: none"), "base must hide .sortby");
  assert.ok(base.includes(".pct { display: none"), "base must hide .pct");
  assert.doesNotMatch(HTML, /var\(--pl-[\w-]+\s*,/, "no var(--pl-*, fallback) may remain");
  // Desktop keeps the header row; the search box keeps its own rule (no .pl-input yet).
  assert.match(HTML, /<thead>/);
  const search = HTML.match(/<input type="search"[^>]*>/)[0];
  assert.doesNotMatch(search, /pl-input/);
  assert.match(search, /aria-label="Search processes"/);
  assert.match(HTML, /<select class="pl-input pl-select tap" id="sort">/);
});

test("Sort by select sorts server-side; CPU % sits in a .pct span", async () => {
  const { byId, calls } = await runView({
    user: "alice", backend: "ps", summary: SUMMARY, processes: [proc({ pid: 102, name: "mine", cpu: 12.5 })],
  });
  assert.equal(byId("sort").value, "cpu"); // render mirrors state.sort into the select
  const tr = byId("rows").children[0];
  assert.deepEqual(tr.children.map((td) => td.className), [
    "c-name", "num c-pid", "c-user", "num c-cpu", "num c-mem", "num c-age", "actions",
  ]);
  const cpu = tr.children[3].children[0];
  assert.equal(cpu.textContent, "12.5%");
  assert.equal(cpu.children[1].className, "pct");
  const before = calls.length;
  byId("sort").value = "name";
  byId("sort").onchange();
  await new Promise((r) => setTimeout(r, 0));
  assert.ok(calls.slice(before).some((c) => c.url.endsWith("/processes?sort=name")));
});
