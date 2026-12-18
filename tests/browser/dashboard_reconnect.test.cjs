/* Run with node --test. Verifies Dashboard auto-reconnect backoff, top-center
 * overlay preservation, visibility/online/bfcache recovery, and DashboardBoot reload.
 */
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const {test} = require("node:test");
const vm = require("node:vm");

const dashboardSource = readFileSync(path.join(__dirname, "../../src/joi_observer/web/static/dashboard.js"), "utf8");
const indexSource = readFileSync(path.join(__dirname, "../../src/joi_observer/web/static/index.html"), "utf8");
const bootScript = indexSource.match(/<script>([\s\S]*?)<\/script>/)[1];

function sampleFrame(sequence = 1, published = 100, instanceId = "inst-1") {
  return {
    protocol_version: 1,
    instance_id: instanceId,
    config_revision: "cfg-1",
    sequence,
    published_at: published,
    metadata: {
      hostname: "gpu-host",
      system: "Ubuntu 24.04",
      mount_points: ["/"],
      containers: [{id: "vllm-chat"}],
      models: [
        {id: "m0", type: "chat", name: "Chat", served_model_name: "qwen-chat", gpu_ids: ["0"], explicit_port: 8000, effective_port: 8000},
        {id: "m1", type: "embedding", name: "Embed", served_model_name: "qwen-embed", gpu_ids: ["1"], explicit_port: 8001, effective_port: 8001},
      ],
    },
    snapshot: {
      revision: sequence,
      objects: [
        {key: {collector: "host", object_id: "cpu"}, sampled_at: published, stale: false, history: [],
          metrics: [{name: "cpu_percent", unit: "%", applicable: true, value: 12.5}]},
        {key: {collector: "host", object_id: "ram"}, sampled_at: published, stale: false, history: [],
          metrics: [
            {name: "ram_percent", unit: "%", applicable: true, value: 25},
            {name: "ram_used_bytes", unit: "B", applicable: true, value: {integer: String(4 * 1024 ** 3)}},
            {name: "ram_total_bytes", unit: "B", applicable: true, value: {integer: String(16 * 1024 ** 3)}},
          ]},
        {key: {collector: "storage", object_id: "mount-0"}, sampled_at: published, stale: false, history: [],
          metrics: [
            {name: "used_bytes", unit: "B", applicable: true, value: {integer: String(25 * 1024 ** 3)}},
            {name: "total_bytes", unit: "B", applicable: true, value: {integer: String(100 * 1024 ** 3)}},
            {name: "used_percent", unit: "%", applicable: true, value: 25},
          ]},
        {key: {collector: "docker", object_id: "vllm-chat"}, sampled_at: published, stale: false, history: [],
          metrics: [{name: "state", unit: "", applicable: true, value: "Running"}]},
        {key: {collector: "gpu_inventory", object_id: "local"}, sampled_at: published, stale: false, history: [],
          metrics: [{name: "device_count", unit: "", applicable: true, value: {integer: "1"}}]},
        {key: {collector: "gpu", object_id: "GPU-0"}, sampled_at: published, stale: false, history: [],
          metrics: [
            {name: "index", unit: "", applicable: true, value: {integer: "0"}},
            {name: "name", unit: "", applicable: true, value: "RTX 5090"},
            {name: "utilization_percent", unit: "%", applicable: true, value: 50},
          ]},
        {key: {collector: "vllm", object_id: "m0"}, sampled_at: published, stale: false,
          history: [{sampled_at: published, metrics: [{name: "decode_rate", unit: "tok/s", applicable: true, value: 120.5}]}],
          metrics: [
            {name: "running", unit: "seq", applicable: true, value: {integer: "1"}},
            {name: "waiting", unit: "seq", applicable: true, value: {integer: "0"}},
            {name: "total", unit: "seq", applicable: true, value: {integer: "1"}},
            {name: "decode_rate", unit: "tok/s", applicable: true, value: 120.5},
          ]},
        {key: {collector: "vllm", object_id: "m1"}, sampled_at: published, stale: false, history: [],
          metrics: [
            {name: "running", unit: "seq", applicable: true, value: {integer: "0"}},
            {name: "waiting", unit: "seq", applicable: true, value: {integer: "0"}},
            {name: "total", unit: "seq", applicable: true, value: {integer: "0"}},
            {name: "rate", unit: "seq/s", applicable: true, value: 5.5},
          ]},
      ],
    },
  };
}

