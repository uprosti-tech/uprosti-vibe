'use strict';
// Offline DOM/HTTP contract tests: node --test test_jev_review_ui.js
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

function setup() {
  class Element {
    constructor() { this.textContent = ''; this.value = ''; this.hidden = false; this.children = []; this.listeners = {}; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    append(...children) { this.children.push(...children); }
    replaceChildren() { this.children = []; this.textContent = ''; }
    click() { return this.listeners.click(); }
  }
  const elements = {};
  const el = id => elements[id] ||= new Element();
  const events = {};
  const calls = [];
  let handler = () => { throw new Error('Unexpected mocked request'); };
  let consent = true;
  let confirmations = 0;
  const context = vm.createContext({
    AbortController,
    document: {getElementById: el, createElement: () => new Element()},
    window: {addEventListener: (name, fn) => { events[name] = fn; }},
    confirm: () => { confirmations++; return consent; },
    fetch: async (url, options) => {
      calls.push({url, options});
      const data = await handler(url, options);
      return {ok: true, json: async () => data};
    },
  });
  const html = readFileSync(join(__dirname, 'jev_review.html'), 'utf8');
  vm.runInContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  events.DOMContentLoaded();
  return {
    el, events, calls, context,
    route(fn) { handler = fn; },
    consent(value) { consent = value; },
    get confirmations() { return confirmations; },
    async unlock() {
      el('review-token').value = 'local-review-token';
      await el('unlock').click();
    },
  };
}

function itemsRoute(url) {
  if (url.endsWith('/state')) return {enabled: true, count: 1};
  if (url.endsWith('/items')) return {items: [{id: 'a', time: 'now', preview: '<img onerror=attack()>'}]};
  if (url.endsWith('/items/a')) return {
    id: 'a', messages: ['<script>untrusted</script>'],
    context: [{role: 'system', content: 'context <script>'},
      {role: 'user', content: '<script>untrusted</script>'}], context_truncated: true,
  };
  if (url.endsWith('/analyze/a')) return {model: 'mock', result: '<img onerror=attack()>'};
  throw new Error('Unexpected path: ' + url);
}

async function selectedUi() {
  const ui = setup();
  ui.route(itemsRoute);
  await ui.unlock();
  await ui.el('items').children[0].children[1].click();
  return ui;
}

test('selection uses textContent and does not immediately refresh away the detail', async () => {
  const ui = await selectedUi();
  const preview = JSON.parse(ui.el('selected-text').textContent);
  assert.deepEqual(preview.user_messages, ['<script>untrusted</script>']);
  assert.equal(preview.context[0].content, 'context <script>');
  assert.equal(preview.context[0].role, 'system');
  assert.equal(preview.context_truncated, true);
  assert.equal(ui.el('selected').hidden, false);
  assert.equal(ui.calls.length, 3);
  assert.equal(ui.calls[2].options.redirect, 'error');
  assert.equal(ui.calls[2].options.credentials, 'omit');
  assert.equal(ui.calls[2].options.mode, 'same-origin');
  assert.equal(ui.calls[2].options.referrerPolicy, 'same-origin');
});

test('mismatched detail ID fails closed with no paid request', async () => {
  const ui = setup();
  ui.route(url => url.endsWith('/items/a') ? {id: 'b', messages: ['wrong']} : itemsRoute(url));
  await ui.unlock();
  await ui.el('items').children[0].children[1].click();
  await ui.el('analyze').click();
  assert.equal(ui.el('selected').hidden, true);
  assert.equal(ui.calls.filter(call => call.options.method === 'POST').length, 0);
});

test('local actions preserve a verifiable Origin under WebKit', async () => {
  const ui = setup();
  ui.route(url => url.endsWith('/state') ? {enabled: false, count: 0} : {items: []});
  await ui.unlock();
  await ui.el('enable').click();
  const request = ui.calls.find(call => call.options.method === 'POST');
  assert.equal(request.url, '/jev-review/api/enable');
  assert.equal(request.options.mode, 'same-origin');
  assert.equal(request.options.referrerPolicy, 'same-origin');
  assert.equal(request.options.headers['X-Jev-Review-Confirm'], 'yes');
});

test('cancelled paid consent causes no POST', async () => {
  const ui = await selectedUi();
  ui.consent(false);
  await ui.el('analyze').click();
  assert.equal(ui.confirmations, 1);
  assert.equal(ui.calls.filter(call => call.options.method === 'POST').length, 0);
});

test('busy lock prevents a second paid request and result is plain text', async () => {
  const ui = await selectedUi();
  const pending = deferred();
  ui.route(() => pending.promise);
  const first = ui.el('analyze').click();
  await ui.el('analyze').click();
  assert.equal(ui.confirmations, 1);
  assert.equal(ui.calls.filter(call => call.options.method === 'POST').length, 1);
  assert.equal(ui.calls.at(-1).options.headers['X-Jev-Review-Confirm'], 'yes');
  pending.resolve({model: 'mock', result: '<img onerror=attack()>'});
  await first;
  assert.equal(ui.el('result').textContent, 'Гипотеза · mock\n\n<img onerror=attack()>');
});

test('pagehide aborts pending detail and old session cannot repopulate UI', async () => {
  const ui = setup();
  const pending = deferred();
  ui.route(url => url.endsWith('/items/a') ? pending.promise : itemsRoute(url));
  await ui.unlock();
  const old = ui.el('items').children[0].children[1].click();
  const oldSignal = ui.calls.at(-1).options.signal;
  ui.events.pagehide();
  assert.equal(oldSignal.aborted, true);
  ui.route(itemsRoute);
  await ui.unlock(); // Same token deliberately reused after BFCache return.
  pending.resolve({id: 'a', messages: ['stale sensitive text']});
  await old;
  assert.equal(ui.el('selected-text').textContent, '');
  assert.equal(ui.el('status').textContent, '');
  assert.equal(ui.el('controls').hidden, false);
});

test('stale unlock failure cannot erase a newer session token or busy lock', async () => {
  const ui = setup();
  const pending = deferred();
  ui.route(() => pending.promise);
  const old = ui.unlock();
  ui.events.pagehide();
  ui.route(itemsRoute);
  await ui.unlock();
  const newer = deferred();
  ui.route(() => newer.promise);
  const refreshing = ui.el('refresh').click();
  pending.resolve({enabled: true, count: 0});
  await old;
  assert.equal(ui.el('controls').disabled, true);
  assert.equal(vm.runInContext('token', ui.context), 'local-review-token');
  newer.resolve({enabled: true, count: 1, items: []});
  await refreshing;
  assert.equal(ui.el('controls').disabled, false);
});

test('failed repeat clears old result and warns that billing may have happened', async () => {
  const ui = await selectedUi();
  await ui.el('analyze').click();
  ui.route(() => { throw new Error('connection lost'); });
  await ui.el('analyze').click();
  assert.equal(ui.el('result').textContent, '');
  assert.match(ui.el('status').textContent, /мог быть принят Polza/);
});

test('pagehide during analysis never restores sensitive result', async () => {
  const ui = await selectedUi();
  const pending = deferred();
  ui.route(() => pending.promise);
  const analysis = ui.el('analyze').click();
  ui.events.pagehide();
  pending.resolve({model: 'mock', result: 'sensitive'});
  await analysis;
  assert.equal(ui.el('result').textContent, '');
  assert.equal(ui.el('selected').hidden, true);
  assert.equal(ui.el('status').textContent, '');
});
