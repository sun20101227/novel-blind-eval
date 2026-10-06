const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

async function account(user, respond) {
  const elements = new Map(), calls = [], accepted = [];
  const $ = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      value: '', hidden: false, disabled: false, textContent: '',
      querySelector: name => $(selector + ' ' + name), querySelectorAll: () => [], reportValidity: () => true,
    });
    return elements.get(selector);
  };
  const state = {user, csrf: 'synthetic-csrf', storage_ready: false};
  const context = {$, sessionReady: Promise.resolve(state), sessionState: state, header() {}, toast() {},
    acceptSession: value => {accepted.push(value); context.sessionState = value;},
    api: async (url, options) => {
      if (url === '/api/config') return {storage_ready: false};
      if (url === '/api/admin/users') return {users: []};
      calls.push({url, body: JSON.parse(JSON.stringify(options.body))});
      return respond(options.body);
    },
  };
  context.App = {mount: fn => fn(context)};
  const html = fs.readFileSync(path.join(__dirname, '../static/account.html'), 'utf8');
  vm.runInNewContext(html.match(/<script>([\s\S]*?)<\/script>/)[1], context);
  await Promise.resolve();
  return {$, calls, accepted, submit: () => $('#usernameForm').onsubmit({preventDefault() {}, target: $('#usernameForm')})};
}

test('valid usernames are displayed unchanged, with no rename prompt', async () => {
  const f = await account({username: '已有名字', role: 'reader', needs_username: false});
  assert.equal(f.$('#usernameForm').hidden, true);
  assert.equal(f.$('#usernameValue').textContent, '已有名字');
  assert.equal(f.calls.length, 0);
});

test('missing legacy username is saved once and updates the session without changing CSRF', async () => {
  const user = {id: 7, username: '', role: 'reader', needs_username: true};
  let finish;
  const response = new Promise(resolve => {finish = resolve;});
  const f = await account(user, () => response);
  assert.equal(f.$('#usernameForm').hidden, false);
  f.$('#accountUsername').value = ' 新的名字 ';
  const first = f.submit();
  await f.submit();
  assert.equal(f.calls.length, 1);
  assert.deepEqual(f.calls[0], {url: '/api/auth/username', body: {username: '新的名字'}});
  finish({ok: true, user: {...user, username: '新的名字', needs_username: false}});
  await first;
  assert.equal(f.$('#usernameForm').hidden, true);
  assert.equal(f.$('#usernameValue').textContent, '新的名字');
  assert.equal(f.accepted[0].csrf, 'synthetic-csrf');
  assert.equal(f.accepted[0].storage_ready, false);
  assert.equal(f.accepted[0].user.id, 7);
  assert.equal(f.$('#usernameContinue').hidden, false);
});

test('duplicate name errors keep the input and permit explicit retry', async () => {
  const f = await account({username: '', role: 'reader', needs_username: true}, () => {throw new Error('这个用户名已被使用');});
  f.$('#accountUsername').value = '名字冲突';
  await f.submit();
  assert.equal(f.$('#accountUsername').value, '名字冲突');
  assert.equal(f.$('#usernameStatus').textContent, '这个用户名已被使用');
  assert.equal(f.$('#usernameForm button').disabled, false);
  assert.equal(f.accepted.length, 0);
});

test('initial password change remains required before completing a username', async () => {
  const f = await account({username: '', role: 'admin', needs_username: true, must_change_password: true});
  assert.equal(f.$('#accountUsername').disabled, true);
  assert.equal(f.$('#usernameForm button').disabled, true);
  await f.submit();
  assert.equal(f.calls.length, 0);
  assert.match(f.$('#usernameStatus').textContent, /先修改初始密码/);
});