class FakeClassList {
  constructor() { this.set = new Set(); }
  add(...names) { names.forEach(n => this.set.add(n)); }
  remove(...names) { names.forEach(n => this.set.delete(n)); }
  toggle(name, force) {
    const next = force === undefined ? !this.set.has(name) : Boolean(force);
    if (next) this.set.add(name);
    else this.set.delete(name);
    return next;
  }
  contains(name) { return this.set.has(name); }
}

class FakeNode {
  constructor(tag, id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.hidden = false;
    this.disabled = false;
    this.dataset = {};
    this.classList = new FakeClassList();
    this.style = {};
    this.attributes = new Map();
    this.listeners = new Map();
    this.children = [];
    this._text = "";
    this.firstChild = {data: ""};
  }
  get textContent() { return this._text; }
  set textContent(v) { this._text = String(v); this.firstChild = {data: this._text}; }
  setAttribute(k, v) { this.attributes.set(k, String(v)); }
  getAttribute(k) { return this.attributes.get(k) ?? null; }
  addEventListener(type, fn, opts) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
    opts?.signal?.addEventListener("abort", () => this.listeners.get(type)?.delete(fn), {once: true});
  }
  dispatch(type, event = {}) {
    for (const fn of [...(this.listeners.get(type) ?? [])]) fn(event);
  }
  querySelector(selector) {
    if (selector === ".status-text") return this._statusText ?? null;
    if (selector === "#retry") return this._retry ?? null;
    return null;
  }
  querySelectorAll() { return []; }
  getBoundingClientRect() { return {width: 400, height: 300, top: 0, bottom: 300, left: 0, right: 400}; }
}

