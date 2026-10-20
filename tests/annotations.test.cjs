const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

function load() {
  const context = {window: {}};
  vm.runInNewContext(readFileSync(join(__dirname, '../static/annotations.js'), 'utf8'), context);
  return context.window.Annotations;
}

test('other readers\' annotations are escaped and merged by quote and kind', () => {
  const {othersHTML} = load();
  const html = othersHTML([
    {key: 'a', quote: '眼底<b>疲惫</b>', kind: 'ai', tags: ['套话多'], comment: '<img src=x onerror=alert(1)>'},
    {key: 'a', quote: '眼底<b>疲惫</b>', kind: 'ai', tags: [], comment: '太顺了'},
    {key: 'b', quote: '鸽子', kind: 'human', tags: [], comment: ''},
    {key: 'b', quote: '无效类型', kind: 'evil', tags: [], comment: ''},
  ], k => (k === 'a' ? '左篇' : '右篇'));
  assert.ok(!html.includes('<img'), 'comments must not inject markup');
  assert.ok(!html.includes('<b>'), 'quotes must not inject markup');
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'));
  assert.equal((html.match(/class="ann-card ann-card-other"/g) || []).length, 2, 'same quote and kind become one card; unknown kinds are dropped');
  assert.ok(html.includes('2 位读者'));
  assert.ok(html.indexOf('左篇') < html.indexOf('右篇'), 'the most-annotated passage comes first');
});

test('module is safe to evaluate again on page navigation', () => {
  const context = {window: {}};
  const code = readFileSync(join(__dirname, '../static/annotations.js'), 'utf8');
  vm.runInNewContext(code, context);
  const first = context.window.Annotations;
  vm.runInNewContext(code, context);
  assert.equal(context.window.Annotations, first);
});
