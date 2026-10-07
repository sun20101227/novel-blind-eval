const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function element(selector, elements) {
  if (!elements.has(selector)) {
    const value = {selector, value: '', hidden: false, disabled: false, textContent: '', innerHTML: '',
      onclick: null, onsubmit: null, dataset: {},
      querySelector(name) { return elements.get(`${selector} ${name}`) || element(`${selector} ${name}`, elements); },
      querySelectorAll() { return []; },
      reportValidity() { return true; },
      setAttribute() {}, close() { this.open = false; }, showModal() { this.open = true; }, focus() {},
    };
    elements.set(selector, value);
  }
  return elements.get(selector);
}

async function account({listing, user = {username: 'admin', role: 'admin'}, onApi} = {}) {
  const elements = new Map();
  const calls = [];
  const $ = selector => element(selector, elements);
  const state = {user, csrf: 'synthetic-csrf'};
  const context = {
    $, sessionReady: Promise.resolve(state), sessionState: state, accepted: [],
    header() {}, toast() {},
    acceptSession(value) { this.accepted.push(value); this.sessionState = value; },
    esc(value) { return String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); },
    api: async (url, options = {}) => {
      calls.push({url, method: options.method || 'GET', body: options.body});
      if (url === '/api/config') return {storage_ready: true};
      if (url === '/api/admin/users' && (!options.method || options.method === 'GET')) {
        if (onApi) return onApi(url, options, calls);
        return listing;
      }
      if (onApi) return onApi(url, options, calls);
      return {ok: true, sessions_revoked: 2};
    },
    App: {mount(fn) { fn(context); }},
  };
  const html = fs.readFileSync(path.join(__dirname, '../static/account.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>\s*<\/body>/)[1];
  vm.runInNewContext(script, context);
  await new Promise(resolve => setImmediate(resolve));
  return {elements, $, calls, context};
}

const baseListing = {
  can_manage_roles: true,
  is_primary_admin: true,
  users: [
    {id: 1, username: 'admin', email: 'admin@example.invalid', role: 'admin', is_primary_admin: true, verified: true, disabled: false},
    {id: 2, username: 'reader<&', email: 'reader@example.invalid', role: 'reader', is_primary_admin: false, verified: true, disabled: false},
    {id: 3, username: 'other-admin', email: 'other@example.invalid', role: 'admin', is_primary_admin: false, verified: true, disabled: false},
  ],
};

test('role controls use server capabilities, protect primary admin, and expose no secrets', async () => {
  const f = await account({listing: baseListing});
  const html = f.$('#users').innerHTML;
  assert.match(html, /授权为管理员/);
  assert.match(html, /撤销管理员/);
  assert.match(html, /reader&lt;&amp;/);
  assert.match(html, /主账号/);
  assert.doesNotMatch(html, /password|api.?key|secret|token/i);
  assert.equal((html.match(/data-user-action="role"/g) || []).length, 2);
  assert.doesNotMatch(html, /data-user-id="1"/);
  assert.match(html, /type="button"/);
});

test('role change sends only the role field and reports revoked sessions', async () => {
  const f = await account({listing: baseListing});
  const button = {disabled: false, dataset: {userId: '2', userAction: 'role'}};
  f.$('#users').onclick({target: {closest(selector) { return selector === 'button[data-user-action]' ? button : null; }}});
  assert.equal(f.$('#userActionDialog').open, true);
  f.$('#userActionConfirm').onclick();
  await new Promise(resolve => setImmediate(resolve));
  const write = f.calls.find(call => call.method === 'PUT');
  assert.equal(write.url, '/api/admin/users/2');
  assert.equal(write.method, 'PUT');
  assert.deepEqual(JSON.parse(JSON.stringify(write.body)), {role: 'admin'});
  assert.match(f.$('#adminUsersStatus').textContent, /会话/);
});

test('ordinary admins get a read-only list when server denies role management', async () => {
  const listing = {...baseListing, can_manage_roles: false, is_primary_admin: false};
  const f = await account({listing});
  const html = f.$('#users').innerHTML;
  assert.doesNotMatch(html, /data-user-action="role"/);
  assert.equal(f.$('#adminRoleHint').hidden, false);
  assert.match(f.$('#adminRoleHint').textContent, /主 admin/);
});

test('failed account loading exposes a keyboard reachable retry', async () => {
  let attempts = 0;
  const f = await account({listing: baseListing, onApi: async (url, options) => {
    if (url === '/api/admin/users' && (!options.method || options.method === 'GET')) {
      attempts += 1;
      if (attempts === 1) throw new Error('账户库暂时不可用');
      return baseListing;
    }
    return {ok: true};
  }});
  assert.equal(f.$('#adminUsersRetry').hidden, false);
  assert.match(f.$('#adminUsersStatus').textContent, /账户库暂时不可用/);
  f.$('#adminUsersRetry').onclick();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(attempts, 2);
  assert.equal(f.$('#adminUsersRetry').disabled, false);
  assert.equal(f.$('#adminUsersRetry').textContent, '刷新账户');
  assert.match(f.$('#adminUsersStatus').textContent, /已加载/);
});