function makeDashboardHarness({random = () => 0.5} = {}) {
  let now = 1000;
  let nextTimerId = 1;
  const timeouts = new Map();
  const intervals = new Map();
  const storage = new Map();
  const winListeners = new Map();
  const docListeners = new Map();
  let wakeLockReleased = 0;

  function addListener(map, type, fn, opts) {
    if (!map.has(type)) map.set(type, new Set());
    map.get(type).add(fn);
    opts?.signal?.addEventListener("abort", () => map.get(type)?.delete(fn), {once: true});
  }
  function dispatch(map, type, event = {}) {
    for (const fn of [...(map.get(type) ?? [])]) fn(event);
  }

  const loading = new FakeNode("p", "loading");
  const error = new FakeNode("div", "error");
  error.hidden = true;
  error._statusText = new FakeNode("span");
  const retryBtn = new FakeNode("button", "retry");
  error._retry = retryBtn;
  const snapshotWait = new FakeNode("div", "snapshot-wait");
  snapshotWait.hidden = true;
  snapshotWait._statusText = new FakeNode("span");
  const dashboard = new FakeNode("main", "dashboard");
  dashboard.hidden = true;
  dashboard.dataset.theme = "twilight";
  const theme = new FakeNode("button", "theme");
  const detail = new FakeNode("section", "detail");
  const gpuTrack = new FakeNode("div"); gpuTrack.dataset.listBody = "gpu";
  const dockerTrack = new FakeNode("div"); dockerTrack.dataset.listBody = "docker";
  const modelTrack = new FakeNode("div"); modelTrack.dataset.listBody = "model";
  dashboard.querySelectorAll = selector => selector === "[data-list-body]" ? [gpuTrack, dockerTrack, modelTrack] : [];

  const nodes = {loading, error, retry: retryBtn, "snapshot-wait": snapshotWait, dashboard, theme, detail};

  const win = {
    performance: {now: () => now},
    setTimeout(cb, ms) { const id = nextTimerId++; timeouts.set(id, {at: now + ms, delay: ms, cb}); return id; },
    clearTimeout(id) { timeouts.delete(id); },
    setInterval(cb, ms) { const id = nextTimerId++; intervals.set(id, {ms, cb}); return id; },
    clearInterval(id) { intervals.delete(id); },
    addEventListener(type, fn, opts) { addListener(winListeners, type, fn, opts); },
    sessionStorage: {
      getItem: k => storage.has(k) ? storage.get(k) : null,
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: k => storage.delete(k),
    },
    navigator: {
      wakeLock: {
        request: async () => ({
          release: async () => { wakeLockReleased++; },
          addEventListener() {},
        }),
      },
    },
  };

  const doc = {
    defaultView: win,
    hidden: false,
    getElementById: id => nodes[id] ?? null,
    addEventListener(type, fn, opts) { addListener(docListeners, type, fn, opts); },
  };

  class FakeResizeObserver {
    observe() {}
    disconnect() {}
  }

  const {Dashboard} = vm.runInNewContext(dashboardSource + "\n({Dashboard})", {
    document: doc,
    performance: win.performance,
    setTimeout: win.setTimeout,
    clearTimeout: win.clearTimeout,
    ResizeObserver: FakeResizeObserver,
    AbortController,
    Intl,
    Math,
    console,
  });

  const feeds = [];
  const feedFactory = () => {
    const f = {
      started: false,
      closed: false,
      visible: true,
      returnOnVisible: false,
      start(accept, fail, waiting) {
        this.started = true;
        this.accept = accept;
        this.fail = fail;
        this.waiting = waiting;
      },
      setVisible(v) {
        this.visible = v;
        return v && this.returnOnVisible;
      },
      close() { this.closed = true; },
    };
    feeds.push(f);
    return f;
  };

  let renders = 0;
  let timeUpdates = 0;
  const view = new Dashboard(doc, feedFactory, {random});
  view.render = () => { renders++; };
  view.updateTime = () => { timeUpdates++; };
  view.start();

  function advance(ms) {
    const target = now + ms;
    while (true) {
      let earliestId = null, earliest = null;
      for (const [id, entry] of timeouts) {
        if (entry.at <= target && (earliest === null || entry.at < earliest.at)) {
          earliestId = id;
          earliest = entry;
        }
      }
      if (earliest === null) break;
      now = earliest.at;
      timeouts.delete(earliestId);
      earliest.cb();
    }
    now = target;
  }

  return {
    view, feeds, nodes, timeouts, intervals, storage,
    get now() { return now; },
    get renders() { return renders; },
    get timeUpdates() { return timeUpdates; },
    get wakeLockReleased() { return wakeLockReleased; },
    advance,
    dispatchWin: (type, event) => dispatch(winListeners, type, event),
    dispatchDoc: (type, event) => dispatch(docListeners, type, event),
    doc,
  };
}

test("initial failure retries with exponential backoff (2s, 4s, 8s, 16s, 30s, 30s) and resets after recovery", () => {
  const h = makeDashboardHarness({random: () => 0.5});
  assert.equal(h.feeds.length, 1);
  assert.equal(h.nodes.loading.hidden, false);

  const expectedDelays = [2000, 4000, 8000, 16000, 30000, 30000];
  for (const [index, expected] of expectedDelays.entries()) {
    const current = h.feeds.at(-1);
    current.fail();
    assert.equal(h.nodes.dashboard.hidden, true, "dashboard stays hidden before any frame");
    assert.equal(h.nodes.error.hidden, false, "error alert visible on failure");
    assert.equal(h.nodes.error.classList.contains("overlay"), false, "no overlay without a snapshot");
    assert.equal(h.nodes.retry.disabled, false);
    assert.match(h.nodes.error._statusText.textContent, new RegExp(`Reconnecting in ${expected / 1000}s`));

    // Verify countdown decrements 1s before retry fires.
    h.advance(expected - 1000);
    assert.equal(h.feeds.length, index + 1);
    assert.match(h.nodes.error._statusText.textContent, /Reconnecting in 1s/);

    h.advance(1000);
    assert.equal(h.feeds.length, index + 2);
    assert.equal(h.nodes.retry.disabled, true);
    assert.match(h.nodes.error._statusText.textContent, /Reconnecting…/);
  }

  // Recovery installs the snapshot, clears error, and resets backoff back to 2s.
  h.storage.set("joi-observer:boot-retry", "3");
  h.feeds.at(-1).accept(sampleFrame(1, 100), h.now, 1700000000000);
  assert.equal(h.nodes.dashboard.hidden, false);
  assert.equal(h.nodes.error.hidden, true);
  assert.equal(h.storage.has("joi-observer:boot-retry"), false);
  assert.equal(h.intervals.size, 1);

  h.feeds.at(-1).fail();
  assert.match(h.nodes.error._statusText.textContent, /Reconnecting in 2s/);
});

