// Execute the exported page's own inline program, including its App.mount body.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

async function review(checkout) {
  assert.ok(checkout, 'usage: node tools/review_long_context_page.cjs <checkout>');
  const file = path.join(path.resolve(checkout), 'static/long-context.html');
  const html = fs.readFileSync(file, 'utf8');
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)]
    .filter(match => !/\bsrc\s*=/i.test(match[1])).map(match => match[2]);
  assert.ok(scripts.length, 'no inline page program found');
  const nodes = new Map(), documentListeners = new Map(), calls = [], errors = [];
  let mounted = 0, taskSetup = 0;
  const node = selector => {
    if (!nodes.has(selector)) nodes.set(selector, {
      innerHTML: '', textContent: '', hidden: true, listeners: new Map(),
      addEventListener(type, handler) { this.listeners.set(type, handler); },
    });
    return nodes.get(selector);
  };
  const row = {run_id: 7, strategy: 'model_summary', status: 'finished', completed_turns: 1,
    turns: 1, scored_steps: 0, retry_count: 0, model_label: 'synthetic', strategy_version: '1', seed: 17,
    metrics: [{chapter: 1, history_mode: 'fixed_history', memory_kind: 'model_summary',
      memory_input_tokens: 10, memory_output_tokens: 5, evidence_count: 1, memory_elapsed_ms: 1}]};
  const ctx = {
    $: node,
    header: value => assert.equal(value, '/long-context'),
    sessionReady: Promise.resolve(), toast: message => errors.push(message),
    document: {addEventListener: (type, handler) => documentListeners.set(type, handler)},
    api: async (url, options) => {
      calls.push({url, options});
      if (url === '/api/admin/long-context/reviews') return {reviews: []};
      if (url === '/api/admin/long-context/dashboard') return {strategies: [], runs: []};
      if (url === '/api/admin/long-context/runs/7/dashboard') return {strategies: [], runs: [row]};
      if (url === '/api/admin/long-context/runs/7/steps/0/memory')
        return {available: true, records: [{subject: 'synthetic', fact: 'fixture fact', quote: '<quoted evidence>', start: 0, end: 17}]};
      throw new Error(`unexpected request: ${url}`);
    },
  };
  const sandbox = {
    App: {mount: callback => { mounted++; callback(ctx); }},
    LongTasks: {setup: received => { assert.equal(received, ctx); taskSetup++; }},
  };
  scripts.forEach((code, index) => vm.runInNewContext(code, sandbox, {filename: `${file}:inline-${index}`, timeout: 1000}));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(mounted, 1);
  assert.equal(taskSetup, 1);
  assert.deepEqual(calls.map(call => call.url), ['/api/admin/long-context/reviews', '/api/admin/long-context/dashboard']);
  assert.equal(errors.length, 0);
  assert.ok(node('#refresh').listeners.has('click'));
  assert.ok(node('#createComparison').listeners.has('submit'));
  assert.ok(documentListeners.has('submit'));
  await documentListeners.get('click')({target: {
    closest: selector => selector === '[data-run]' ? {dataset: {run: '7'}} : null,
  }});
  assert.equal(node('#detail').hidden, false);
  assert.match(node('#scoreRows').innerHTML, /data-memory-run="7"/);
  await node('#scoreRows').listeners.get('click')({target: {
    closest: selector => selector === '[data-memory-run]' ? {dataset: {memoryRun: '7', memoryTurn: '0'}} : null,
  }});
  assert.match(node('#memoryEvidence').innerHTML, /&lt;quoted evidence&gt;/);
  assert.doesNotMatch(node('#memoryEvidence').innerHTML, /<quoted evidence>/);
  assert.deepEqual(errors, []);
  console.log('PASS: inline App.mount, initial loading, run detail, memory request and escaped evidence');
}

review(process.argv[2]).catch(error => { console.error(error); process.exitCode = 1; });
