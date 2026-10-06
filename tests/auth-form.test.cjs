const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

function form(verificationRequired = true, loginResult = {ok: true}, request, sharedFetch) {
  const html = readFileSync(join(__dirname, '../static/login.html'), 'utf8');
  const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements = new Map(), calls = [], reads = [], redirects = [];
  const $ = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      value: '', hidden: false, disabled: false, handlers: {},
      classList: {toggle() {}}, focus() {}, setAttribute() {},
      reportValidity() {return true;}, querySelectorAll() {return [];},
      addEventListener(event, fn) {this.handlers[event] = fn;},
    });
    return elements.get(selector);
  };
  const modes = ['login','register','verify'].map(mode => ({dataset:{mode},setAttribute(){}}));
  const context = vm.createContext({$, sessionState:{user:null,csrf:''}, document: {querySelector: $, querySelectorAll: selector => selector==='[data-mode]' ? modes : []},
    location: {search: '?next=/', replace(path) {redirects.push(path);}}, URLSearchParams,
    api: async (path, options) => {
      if (path === '/api/config') return {email_verification_required: verificationRequired};
      if (path === '/api/auth/me') {
        reads.push(options);
        return request ? request(path, options, context) : {user: null, csrf: ''};
      }
      calls.push({path, body: JSON.parse(JSON.stringify(options.body))});
      if (request) return request(path, options, context);
      if (path === '/api/auth/login') return loginResult;
      return {ok: true, verification_required: verificationRequired};
    },
  });
  if (sharedFetch) {
    // Exercise the real shared API wrapper and its bootstrap promise, including
    // JSON serialization, credentials and the conversion of HTTP errors.
    context.fetch = sharedFetch;
    context.window = {};
    const shared = readFileSync(join(__dirname, '../static/app.js'), 'utf8');
    vm.runInContext(shared.slice(0, shared.indexOf('function evaluationSearch(')), context);
  }
  context.App = {mount: controller => controller(context)};
  vm.runInContext(script, context);
  return {$, calls, reads, redirects, context, mode: value => modes.find(b=>b.dataset.mode===value).onclick(),
    submit: () => $('#authForm').handlers.submit({preventDefault() {}}),
    reset: action => action==='forgot' ? $('#sendReset').onclick() : $('#resetForm').onsubmit({preventDefault(){}})};
}

test('outage administrator login opens settings even when the requested page is the home page', async () => {
  const f = form(true, {maintenance: true, user: {role: 'admin'}});
  await f.submit();
  assert.deepEqual(f.redirects, ['/settings']);
});

test('full account sessions route readers and admins to usable pages during a Drive outage', async () => {
  for (const [role, destination] of [['reader', '/account'], ['admin', '/settings']]) {
    const f = form(false, {storage_ready: false, user: {role}});
    await f.submit();
    assert.deepEqual(f.redirects, [destination]);
  }
  const healthy = form(false, {storage_ready: true, user: {role: 'reader'}});
  await healthy.submit();
  assert.deepEqual(healthy.redirects, ['/']);
});

test('registration sends the password once; verification omits it even if autofilled', async () => {
  const f = form();
  f.mode('register');
  f.$('#username').value = 'reader';
  f.$('#email').value = 'reader@example.test';
  f.$('#password').value = 'test-registration-password';
  f.$('#code').value = 'stale-code';
  await f.submit();
  assert.deepEqual(f.calls[0], {path: '/api/auth/register', body: {
    username: 'reader', email: 'reader@example.test', password: 'test-registration-password'}});
  assert.equal(f.$('#password').value, '');
  f.$('#password').value = 'autofilled-password';
  f.$('#code').value = '123456';
  await f.submit();
  assert.deepEqual(f.calls[1], {path: '/api/auth/verify', body: {email: 'reader@example.test', code: '123456'}});
  assert.equal(f.$('#password').value, '');
});