test("outage after live data keeps dashboard visible, overlays top-center banner, pauses clock, and resets clock/history on new instance", () => {
  const h = makeDashboardHarness({random: () => 0.5});
  h.feeds[0].accept(sampleFrame(1, 500, "inst-A"), h.now, 1700000000000);
  assert.equal(h.nodes.dashboard.hidden, false);
  assert.equal(h.intervals.size, 1);
  assert.equal(h.view.clock.publishedAt, 500);
  assert.equal(h.view.histories.get("m0").length, 1);
  h.view.selected = "m1";
  h.nodes.dashboard.dataset.theme = "hologram";

  // Disconnect: last snapshot remains visible with top-center overlay and paused clock timer.
  h.feeds[0].fail();
  assert.equal(h.nodes.dashboard.hidden, false, "last snapshot remains displayed");
  assert.equal(h.nodes.error.hidden, false);
  assert.equal(h.nodes.error.classList.contains("overlay"), true, "overlay mode enabled");
  assert.match(h.nodes.error._statusText.textContent, /^DISCONNECTED · Reconnecting in 2s…$/);
  assert.equal(h.intervals.size, 0, "1s clock/chart timer pauses during outage");

  // Backoff triggers reconnect; collector restarted with new instance_id and lower monotonic clock.
  h.advance(2000);
  assert.equal(h.feeds.length, 2);
  h.feeds[1].accept(sampleFrame(1, 12, "inst-B"), h.now, 1700000005000);
  assert.equal(h.nodes.error.hidden, true);
  assert.equal(h.nodes.error.classList.contains("overlay"), false);
  assert.equal(h.intervals.size, 1, "clock timer resumes on recovery");
  assert.equal(h.view.clock.publishedAt, 12, "clock re-anchors cleanly for new instance");
  assert.deepEqual(h.view.histories.get("m0").map(p => p.sampled_at), [12], "old instance history cleared");
  assert.equal(h.view.selected, "m1", "selected model preserved across reconnect");
  assert.equal(h.nodes.dashboard.dataset.theme, "hologram", "theme preserved across reconnect");
});

test("jitter stays within +/-20% and capped at 30s", () => {
  const low = makeDashboardHarness({random: () => 0});
  low.feeds[0].fail();
  assert.equal(low.view.retryAt - low.now, 1600);

  const high = makeDashboardHarness({random: () => 1});
  high.feeds[0].fail();
  assert.equal(high.view.retryAt - high.now, 2400);
});

test("Retry button, online event and visibility return reconnect promptly without storming", () => {
  const h = makeDashboardHarness({random: () => 0.5});
  h.feeds[0].accept(sampleFrame(1, 100), h.now, null);
  h.feeds[0].fail(); // retryAttempt -> 1, waiting 2s
  h.advance(2000);
  h.feeds[1].fail(); // retryAttempt -> 2, waiting 4s
  h.advance(4000);
  h.feeds[2].fail(); // retryAttempt -> 3, waiting 8s

  // Clicking Retry immediately starts a new feed and resets retryAttempt.
  h.nodes.retry.dispatch("click");
  assert.equal(h.feeds.length, 4);
  assert.equal(h.nodes.retry.disabled, true);
  h.feeds[3].fail(); // reset backoff -> 2s
  assert.equal(h.view.retryAt - h.now, 2000);

  // Firing online immediately after attempt respects 1s cooldown.
  h.advance(300);
  h.dispatchWin("online");
  assert.equal(h.feeds.length, 4, "cooldown guards immediate storm");
  h.advance(700);
  assert.equal(h.feeds.length, 5, "fires once cooldown expires");

  // Returning visible while waiting on backoff also triggers prompt reconnect.
  h.feeds[4].fail();
  h.advance(1000);
  h.doc.hidden = true;
  h.dispatchDoc("visibilitychange");
  h.doc.hidden = false;
  h.dispatchDoc("visibilitychange");
  assert.equal(h.feeds.length, 6);
});

