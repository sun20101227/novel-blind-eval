const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

const docs = readFileSync(join(__dirname, '../docs/SELF_EVOLUTION_OPERATIONS.md'), 'utf8');
const ui = readFileSync(join(__dirname, '../static/model-evolution.html'), 'utf8');

test('operations documentation covers lifecycle, outage rescue and disabled publishing', () => {
  for (const phrase of ['pending', 'approved', 'superseded', 'rolled_back', '故障救援', '成本上限', '仍未发布']) {
    assert.match(docs, new RegExp(phrase));
  }
  assert.match(docs, /不.*改写生产提示词/);
});

test('admin UI exposes approval and rollback without a publish action', () => {
  assert.match(ui, /data-action="approve"/);
  assert.match(ui, /data-action="rollback"/);
  assert.match(ui, /仍未发布/);
  assert.doesNotMatch(ui, /data-action=["']publish["']/);
});