test('requesting a reset code only sends email; resetting still sends the new password', async () => {
  const f = form();
  f.$('#resetEmail').value = 'reader@example.test';
  f.$('#resetPassword').value = 'test-new-password';
  f.$('#resetCode').value = '123456';
  await f.reset('forgot');
  assert.deepEqual(f.calls[0], {path: '/api/auth/forgot', body: {email: 'reader@example.test'}});
  await f.reset('reset');
  assert.deepEqual(f.calls[1], {path: '/api/auth/reset', body: {
    email: 'reader@example.test', code: '123456', password: 'test-new-password'}});
  assert.equal(f.$('#resetPassword').value, '');
});

test('login only sends username and password', async () => {
  const f = form();
  f.$('#username').value = 'reader';
  f.$('#password').value = 'test-password';
  f.$('#email').value = 'unused@example.test';
  f.$('#code').value = '123456';
  await f.submit();
  assert.deepEqual(f.calls[0], {path: '/api/auth/login', body: {username: 'reader', password: 'test-password'}});
});

test('registration with verification disabled still clears the password and returns to login', async () => {
  const f = form(false);
  f.mode('register');
  f.$('#username').value = 'reader';
  f.$('#email').value = 'reader@example.test';
  f.$('#password').value = 'test-password';
  await f.submit();
  assert.equal(f.calls[0].path, '/api/auth/register');
  assert.equal(f.$('#password').value, '');
  assert.equal(f.$('#submitBtn').textContent, '登录');
});

function responseError(status, message) {return Object.assign(new Error(message), {status});}

test('login refreshes CSRF after 5 seconds, 30 seconds and 5 minutes without reloading', async () => {
  for (const delay of [5000, 30000, 300000]) {
    let now = 0;
    const f = form(false, {}, async (path, opts) => {
      if (path === '/api/auth/me') {
        assert.equal(opts.cache, 'no-store');
        return {user: {role: 'reader'}, csrf: `session-at-${now}`};
      }
      assert.equal(opts.headers['X-CSRF-Token'], `session-at-${delay}`);
      return {user: {role: 'reader'}, csrf: 'new-session'};
    });
    f.context.sessionState = {user: null, csrf: 'stale-page-token'};
    now = delay; // Simulated page age; no real waiting or credentials.
    await f.submit();
    assert.equal(f.reads.length, 1);
    assert.equal(f.calls.length, 1);
    assert.deepEqual(f.redirects, ['/']);
  }
});

test('duplicate submits and mode clicks during login create only one request', async () => {
  let resolve, started;
  const entered = new Promise(r => {started = r;});
  const result = new Promise(r => {resolve = r;});
  const f = form(false, {}, async path => {
    if (path === '/api/auth/me') return {user: null, csrf: ''};
    started(); return result;
  });
  const first = f.submit();
  await entered;
  assert.equal(f.$('#submitBtn').disabled, true);
  f.mode('register');
  await f.submit();
  assert.equal(f.calls.length, 1);
  resolve({user: {role: 'reader'}});
  await first;
  assert.deepEqual(f.redirects, ['/']);
  assert.equal(f.$('#submitBtn').disabled, false);
});

test('another tab rotating cookies between refresh and login triggers one safe CSRF retry', async () => {
  let cookie = 'first-tab', attempts = 0;
  const f = form(false, {}, async (path, opts) => {
    if (path === '/api/auth/me') return {user: {role: 'reader'}, csrf: cookie};
    if (!attempts++) cookie = 'second-tab';
    if (opts.headers['X-CSRF-Token'] !== cookie)
      throw responseError(403, '页面已过期，请刷新后重试');
    return {user: {role: 'reader'}, csrf: 'logged-in'};
  });
  await f.submit();
  assert.equal(attempts, 2);
  assert.equal(f.reads.length, 2);
  assert.deepEqual(f.redirects, ['/']);
  assert.equal(f.$('#message').hidden, true);
});