test("pagehide suspends stream and timers cleanly; persisted pageshow resumes reconnection", () => {
  const h = makeDashboardHarness({random: () => 0.5});
  h.feeds[0].accept(sampleFrame(1, 100), h.now, null);
  h.dispatchWin("pagehide", {persisted: true});
  assert.equal(h.feeds[0].closed, true);
  assert.equal(h.intervals.size, 0);
  h.advance(60000);
  assert.equal(h.feeds.length, 1, "no reconnect while suspended");

  h.dispatchWin("pageshow", {persisted: true});
  assert.equal(h.feeds.length, 2, "persisted pageshow opens replacement stream");
  assert.equal(h.nodes.dashboard.hidden, false);
  assert.equal(h.nodes.error.hidden, false);
  assert.equal(h.nodes.error.classList.contains("overlay"), true);
  h.feeds[1].accept(sampleFrame(2, 165), h.now, null);
  assert.equal(h.nodes.error.hidden, true);
});

test("DashboardBoot schedules exponential-backoff reload on asset error and cancels on pagehide", async () => {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const storage = new Map();
  const winListeners = new Map();
  let reloads = 0;

  const loading = new FakeNode("p", "loading");
  const assetError = new FakeNode("p", "asset-error"); assetError.hidden = true;
  const error = new FakeNode("div", "error"); error.hidden = true;
  error._statusText = new FakeNode("span");
  const dashboard = new FakeNode("main", "dashboard"); dashboard.hidden = true;
  const nodes = {loading, "asset-error": assetError, error, dashboard};

  const win = {
    addEventListener(type, fn, opts) {
      if (!winListeners.has(type)) winListeners.set(type, new Set());
      winListeners.get(type).add(fn);
      opts?.signal?.addEventListener("abort", () => winListeners.get(type)?.delete(fn), {once: true});
    },
    sessionStorage: {
      getItem: k => storage.has(k) ? storage.get(k) : null,
      setItem: (k, v) => storage.set(k, String(v)),
      removeItem: k => storage.delete(k),
    },
  };
  const doc = {
    defaultView: win,
    getElementById: id => nodes[id] ?? null,
    addEventListener() {},
  };

  const {DashboardBoot} = vm.runInNewContext(bootScript + "\n({DashboardBoot})", {
    AbortController,
    Math,
    Promise,
  });

  const boot = new DashboardBoot(doc, {
    whenAssetsReady: () => Promise.reject(new Error("404")),
    now: () => now,
    reload: () => { reloads++; },
    schedule: (cb, ms) => { const id = nextId++; timers.set(id, {at: now + ms, delay: ms, cb}); return id; },
    cancel: id => timers.delete(id),
    random: () => 0.5,
  });
  boot.start();
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(assetError.hidden, false);
  assert.match(assetError.textContent, /Retrying in 2s.*Refresh/i);
  assert.equal(storage.get("joi-observer:boot-retry"), "1");
  assert.equal(timers.size, 1);
  const [timer] = [...timers.values()];
  assert.equal(timer.delay, 2000);

  // Trigger scheduled reload.
  timer.cb();
  assert.equal(reloads, 1);

  // Second boot attempt escalates backoff to 4s, and pagehide cancels it.
  timers.clear();
  const boot2 = new DashboardBoot(doc, {
    whenAssetsReady: () => Promise.reject(new Error("404")),
    now: () => now,
    reload: () => { reloads++; },
    schedule: (cb, ms) => { const id = nextId++; timers.set(id, {at: now + ms, delay: ms, cb}); return id; },
    cancel: id => timers.delete(id),
    random: () => 0.5,
  });
  boot2.start();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(assetError.textContent, /Retrying in 4s/i);
  assert.equal(timers.size, 1);
  for (const fn of [...(winListeners.get("pagehide") ?? [])]) fn({persisted: false});
  assert.equal(timers.size, 0, "pagehide cancels pending boot reload");
});
