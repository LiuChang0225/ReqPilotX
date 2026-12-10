/** Actual Client sources in a synthetic React host; no Pair server or model. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { resolve } from 'node:path';
import { randomUUID } from 'node:crypto';
import vm from 'node:vm';
import { JSDOM } from 'jsdom';
import { rolldown } from 'rolldown';

async function fixture({ saved = true, readTask, startTask, built = process.env.PAIR_RECOVERY_BUILT === '1' } = {}) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://127.0.0.1:3080/' });
  const prior = new Map(['window', 'document', 'IS_REACT_ACT_ENVIRONMENT'].map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  Object.defineProperty(globalThis, 'window', { configurable: true, value: dom.window });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: dom.window.document });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const hostRequire = createRequire((process.env.PAIR_REACT_ROOT || fileURLToPath(new URL('./react-host', import.meta.url))) + '/package.json');
  const React = hostRequire('react'), { createRoot } = hostRequire('react-dom/client'), { Simulate } = hostRequire('react-dom/test-utils');
  const applicationId = 'reqpilotx-pair:' + randomUUID(), commandId = randomUUID(), hash = 'a'.repeat(64);
  const intent = { commandId, projectId: 'p', documentId: 'd', sourceSha256: hash, goal: 'Organize this source.', requireMapConfirmation: false };
  const receipt = { schema: 'reqpilot-pair-launch/v1', applicationId, commandId, projectId: 'p', documentId: 'd', sourceSha256: hash,
    status: 'ACCEPTED', sessionId: 'original-session', workspaceId: 'original-workspace', workRef: 'plugin-' + 'b'.repeat(32),
    controlCapabilities: { cancel: true, continue: true, reconnect: false },
    execution: { runId: 'original-turn', status: 'SUCCEEDED', connected: true, activity: 'TURN_ENDED', step: 1, toolCalls: 1, retries: 0, toolFailures: 0 } };
  const config = { schema: 'reqpilot-application-host/v1', mode: 'managed', status: 'READY', applicationId, instanceId: 'one', serviceOrigin: 'http://127.0.0.1:5555',
    capabilities: Object.fromEntries(['projects.read', 'projects.create', 'documents.read', 'documents.import', 'results.read', 'results.feedback', 'results.confirm_map',
      'results.engineer_responses', 'results.save_version', 'agent.start', 'agent.resume', 'agent.cancel', 'agent.reconnect', 'events.agent'].map(key => [key, key !== 'events.agent'])) };
  dom.window.localStorage.setItem('reqpilotx:view:' + applicationId, JSON.stringify({ projectId: 'p', documentId: 'd' }));
  const intentKey = 'reqpilotx:intent:' + applicationId + ':p:d:' + hash;
  if (saved) dom.window.localStorage.setItem(intentKey, JSON.stringify(intent));
  const requests = [], opened = [], effects = [], timers = new Map();
  let timerId = 0, reads = 0, definitions, application, plugin;
  const json = (value, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } });
  async function fetcher(url, init = {}) {
    requests.push({ url, ...init });
    if (url === '/reqpilotx/config') return json(config);
    if (url.endsWith('/api/projects')) return json([{ id: 'p', name: 'Synthetic' }]);
    if (url.endsWith('/sor-documents')) return json([{ id: 'd', project_id: 'p', file_name: 'source.pdf', source_sha256: hash },
      { id: 'd2', project_id: 'p', file_name: 'second.pdf', source_sha256: 'c'.repeat(64) }]);
    if (url.endsWith('/sessions')) return json({ sessions: [] });
    if (url === '/reqpilotx/tasks/start') return startTask({ input: JSON.parse(init.body), receipt, json });
    if (url.startsWith('/reqpilotx/tasks/')) return readTask ? readTask({ reads: ++reads, receipt, json, signal: init.signal }) : json(receipt);
    throw Error('Unexpected task recovery request ' + url);
  }
  const sandbox = { window: dom.window, document: dom.window.document, localStorage: dom.window.localStorage,
    fetch: fetcher, Headers, FormData, URL, AbortController, crypto: { randomUUID }, console,
    setTimeout(fn, ms) { const id = ++timerId; timers.set(id, { fn, ms }); return id; }, clearTimeout(id) { timers.delete(id); },
    setInterval() { return ++timerId; }, clearInterval() {} };
  const context = vm.createContext(sandbox);
  async function sourceModule(name) {
    const build = await rolldown({ input: resolve(fileURLToPath(new URL('../../../packages/workbench-ui/src/shared/api/', import.meta.url)), name) });
    let output;
    try { ({ output } = await build.generate({ format: 'cjs' })); } finally { await build.close(); }
    const module = { exports: {} };
    vm.runInContext('(function(module,exports){' + output.find(item => item.type === 'chunk').code + '\n})', context)(module, module.exports);
    return module.exports;
  }
  if (built) {
    dom.window.__ModuleLoader__ = { load(entry) { plugin = entry.factory(hostRequire); } };
    vm.runInContext(readFileSync(new URL('../client/lib/client.js', import.meta.url), 'utf8'), context);
  } else {
    const projectApi = await sourceModule('projectDocuments.ts'), requestApi = await sourceModule('client.ts');
    sandbox.panelModule = { exports: { ...projectApi, requestWithTransport: requestApi.requestWithTransport,
      ReqPilotXReadonlyPanel: () => null, createReadonlyHttpClient: () => ({}), validWorkSelection: () => true } };
    sandbox.require = hostRequire; sandbox.module = { exports: {} }; sandbox.panelCss = '';
    Object.assign(sandbox, hostRequire(fileURLToPath(new URL('../host/src/application-discovery.cjs', import.meta.url))));
    vm.runInContext(readFileSync(new URL('../client/src/client.cjs', import.meta.url), 'utf8') + '\n'
      + readFileSync(new URL('../client/src/catalog.cjs', import.meta.url), 'utf8'), context);
    plugin = sandbox.module.exports;
  }
  plugin.apply({ effect(fn) { effects.push(fn()); }, locale: { register(_name, copy) { definitions = copy.en; return () => {}; } },
    layout: { beginNavigation() { return new AbortController().signal; }, selectPanel() {} }, sessions: { async open(value) { opened.push(value); } },
    slots: { inject(_name, fn) { effects.push(fn()); }, register(options, Component) { if (options.name === 'main') application = { options, Component }; return () => {}; } } });
  let root;
  const render = () => React.act(async () => { root = createRoot(dom.window.document.getElementById('root'));
    root.render(React.createElement(application.Component, { t: key => definitions[key], ...application.options.inject() })); });
  const button = text => [...dom.window.document.querySelectorAll('button')].find(item => item.textContent === text);
  await render();
  return { dom, requests, opened, intent, intentKey, receipt, config, button, React, Simulate,
    async tick(ms) { const timer = [...timers.entries()].find(([, value]) => value.ms === ms); assert.ok(timer, 'expected a scheduled ' + ms + 'ms retry');
      timers.delete(timer[0]); await React.act(async () => timer[1].fn()); },
    async reload() { await React.act(async () => root.unmount()); await render(); },
    async close() { await React.act(async () => root.unmount()); for (const effect of effects.reverse()) if (typeof effect === 'function') effect();
      timers.clear(); dom.window.close(); for (const [key, descriptor] of prior) if (descriptor) Object.defineProperty(globalThis, key, descriptor); else delete globalThis[key]; },
  };
}

for (const failure of ['network', '503']) test('restores the original task after reload and a temporary ' + failure + ' without a second start', async () => {
  let reachable = false;
  const app = await fixture({ readTask: ({ receipt, json }) => { if (reachable) return json(receipt);
    if (failure === 'network') throw Error('offline'); return json({ error: 'unavailable' }, 503); } });
  try {
    assert.equal(app.button('Open task conversation'), undefined);
    assert.match(app.dom.window.document.body.textContent, /restor|recover/i);
    assert.equal(app.dom.window.localStorage.getItem(app.intentKey), JSON.stringify(app.intent));
    reachable = true; await app.tick(3000);
    assert.ok(app.button('Open task conversation'), app.dom.window.document.body.textContent);
    assert.ok(app.button('Continue this task'));
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 0);
    assert.deepEqual(app.opened, []);
    await app.React.act(async () => app.button('Open task conversation').click());
    assert.deepEqual(app.opened, ['original-session']);
    app.config.serviceOrigin = 'http://127.0.0.1:6666';
    await app.reload();
    assert.ok(app.button('Open task conversation'));
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 0);
  } finally { await app.close(); }
});

test('a lost start acknowledgement is recovered by GET without resubmitting the task', async () => {
  const app = await fixture({ saved: false, startTask: ({ input, receipt }) => { receipt.commandId = input.commandId; throw Error('start reply lost'); } });
  try {
    const area = app.dom.window.document.querySelector('textarea');
    await app.React.act(async () => app.Simulate.change(area, { target: { value: 'Organize this source.' } }));
    await app.React.act(async () => app.Simulate.submit(area.closest('form')));
    assert.ok(app.button('Open task conversation'), app.dom.window.document.body.textContent);
    assert.doesNotMatch(app.dom.window.document.body.textContent, /start reply lost/);
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 1);
    assert.deepEqual(app.opened, []);
  } finally { await app.close(); }
});

for (const field of ['applicationId', 'commandId', 'projectId', 'documentId', 'sourceSha256', 'sessionId', 'workspaceId', 'workRef']) {
  test('rejects a recovered receipt with mismatched or missing ' + field, async () => {
    let valid = false;
    const app = await fixture({ readTask: ({ receipt, json }) => json(valid ? receipt : { ...receipt, [field]: field.endsWith('Id') || field === 'workRef' ? '' : 'wrong' }) });
    try {
      assert.equal(app.button('Open task conversation'), undefined, app.dom.window.document.body.textContent);
      valid = true; await app.tick(3000);
      assert.ok(app.button('Open task conversation'));
      assert.equal(app.requests.filter(item => item.method === 'POST').length, 0);
    } finally { await app.close(); }
  });
}

test('keeps an incomplete host receipt pending until the original task is accepted', async () => {
  const app = await fixture({ readTask: ({ reads, receipt, json }) => json(reads === 1 ? { ...receipt, status: 'PREPARED', sessionId: undefined } : receipt) });
  try {
    assert.equal(app.button('Open task conversation'), undefined);
    await app.tick(3000);
    assert.ok(app.button('Open task conversation'));
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 0);
  } finally { await app.close(); }
});

test('switching documents aborts recovery and ignores a late original task receipt', async () => {
  let finish, signal;
  const app = await fixture({ readTask: input => { signal = input.signal; return new Promise(done => { finish = () => done(input.json(input.receipt)); }); } });
  try {
    await app.React.act(async () => app.button('Back to documents').click());
    await app.React.act(async () => app.button('second.pdf').click());
    assert.equal(signal.aborted, true);
    await app.React.act(async () => finish());
    assert.equal(app.button('Open task conversation'), undefined);
    assert.match(app.dom.window.document.body.textContent, /second.pdf/);
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 0);
  } finally { await app.close(); }
});

test('editing a new goal preserves the draft and cancels the old pending recovery', async () => {
  let finish, signal;
  const app = await fixture({ readTask: input => { signal = input.signal; return new Promise(done => { finish = () => done(input.json(input.receipt)); }); } });
  try {
    const area = app.dom.window.document.querySelector('textarea');
    await app.React.act(async () => app.Simulate.change(area, { target: { value: 'A different task draft' } }));
    assert.equal(signal.aborted, true);
    await app.React.act(async () => finish());
    assert.equal(app.button('Open task conversation'), undefined);
    assert.equal(area.value, 'A different task draft');
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 0);
  } finally { await app.close(); }
});

test('an explicit retry preserves a legacy saved command with omitted optional confirmation', async () => {
  const app = await fixture({ readTask: ({ json }) => json({ error: 'not found' }, 404), startTask: ({ input, receipt, json }) => {
    assert.equal(input.commandId, receipt.commandId); return json(receipt);
  } });
  try {
    delete app.intent.requireMapConfirmation;
    app.dom.window.localStorage.setItem(app.intentKey, JSON.stringify(app.intent));
    await app.reload();
    await app.React.act(async () => app.Simulate.submit(app.dom.window.document.querySelector('textarea').closest('form')));
    assert.ok(app.button('Open task conversation'), app.dom.window.document.body.textContent);
    assert.equal(app.requests.filter(item => item.method === 'POST').length, 1);
  } finally { await app.close(); }
});