test('repeated CSRF mismatch stops after one refresh retry', async () => {
  const f = form(false, {}, async path => {
    if (path === '/api/auth/me') return {user: null, csrf: 'racing'};
    throw responseError(403, '页面已过期，请刷新后重试');
  });
  await f.submit();
  assert.equal(f.calls.length, 2);
  assert.equal(f.reads.length, 2);
  assert.equal(f.redirects.length, 0);
  assert.equal(f.$('#submitBtn').disabled, false);
});

test('wrong password, origin failure, rate limits and ambiguous failures are never replayed', async () => {
  for (const [status, message] of [[401, '账号或密码不正确'], [403, '请求来源不正确'],
      [429, '请求太频繁'], [503, '云盘不可用'], [undefined, '网络连接中断']]) {
    let rejected = true;
    const f = form(false, {}, async path => {
      if (path === '/api/auth/me') return {user: null, csrf: ''};
      if (rejected) throw responseError(status, message);
      return {user: {role: 'reader'}};
    });
    f.$('#password').value = 'synthetic-password';
    await f.submit();
    assert.equal(f.calls.length, 1);
    assert.equal(f.$('#message').textContent, message);
    assert.equal(f.$('#password').value, 'synthetic-password');
    rejected = false;
    await f.submit(); // Explicit user retry is permitted.
    assert.equal(f.calls.length, 2);
    assert.equal(f.$('#password').value, '');
    assert.deepEqual(f.redirects, ['/']);
  }
});

test('identity store unavailable retains administrator recovery and first-install maintenance login', async () => {
  for (const recoveryWorks of [false, true]) {
    const f = form(false, {}, async path => {
      if (path === '/api/auth/me' || !recoveryWorks)
        throw responseError(503, '服务器账户库无法读取，请管理员恢复账户库');
      return {maintenance: true, user: {role: 'admin'}};
    });
    f.$('#maintenanceLink').hidden = true;
    await f.submit();
    assert.equal(f.calls.length, 1);
    if (recoveryWorks) assert.deepEqual(f.redirects, ['/settings']);
    else assert.equal(f.$('#maintenanceLink').hidden, false);
  }
});

test('real app API sends refreshed session CSRF with shared cookies and preserves safe retry limits', async () => {
  const response = (status, value) => ({ok: status === 200, status, json: async () => value});
  let cookie = 'initial-session', reads = 0, logins = 0;
  const f = form(false, {}, null, async (path, opts) => {
    assert.equal(opts.credentials, 'same-origin');
    if (path === '/api/config') return response(200, {email_verification_required: false});
    if (path === '/api/auth/me') {
      reads++;
      if (reads > 1) assert.equal(opts.cache, 'no-store');
      return response(200, {user: {role: 'reader'}, csrf: cookie});
    }
    assert.equal(path, '/api/auth/login');
    assert.deepEqual(JSON.parse(opts.body), {username: 'reader', password: 'synthetic-password'});
    if (!logins++) cookie = 'second-tab-session'; // Race after fresh GET.
    if (opts.headers['X-CSRF-Token'] !== cookie)
      return response(403, {error: '页面已过期，请刷新后重试'});
    return response(200, {user: {role: 'reader'}, csrf: 'final-session'});
  });
  f.$('#username').value = 'reader';
  f.$('#password').value = 'synthetic-password';
  await f.submit();
  assert.equal(reads, 3); // Bootstrap, submit refresh, one CSRF recovery.
  assert.equal(logins, 2);
  assert.deepEqual(f.redirects, ['/']);
});

test('real app bootstrap tolerates account-store 503 and leaves maintenance entry available', async () => {
  let posts = 0;
  const f = form(false, {}, null, async (path, opts) => {
    if (path === '/api/config') return {ok: true, status: 200, json: async () => ({storage_ready: false})};
    if (opts.method === 'POST') posts++;
    return {ok: false, status: 503, json: async () => ({error: '服务器账户库无法读取，请管理员恢复账户库'})};
  });
  f.$('#maintenanceLink').hidden = true;
  await f.submit();
  assert.equal(posts, 1);
  assert.equal(f.$('#maintenanceLink').hidden, false);
  assert.equal(f.redirects.length, 0);
});
