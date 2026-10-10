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
      classList: {remove() {}}, scrollIntoView() {this.scrolled = true;},
      setAttribute() {}, close() { this.open = false; }, showModal() { this.open = true; }, focus() {},
    };
    elements.set(selector, value);
  }
  return elements.get(selector);
}

async function account({listing, user = {username: 'admin', role: 'admin'}, onApi, session, hash = ''} = {}) {
  const elements = new Map(), lifetime = new AbortController();
  const calls = [];
  const $ = selector => element(selector, elements);
  const state = {user, csrf: 'synthetic-csrf'};
  const context = {
    $, sessionReady: session || Promise.resolve(state), sessionState: state, accepted: [],
    signal: lifetime.signal, location: {hash},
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
  return {elements, $, calls, context, lifetime};
}

const baseListing = {
  can_manage_roles: true,
  is_primary_admin: true,
  users: [
    {id: 1, username: 'admin', email: 'admin@example.invalid', role: 'admin', is_primary_admin: true, verified: true, disabled: false},
    {id: 2, revision: 7, username: 'reader<&', email: 'reader@example.invalid', role: 'reader', is_primary_admin: false, verified: true, disabled: false},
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
  assert.deepEqual(JSON.parse(JSON.stringify(write.body)), {action: 'role', value: 'admin', revision: 7, confirm: true});
  assert.match(f.$('#adminUsersStatus').textContent, /会话/);
});

test('ordinary admins can manage reader status but cannot manage roles', async () => {
  const listing = {...baseListing, can_manage_roles: false, is_primary_admin: false};
  const f = await account({listing});
  const html = f.$('#users').innerHTML;
  assert.doesNotMatch(html, /data-user-action="role"/);
  assert.equal(f.$('#adminRoleHint').hidden, false);
  assert.match(f.$('#adminRoleHint').textContent, /只有唯一主管理员/);
  assert.match(html, /data-user-action="status"/);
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

test('account anchor opens management; filters search loaded identities and combine role and state', async () => {
  const f = await account({listing: {...baseListing, users: [...baseListing.users,
    {id: 4, username: 'disabled-reader', email: 'disabled@example.invalid', role: 'reader', disabled: true, verified: true, is_primary_admin: false}]}, hash: '#usersCard'});
  assert.equal(f.$('#accountManagementLink').hidden, false);
  assert.equal(f.$('#usersCard').scrolled, true);
  f.$('#adminUsersSearch').value = ' OTHER@EXAMPLE ';
  f.$('#adminUsersSearch').oninput();
  assert.match(f.$('#users').innerHTML, /other-admin/);
  assert.doesNotMatch(f.$('#users').innerHTML, /reader&lt;/);
  f.$('#adminUsersSearch').value = '';
  f.$('#adminUsersRole').value = 'reader';
  f.$('#adminUsersState').value = 'disabled';
  f.$('#adminUsersState').onchange();
  assert.match(f.$('#users').innerHTML, /disabled-reader/);
  assert.equal(f.$('#adminUsersCount').textContent, '显示 1 / 4 个已加载账户。');
  f.$('#adminUsersSearch').value = 'missing';f.$('#adminUsersSearch').oninput();
  assert.match(f.$('#users').innerHTML, /没有符合条件/);
  f.$('#adminUsersSearch').value = '1';f.$('#adminUsersRole').value = 'primary';f.$('#adminUsersState').value = '';f.$('#adminUsersRole').onchange();
  assert.match(f.$('#users').innerHTML, /主账号受保护/);
  assert.equal(f.calls.filter(c => c.url === '/api/admin/users').length, 1);
});

test('missing capabilities fail closed and synthetic role clicks never send writes', async () => {
  for (const flags of [{}, {can_manage_roles: true}, {is_primary_admin: true}, {can_manage_roles: true, is_primary_admin: false}]) {
    const f = await account({listing: {...flags, users: baseListing.users}});
    f.$('#users').onclick({target: {closest: () => ({dataset: {userId: '2', userAction: 'role'}})}});
    await f.$('#userActionConfirm').onclick();
    assert.doesNotMatch(f.$('#users').innerHTML, /data-user-action="role"/);
    assert.equal(f.calls.some(c => c.method === 'PUT'), false);
  }
  const reader = await account({user: {role: 'reader'}});
  assert.equal(reader.calls.some(c => c.url === '/api/admin/users'), false);
});

test('list refresh preserves filters; failed mutation and failed reread do not claim confirmed status', async () => {
  let lists = 0;
  const f = await account({onApi: async (url, opts) => {
    if(opts.method === 'PUT') throw new Error('连接中断');
    if(++lists > 1) throw new Error('账户读取失败');
    return baseListing;
  }});
  f.$('#adminUsersSearch').value = 'reader';f.$('#adminUsersSearch').oninput();
  f.$('#users').onclick({target: {closest: () => ({dataset: {userId: '2', userAction: 'status'}})}});
  await f.$('#userActionConfirm').onclick();
  assert.equal(f.$('#adminUsersSearch').value, 'reader');
  assert.equal(f.$('#users').innerHTML, '');
  assert.match(f.$('#adminUsersStatus').textContent, /变更未确认.*账户列表加载失败/);
  assert.doesNotMatch(f.$('#adminUsersStatus').textContent, /已重新读取|已停用/);
  assert.equal(f.$('#adminUsersRetry').disabled, false);
});

test('session failure leaves recovery actions; late session/list completion cannot change a departed page', async () => {
  const failed = await account({session: Promise.reject(new Error('Google unavailable'))});
  assert.equal(failed.$('#accountSessionNotice').hidden, false);
  assert.equal(failed.calls.some(c => c.url === '/api/admin/users'), false);
  let resolveSession;
  const f = await account({session: new Promise(r => resolveSession = r)});
  f.lifetime.abort();resolveSession({user: {role: 'admin'}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.calls.some(c => c.url === '/api/admin/users'), false);
  let resolveList;
  const g = await account({onApi: () => new Promise(r => resolveList = r)});
  const before = g.$('#adminUsersStatus').textContent;
  g.lifetime.abort();resolveList(baseListing);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(g.$('#users').innerHTML, '');
  assert.equal(g.$('#adminUsersStatus').textContent, before);
});
