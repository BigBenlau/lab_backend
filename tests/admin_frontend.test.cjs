// Node 內建工具模擬 DOM/API，驗證登入與非同步邊界；不替代真實瀏覽器驗收。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'admin_frontend/admin/index.html'), 'utf8');
const script = fs.readFileSync(path.join(root, 'admin_frontend/admin/app.js'), 'utf8');

// 只模擬本頁所需 DOM 操作；真實頁面的 ID/表單名稱從 HTML 取得。
class Element {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.children = []; this.events = {}; this.hidden = false; this.value = ''; this._text = ''; }
  // 成员简介在文本节点和格式节点之间转换，模拟这两类节点即可检查 Markdown 的往返结果。
  get nodeType() { return this.tag==='#text'?3:1; }
  get tagName() { return this.tag.toUpperCase(); }
  get nodeValue() { return this._text; }
  get childNodes() { return this.children; }
  get ownerDocument() { return {createElement:tag=>new Element(tag),createTextNode:value=>{
    const node=new Element('#text');node.textContent=value;return node;
  }}; }
  contains(node) { return this===node||this.children.some(child=>child.contains(node)); }
  set textContent(text) { this._text = String(text); this.children = []; }
  get textContent() { return this._text + this.children.map((child) => child.textContent).join(''); }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return this.attrs[key]; }
  removeAttribute(key) { delete this.attrs[key]; }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this._text = ''; this.children = children; }
  addEventListener(type, fn) { (this.events[type] ||= []).push(fn); }
  async emit(type,props={}) {
    for (const fn of this.events[type] || []) await fn({ currentTarget: this, target:this, preventDefault() {}, ...props });
  }
  querySelectorAll(selector) {
    const attr = selector.match(/^\[([^=]+)=([^\]]+)\]$/);
    const match = (child) => attr ? child.attrs[attr[1]] === attr[2] : selector==="[name]" ? !!child.attrs.name : child.tag === selector;
    return this.children.flatMap((child) => [...(match(child) ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0]; }
  reset() { this.querySelectorAll('input').forEach((input) => { input.value = ''; }); }
  focus() {}
  dispatchEvent(event) { return this.emit(event.type); }
  requestSubmit() { return this.emit('submit'); }
  after() {}
  remove() {}
  close() {this.open=false;}
  showModal() {this.open=true;}
}

// 回應包裝與延後完成工具，用於重現網路回應順序顛倒。
const reply = (data, status = 200) => ({ ok: status < 400, status, headers: {get: name => name==='Content-Type'?'application/json':null}, json: async () => data });
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const settle = () => new Promise((resolve) => setImmediate(resolve));
const identity = {expiresIn:28800, user: { id: 'admin1', displayName: 'Test Admin', role: 'admin' }, csrf: 'test-csrf' };

// 載入真實 JS，API 以資料替身回應；不啟動 HTTP 服務或讀取正式資料庫。
function harness({ hash = '', session = false, override = () => undefined } = {}) {
  const nodes = {}, calls = [], events = {}, location = { hash, href:'https://admin.example.org:27182/',hostname:'admin.example.org' };
  for (const match of html.matchAll(/<([a-z]+)\b([^>]*\bid="([^"]+)"[^>]*)>/g)) {
    nodes[match[3]] = new Element(match[1]);
    nodes[match[3]].hidden = /\bhidden\b/.test(match[2]);
  }
  for (const match of html.matchAll(/<form\b[^>]*id="([^"]+)"[^>]*>([\s\S]*?)<\/form>/g)) {
    for (const control of match[2].matchAll(/<(input|button)\b([^>]*)>/g)) {
      const el = nodes[control[2].match(/\bid="([^"]+)"/)?.[1]] || new Element(control[1]);
      for (const attr of control[2].matchAll(/([\w-]+)="([^"]*)"/g)) el.setAttribute(attr[1], attr[2]);
      el.type=el.getAttribute('type');
      nodes[match[1]].append(el);
    }
  }
  const schemas = Object.fromEntries(['people', 'publications', 'assets']
    .map((key) => [key, { type: 'object', properties: {} }]));
  const fallback = (url) => {
    if (url.endsWith('/session')) return session ? reply(identity) : reply({ detail: '需要登录' }, 401);
    if (url.endsWith('/login')) return reply(identity);
    if (url.endsWith('/schema')) return reply(schemas);
    if (url.endsWith('/references')) return reply({ people: [], publications: [], assets: [] });
    if (url.endsWith('/users')) return reply({ items: [{ id: 'admin1', displayName: 'Test Admin', login: 'tester', active: true, version: 1 }, { id: 'second', login: 'second', displayName: 'Second Admin', active: false, version: 1 }] });
    if (url.includes('/trash')) return reply({items:[],total:0});
    if (url.includes('/audit')) return reply({ items: [], total: 0 });
    if (url.includes('/content/')) return reply({ items: [] });
    if (url.endsWith('/logout')) return reply({ ok: true });
    throw new Error(`Unexpected API: ${url}`);
  };
  const context = vm.createContext({
    crypto: require('node:crypto').webcrypto,
    document: { addEventListener:(name,fn)=>{events[name]=fn;},
      createElementNS: (_,tag)=>new Element(tag), querySelector: (selector) => nodes[selector.slice(1)], createElement: (tag) => new Element(tag), createDocumentFragment: () => new Element('fragment') },
    location, history: { pushState: (_, __, hash) => { location.hash = hash; }, replaceState: (_, __, hash) => { location.hash = hash; } },
    window: { addEventListener: (name, fn) => { events[name] = fn; } },
    fetch: async (url, options) => { calls.push({ url, options }); return await (override(url, options) ?? fallback(url)); },
    FormData: class extends Map { constructor(form) { super(form?.querySelectorAll('input').map((input) => [input.getAttribute('name'), input.value])); } },
    confirm: () => true, structuredClone, console, URLSearchParams, AbortController, Event,
    setTimeout:()=>1,clearTimeout:()=>{}, URL:class extends URL {
      static createObjectURL() {return 'blob:local';}
      static revokeObjectURL() {}
    },
  });
  vm.runInContext(script, context);
  return { context, nodes, calls, location, events, state: () => vm.runInContext('state', context) };
}

// 透過真實 submit 事件進入登入流程，確認表單欄位與 JSON 請求一致。
async function login(app) {
  for (const [key, value] of Object.entries({ login: 'tester', password: 'example-password' })) {
    app.nodes['login-form'].querySelector(`[name=${key}]`).value = value;
  }
  await app.nodes['login-form'].emit('submit');
}

test('匿名只能看到登录页，登录成功后可切换全部管理功能', async () => {
  const app = harness(); await settle();
  assert.equal(app.nodes['admin-shell'].hidden, true);
  assert.equal(app.nodes['login-page'].hidden, false);
  assert.equal(app.calls.some((call) => call.url.includes('/admin/')), false);
  assert.doesNotMatch(html, /UMPASS|name="code"|reauth-dialog/);
  assert.match(html, /id="login-form"[^>]*method="post"/); // 未載入 JS 時也不能把密碼放入 GET URL。
  await login(app);
  assert.equal(app.nodes['admin-shell'].hidden, false);
  assert.equal(app.nodes['login-page'].hidden, true);
  assert.match(app.nodes.workspace.textContent, /工作台/);
  assert.equal(app.nodes.navigation.querySelectorAll('a').length, 8);
  assert.doesNotMatch(app.nodes.navigation.textContent+app.nodes.workspace.textContent,/个人主页/);
  for (const page of ['people', 'publications', 'assets', 'users', 'audit', 'trash', 'account']) {
    await app.context.navigate(page);
    assert.equal(app.location.hash, `#/${page}`);
    if (page === 'users') assert.match(app.nodes.workspace.textContent, /Second Admin · second/);
    assert.ok(app.nodes.workspace.children.length);
  }
  const sent = app.calls.find((call) => call.url.endsWith('/login'));
  assert.deepEqual(JSON.parse(sent.options.body), { login: 'tester', password: 'example-password' });
  assert.equal(sent.options.credentials, 'same-origin');
  assert.equal(sent.options.cache, 'no-store');
});

test('登录后的工作台与操作记录都能显示空目标、成员、论文、资产和账号',async()=>{
  const refs={people:[{id:'m1',label:'Alex Test'}],publications:[{id:'p1',label:'A Paper'}],
    assets:[{id:'a1',label:'Team Photo'}]};
  const items=['','people/m1','publications/p1','assets/a1','second'].map((target,i)=>({
    at:'2026-01-01T00:00:00Z',actor:'admin1',action:i===0?'auth.login':i===4?'user.created':'content.updated',target,
  }));
  const app=harness({override:url=>{
    if(url.endsWith('/references')) return reply(refs);
    if(url.endsWith('/content/people')) return reply({items:[{data:{id:'m1',name:'Alex Test'}}]});
    if(url.endsWith('/content/publications')) return reply({items:[{data:{id:'p1',title:'A Paper'}}]});
    if(url.endsWith('/content/assets')) return reply({items:[{data:{id:'a1',url:'/assets/group.jpg',metadata:{alt:'Team Photo'}}}]});
    if(url.includes('/audit?')) return reply({items,total:items.length,warnings:['操作记录即将达到容量上限']});
  }});
  await settle();await login(app);
  for(const page of ['dashboard','audit']) {
    if(page==='audit') await app.context.navigate(page);
    assert.equal(app.calls.filter(c=>c.url.endsWith('/references')).length,page==='dashboard'?0:1);
    assert.match(app.nodes.workspace.textContent,/操作记录即将达到容量上限/);
    assert.ok(!app.nodes.message.open,app.nodes.message.textContent);
    const rows=app.nodes.workspace.querySelectorAll('tr').slice(1);
    assert.deepEqual(rows.map(row=>row.children.at(-1).textContent),['—','Alex Test','A Paper','Team Photo','Second Admin']);
    assert.match(rows[0].textContent,/登录后台/);
  }
});

test('密码眼睛仅按住可见，松手、取消、失焦、切换页面或提交时恢复遮挡',async()=>{
  const app=harness();await settle();
  const eye=app.nodes.reveal, password=app.nodes['login-password'];
  assert.ok(eye.querySelector('svg'));
  assert.equal(eye.textContent,'');
  assert.equal(eye.getAttribute('aria-label'),'按住显示密码');
  assert.equal(password.type,'password');
  await eye.emit('click');await eye.emit('pointerdown',{button:2});
  assert.equal(password.type,'password');
  let captured;
  eye.setPointerCapture=id=>captured=id;
  for (const end of ['pointerup','pointercancel','lostpointercapture','blur','visibilitychange','pagehide']) {
    await eye.emit('pointerdown',{button:0,pointerId:7});
    assert.equal(captured,7);
    assert.equal(password.type,'text');
    assert.equal(eye.getAttribute('aria-pressed'),'true');
    if (eye.events[end]) await eye.emit(end); else app.events[end]();
    assert.equal(password.type,'password');
    assert.equal(eye.getAttribute('aria-pressed'),'false');
  }
  for (const key of [' ','Enter']) {
    await eye.emit('keydown',{key});
    assert.equal(password.type,'text');
    await eye.emit('keyup',{key});
    assert.equal(password.type,'password');
  }
  await eye.emit('pointerdown',{button:0});await login(app);
  assert.equal(password.type,'password');
  await app.context.navigate('account');
  const form=app.nodes.workspace.querySelector('form');
  const eyes=form.querySelectorAll('button').filter(b=>b.getAttribute('aria-controls'));
  assert.equal(eyes.length,3);
  for (const control of eyes) {
    const field=form.querySelector('[id='+control.getAttribute('aria-controls')+']');
    assert.equal(field.getAttribute('type'),'password');
    await control.emit('pointerdown',{button:0});
    assert.equal(field.type,'text');
    app.events.blur();
    assert.equal(field.type,'password');
  }
});

test('账号或密码错误不显示管理页，也不载入管理资料', async () => {
  const app = harness({ override: (url) => url.endsWith('/login') ? reply({ detail: '账号或密码无效' }, 401) : undefined });
  await settle(); await login(app);
  assert.equal(app.nodes['admin-shell'].hidden, true);
  assert.match(app.nodes['login-error'].textContent, /无效/);
  assert.equal(app.state().user, null);
  assert.equal(app.calls.some((call) => call.url.includes('/admin/')), false);
  assert.equal(app.nodes['login-form'].querySelector('[name=password]').value, '');
});

test('既有 Session 重新整理后直接回到指定功能页', async () => {
  const app = harness({ hash: '#/publications', session: true }); await settle();
  assert.equal(app.location.hash, '#/publications');
  assert.equal(app.nodes['admin-shell'].hidden, false);
  assert.match(app.nodes.workspace.textContent, /论文/);
  assert.equal(app.calls.some((call) => call.url.endsWith('/login')), false);
});

test('慢速旧页面回应不能覆盖已切换的新页面', async () => {
  const pending = deferred();
  const app = harness({ session: true, override: (url) => url.endsWith('/content/people') ? pending.promise : undefined });
  await settle();
  const old = app.context.navigate('people');
  await app.context.navigate('publications');
  pending.resolve(reply({ items: [{ data: { id: 'p1', name: 'Old Member' }, version: 1 }] }));
  await old;
  assert.equal(app.location.hash, '#/publications');
  assert.match(app.nodes.workspace.textContent, /论文/);
  assert.doesNotMatch(app.nodes.workspace.textContent, /Old Member/);
});

test('Session 过期清空私人画面，登出后旧请求也不能重新填入', async () => {
  let expired = true;
  const pending = deferred();
  const app = harness({ session: true, override: (url) => url.endsWith('/content/people')
    ? expired ? reply({ detail: '登录已过期' }, 401) : pending.promise : undefined });
  await settle(); await app.context.navigate('people');
  assert.equal(app.nodes['admin-shell'].hidden, true);
  assert.equal(app.nodes.workspace.children.length, 0);
  assert.equal(app.state().csrf, '');
  expired = false; app.state().nextPage = 'users'; await login(app);
  const old = app.context.navigate('people');
  await app.nodes.logout.emit('click');
  pending.resolve(reply({ items: [{ data: { id: 'p1', name: 'Private Content' }, version: 1 }] }));
  await old;
  assert.equal(app.nodes['admin-shell'].hidden, true);
  assert.equal(app.nodes.workspace.children.length, 0);
  assert.equal(app.state().user, null);
  const logout = app.calls.find((call) => call.url.endsWith('/logout'));
  assert.equal(logout.options.headers['X-CSRF-Token'], 'test-csrf');
});

// 用 UI 事件送出帳戶資料；不直接呼叫 API helper，避免漏掉表單接線。
const findButton = (node, text) => node.querySelectorAll('button').find((el) => el.textContent === text);
function fill(form, values) {
  for (const [name, value] of Object.entries(values)) form.querySelector(`[name=${name}]`).value = value;
}
async function openNewUser(app) {
  await app.context.navigate('users');
  await findButton(app.nodes.workspace, '新增管理员').emit('click');
  const form = app.nodes.workspace.querySelector('form');
  assert.equal(form.getAttribute('method'), 'post');
  fill(form, { displayName: 'Third Admin', login: 'third', password: 'long-new-password3', confirmPassword: 'long-new-password3' });
  return form;
}

test('新增账户直接送出帐密，确认密码不一致不送出，重复账户错误保留输入', async () => {
  let duplicate = true;
  const app = harness({ session: true, override: (url, options) => {
    if (url.endsWith('/users') && options.method === 'POST') return duplicate
      ? reply({ detail: '登录名称已存在' }, 409) : reply({ id: 'third', version:1 }, 201);
  } });
  await settle(); const form = await openNewUser(app);
  fill(form, { confirmPassword: 'mismatch' }); await form.emit('submit');
  assert.match(form.textContent, /两次密码不一致/);
  assert.equal(app.calls.some((call) => call.options.method === 'POST'), false);
  fill(form, { confirmPassword: 'long-new-password3' }); await form.emit('submit');
  assert.match(form.textContent, /登录名称已存在/);
  assert.equal(form.querySelector('[name=login]').value, 'third');
  duplicate = false; await form.emit('submit');
  const sent = app.calls.find((call) => call.options.method === 'POST');
  assert.deepEqual(JSON.parse(sent.options.body), { displayName: 'Third Admin', login: 'third', password: 'long-new-password3' });
  assert.equal(sent.options.headers['X-CSRF-Token'], 'test-csrf');
  assert.equal(app.nodes.workspace.querySelector('[name=password]'), undefined);
  assert.match(app.nodes.notice.textContent, /管理员已创建/);
});

test('新增账户的慢速回应在登出后不能重新显示管理页', async () => {
  const pending = deferred();
  const app = harness({ session: true, override: (url, options) => url.endsWith('/users') && options.method === 'POST' ? pending.promise : undefined });
  await settle(); const form = await openNewUser(app);
  const submitted = form.emit('submit'); await settle();
  await app.nodes.logout.emit('click');
  pending.resolve(reply({ id: 'third', version:1 }, 201)); await submitted;
  assert.equal(app.nodes.workspace.children.length, 0);
  assert.equal(app.state().user, null);
});

test('内容页完成新增、带版本更新与删除，冲突保留输入', async () => {
  let row = null, conflict = true;
  const app = harness({ session: true, override: (url, options) => {

    if (url === '/api/v1/admin/content/people' && options.method === 'GET') return reply({ items: row ? [row] : [] });
    if (url === '/api/v1/admin/content/people' && options.method === 'POST') {
      row = { data: JSON.parse(options.body).data, version: 1 }; return reply(row, 201);
    }
    if (url === `/api/v1/admin/content/people/${row?.data.id}` && options.method === 'PUT') {
      if (conflict) return reply({ detail: '修改冲突' }, 409);
      row = { data: JSON.parse(options.body).data, version: 2 }; return reply(row);
    }
    if (url === `/api/v1/admin/content/people/${row?.data.id}?version=2` && options.method === 'DELETE') { row = null; return reply({ ok: true }); }
  } });
  await settle(); await app.context.navigate('people');
  await findButton(app.nodes.workspace, '新增成员').emit('click');
  let form = app.nodes.workspace.querySelector('form');
  fill(form,{familyName:'New Person',givenName:'Alex'});
  await form.emit('submit');
  await findButton(app.nodes.workspace,'编辑').emit('click');
  form = app.nodes.workspace.querySelector('form');
  form.querySelectorAll('input')[0].value = 'Changed';
  await form.emit('submit');
  assert.match(form.textContent, /修改冲突/);
  assert.equal(form.querySelectorAll('input')[0].value, 'Changed');
  conflict = false; await form.emit('submit');

  await findButton(app.nodes.workspace, '删除').emit('click');
  assert.equal(row, null);
  const writes = app.calls.filter((call) => ['POST', 'PUT', 'DELETE'].includes(call.options.method));
  assert.deepEqual(writes.map((call) => call.options.method), ['POST', 'PUT', 'PUT', 'DELETE']);
  assert.equal(JSON.parse(writes[0].options.body).version, null);
  assert.equal(JSON.parse(writes[1].options.body).version, 1);
  assert.ok(writes.every((call) => call.options.headers['X-CSRF-Token'] === 'test-csrf'));
});

test('账户状态、审计翻页及密码变更均由功能页呼叫 API', async () => {
  const app = harness({ session: true, override: (url, options) => {
    if (url === '/api/v1/admin/users/second' && options.method === 'PATCH') return reply({ id:'second',version:2 });
    if (url.includes('/trash')) return reply({items:[],total:0});
    if (url.includes('/audit')) return reply({ items: [], total: 101 });
    if (url.endsWith('/password')) return reply({ ok: true });
  } });
  await settle(); await app.context.navigate('users');
  await findButton(app.nodes.workspace,'启用').emit('click');
  const patch = app.calls.find((call) => call.options.method === 'PATCH');
  assert.deepEqual(JSON.parse(patch.options.body), { active: true, version: 1 });
  await app.context.navigate('audit'); await findButton(app.nodes.workspace, '下一页').emit('click');
  assert.ok(app.calls.some((call) => call.url === '/api/v1/admin/audit?offset=25&limit=25'));
  await app.context.navigate('account');
  const form = app.nodes.workspace.querySelector('form');
  fill(form, { currentPassword: 'current-password', newPassword: 'different-password6', confirmPassword: 'different-password6' });
  await form.emit('submit');
  const change = app.calls.find((call) => call.url.endsWith('/password'));
  assert.deepEqual(JSON.parse(change.options.body), { currentPassword: 'current-password', newPassword: 'different-password6' });
  assert.equal(app.state().user, null);
  assert.equal(app.nodes.workspace.children.length, 0);
});

test('成员表单展示反向论文，送出仅含可写字段，照片可设为 null', async () => {
  const components = JSON.parse(fs.readFileSync(path.join(root, 'docs/admin-openapi.json'), 'utf8')).components.schemas;
  const schema = { ...components.Person, $defs: components };
  const record = { data: { id: 'amy', familyName: 'Chen', givenName: 'Amy', englishName: null, alumniSince: '2026-06', memberships: [{role: 'masters_student', isCurrent: false}], name: 'Amy Chen', publicationIds: ['paper-1'], portrait: null }, version: 1, created: {at: '2026-11-06T00:00:00Z', by: 'admin1'}, updated: {at: '2026-11-06T00:00:00Z', by: 'admin1'} };
  const app = harness({ session: true, override: (url, options) => {
    if (url.endsWith('/schema')) return reply({people: schema, assets: components.Asset, publications: components.Publication});
    if (url.endsWith('/references')) return reply({people: [{id: 'amy', label: 'Amy Chen'}], publications: [{id: 'paper-1', label: 'Linked Paper'}], assets: []});
    if (url.endsWith('/content/people')) return reply({items: [record]});
    if (url.endsWith('/content/people/amy') && options.method === 'PUT') return reply(record);
  }});
  await settle(); await app.context.navigate('people');
  await app.nodes.workspace.querySelectorAll('button').find(b => b.textContent === '编辑').emit('click');
  assert.match(app.nodes.workspace.textContent, /Linked Paper/);
  assert.doesNotMatch(app.nodes.workspace.textContent, /paper-1/);
  assert.doesNotMatch(app.nodes.workspace.textContent, /familyName|publicationIds|版本|保持 null/);
  assert.match(app.nodes.workspace.textContent, /英文名/);
  assert.equal(app.nodes.workspace.querySelector('[name=englishName]').getAttribute('placeholder'),'可留空');
  for (const removed of ['slug', 'affiliation', 'sourceUrl']) assert.equal(Object.hasOwn(schema.properties, removed), false);
  assert.match(app.nodes.workspace.textContent, /创建于/);
  assert.match(app.nodes.workspace.textContent, /上次更新/);
  const form=app.nodes.workspace.querySelector('form');
  await form.emit('submit');
  const call = app.calls.find(c => c.url.endsWith('/people/amy') && c.options.method === 'PUT');
  const body = JSON.parse(call.options.body);
  assert.equal(body.data.familyName, 'Chen'); assert.equal(body.data.givenName, 'Amy');
  assert.equal(body.data.portrait, null);
  assert.equal(body.data.englishName, null);
  assert.equal(body.data.alumniSince, '2026-06');
  assert.equal(Object.hasOwn(body.data, 'preferredName'), false);
  assert.equal(Object.hasOwn(body.data, 'name'), false);
  assert.equal(Object.hasOwn(body.data, 'publicationIds'), false);
  assert.equal(Object.hasOwn(body.data, 'created'), false);
  assert.equal(Object.hasOwn(body, 'created'), false);
  assert.ok(form.querySelector('[name=file]'));
});

test('毕业日期使用月份控件，选填、月份范围、清空和原值都正确',async()=>{
  const record={data:{id:'old',givenName:'Amy',familyName:'Chen',memberships:[{role:'masters_student',isCurrent:false}],
      alumniSince:'2025-06'},version:1};
  const app=harness({session:true,override:url=>url.endsWith('/content/people')?reply({items:[record]}):undefined});
  await settle();await app.context.navigate('people');await findButton(app.nodes.workspace,'编辑').emit('click');
  const form=app.nodes.workspace.querySelector('form'),month=form.querySelector('[name=alumniSince]');
  assert.equal(month.attrs.type,'month');assert.equal(month.disabled,false);
  assert.equal(month.attrs.min,'0001-01');assert.equal(month.attrs.max,'9999-12');
  assert.equal(month.value,'2025-06');assert.match(month.value,new RegExp(month.attrs.pattern));
  assert.doesNotMatch('2026-13',new RegExp(month.attrs.pattern));
  month.value='';fill(form,{englishName:'Avery'});await form.emit('submit');
  const body=JSON.parse(app.calls.find(c=>c.options.method==='PUT').options.body);
  assert.equal(body.data.alumniSince,null);assert.equal(body.data.englishName,'Avery');
});

test('仅过去身份允许毕业日期，未确认时不丢弃日期和输入',async()=>{
  const past={role:'masters_student',isCurrent:false}, current={role:'phd_student',isCurrent:true};
  for(const memberships of [[],[current],[past,current],[past]]) {
    const record={data:{id:'member',givenName:'Alex',familyName:'Test',memberships,alumniSince:'2026-06'},version:1};
    const app=harness({session:true,override:url=>url.endsWith('/content/people')?reply({items:[record]}):undefined});
    await settle();await app.context.navigate('people');await findButton(app.nodes.workspace,'编辑').emit('click');
    const form=app.nodes.workspace.querySelector('form'), month=form.querySelector('[name=alumniSince]');
    const allowed=!!memberships.length&&memberships.every(m=>!m.isCurrent);
    app.context.confirm=()=>false;
    assert.equal(month.disabled,!allowed);await form.emit('submit');
    assert.equal(app.calls.some(c=>c.options.method==='PUT'),allowed);
    if(!allowed) {
      assert.equal(month.value,'2026-06');app.context.confirm=()=>true;await form.emit('submit');
      const body=JSON.parse(app.calls.find(c=>c.options.method==='PUT').options.body);
      assert.equal(body.data.alumniSince,null);assert.deepEqual(body.data.memberships,memberships);
    }
  }
});

test('图片描述及用途可修改，移除已有 PDF 只提交空引用，不出现路径输入',async()=>{
  const data={id:'a',url:'/assets/a.png',metadata:{alt:'Old',mimeType:'image/png',purpose:'other'}};
  const paper={id:'p',title:'One',year:2025,type:'conference',authors:[{name:'Amy'}],venue:{},pdfPath:'/assets/p.pdf'};
  const app=harness({session:true,override:url=>{
    if(url.endsWith('/content/assets')) return reply({items:[{data,version:1}]});
    if(url.endsWith('/content/publications')) return reply({items:[{data:paper,version:1}]});
  }});
  await settle();await app.context.navigate('assets');await findButton(app.nodes.workspace,'编辑').emit('click');
  let form=app.nodes.workspace.querySelector('form');fill(form,{alt:'New',purpose:'group_photo'});
  await form.emit('submit');
  const saved=JSON.parse(app.calls.find(c=>c.options.method==='PUT').options.body);
  assert.equal(saved.data.metadata.alt,'New');assert.equal(saved.data.metadata.purpose,'group_photo');
  assert.equal(Object.hasOwn(saved.data.metadata,'width'),false);assert.equal(Object.hasOwn(saved.data.metadata,'height'),false);
  await app.context.navigate('publications');await findButton(app.nodes.workspace,'编辑').emit('click');
  form=app.nodes.workspace.querySelector('form');assert.equal(form.querySelector('[name=pdfPath]'),undefined);
  await findButton(form,'移除文件').emit('click');await form.emit('submit');
  assert.equal(JSON.parse(app.calls.filter(c=>c.options.method==='PUT')[1].options.body).data.pdfPath,null);
});

test('保存等待期间锁定整份内容表单，失败解锁且保留输入', async () => {
  const pending = deferred();
  const app = harness({ session: true, override: (url, options) => {

    if (url.endsWith('/content/people') && options.method === 'POST') return pending.promise;
  }});
  await settle(); await app.context.navigate('people');
  await findButton(app.nodes.workspace, '新增成员').emit('click');
  const form = app.nodes.workspace.querySelector('form'), group = form.querySelector('fieldset');
  form.querySelectorAll('input')[0].value = 'new-person';
  form.querySelectorAll('input')[0].value = 'Unsaved name';
  await form.emit('input');
  const submitted = form.emit('submit'); await settle();
  assert.equal(group.disabled, true); assert.equal(app.state().dirty, true);
  assert.ok(form.querySelector('[contenteditable=false]'));
  pending.resolve(reply({detail: 'Too large'}, 422)); await submitted;
  assert.equal(group.disabled, false);
  assert.ok(form.querySelector('[contenteditable=true]'));
  assert.equal(form.querySelectorAll('input')[0].value, 'Unsaved name');
  assert.equal(app.state().dirty, true);
  assert.match(form.textContent, /Too large/);
});

test('账户表单先收集输入再锁定，请求失败后解锁', async () => {
  const pending = deferred();
  const app = harness({session: true, override: (url, options) => url.endsWith('/users') && options.method === 'POST' ? pending.promise : undefined});
  await settle(); const form = await openNewUser(app);
  const submitted = form.emit('submit'); await settle();
  assert.equal(form.querySelector('fieldset').disabled, true);
  assert.equal(JSON.parse(app.calls.find(c => c.options.method === 'POST').options.body).login, 'third');
  pending.resolve(reply({detail: 'Conflict'}, 409)); await submitted;
  assert.equal(form.querySelector('fieldset').disabled, false);
  assert.equal(form.querySelector('[name=login]').value, 'third');
});

async function choose(form, ...files) {
  const picker=form.querySelector('[name=file]');
  picker.files=files;
  await picker.emit('change');
}
const writes=app=>app.calls.filter(c=>c.options.method!=='GET');

test('上传队列只在保存后逐项写入，拒绝第 11 张，失败项单独重试', async () => {
  const attempts=[];
  const app=harness({session:true,hash:'#/assets',override:(_url,options)=>{
    if(options.method!=='POST') return;
    const body=options.body, file=body.get('file');
    const data=JSON.parse(body.get('payload')).data;
    assert.equal(data.metadata.purpose,'group_photo');
    assert.equal(data.url,undefined);
    attempts.push({id:data.id,name:file.name});
    return attempts.length===2?reply({detail:'合成失败'},422):reply({data,version:1},201);
  }});
  await settle();
  for(const title of ['成员照片','首页合照','一般图片']) assert.ok(app.nodes.workspace.textContent.includes(title));
  app.context.batchImages('group_photo');
  const form=app.nodes.workspace.querySelector('form');
  const files=Array.from({length:10},(_,i)=>({name:'photo'+i+'.svg',size:1234}));
  await choose(form,...files);
  assert.match(form.textContent,/已选择 10 \/ 10/);
  await choose(form,files[0]);
  assert.match(app.nodes.message.textContent,/最多选择 10/);
  assert.equal(writes(app).length,0);
  await form.emit('submit');
  assert.equal(attempts.length,10);
  assert.match(form.textContent,/已保存 9 张/);
  assert.match(app.nodes.message.textContent,/合成失败/);
  assert.ok(app.state().dirty);
  await findButton(form,'重试').emit('click');
  assert.deepEqual(attempts[10],attempts[1]);
  assert.equal(attempts.length,11);
  assert.equal(app.state().dirty,false);
  assert.match(form.textContent,/已保存 10 张/);
});

test('文件名可手改、可切回自动模式，重名需确认后才重新提交',async()=>{
  const app=harness({session:true,hash:'#/publications',override:(_url,opts)=>{
    if(opts.method==='POST') return reply({code:'pdf_name_taken',detail:'重名',suggestion:'Edited_1.pdf'},409);
  }});
  await settle();await app.context.openEditor('publications');
  const form=app.nodes.workspace.querySelector('form');
  const field=name=>form.querySelector('[name='+name+']');
  fill(form,{name:'Someone',title:'Secure Communication in Mobile Systems',year:'2026',shortName:'CCS'});
  await choose(form,{name:'x.pdf',size:10*1024*1024+1});
  assert.match(app.nodes.message.textContent,/超过 10 MiB/);
  await choose(form,{name:'x.pdf',size:10*1024*1024});
  assert.equal(field('pdfName').value,'2026_CCS_Secure_Communication_in_Mobile');
  field('pdfName').value='Manual';
  await field('pdfName').emit('input');
  field('title').value='中文';
  await field('title').emit('input');
  assert.equal(field('pdfName').value,'Manual');
  await findButton(form,'使用自动生成名称').emit('click');
  assert.equal(field('pdfName').value,'2026_CCS_Paper');
  field('pdfName').value='Edited';await field('pdfName').emit('input');
  assert.equal(writes(app).length,0);
  await form.emit('submit');
  assert.equal(writes(app).length,1);
  assert.equal(writes(app)[0].options.body.get('pdfName'),'Edited');
  assert.equal(writes(app)[0].options.headers['Content-Type'],undefined);
  assert.match(app.nodes.message.textContent,/Edited_1\.pdf/);
  await findButton(app.nodes.message,'使用建议名称').emit('click');
  await settle();
  assert.equal(writes(app)[1].options.body.get('pdfName'),'Edited_1');
});

test('论文普通编辑保留路径，选择从回收站恢复时只发送恢复标识',async()=>{
  const app=harness({session:true,hash:'#/publications',override:(_url,opts)=>{
    if(opts.method==='PUT') return reply({error:'not a success'},200);
  }});
  await settle();
  const row={version:4,data:{id:'p',year:2025,title:'Old',type:'journal',authors:[{name:'An Author'}],
    pdfPath:'/assets/papers/2025/Original.pdf'}};
  await app.context.openEditor('publications',row);
  const form=app.nodes.workspace.querySelector('form');
  fill(form,{title:'New'});
  await form.querySelector('[name=title]').emit('input');await form.emit('input');
  await form.emit('submit');
  assert.equal(JSON.parse(writes(app)[0].options.body).data.pdfPath,row.data.pdfPath);
  assert.match(app.nodes.message.textContent,/响应异常/);
  assert.equal(app.state().dirty,true);
  assert.equal(form.querySelector('[name=title]').value,'New');
  await app.context.openEditor('publications',row,{id:'012345',name:'from.pdf',size:100});
  await app.nodes.workspace.querySelector('form').emit('submit');
  assert.equal(writes(app)[1].options.body.get('restoreId'),'012345');
  assert.equal(writes(app)[1].options.body.has('file'),false);
});

test('照片单选，离开保护和账号失效时清空待上传文件',async()=>{
  let expired=false;
  const app=harness({session:true,override:(url)=>expired&&url.endsWith('/session')?reply({},401):undefined});
  await settle();await app.context.openEditor('people');
  const form=app.nodes.workspace.querySelector('form');
  const photo={name:'one.jpg',size:5000};
  await choose(form,photo,photo);
  assert.match(app.nodes.message.textContent,/一个文件/);
  await choose(form,photo);
  assert.equal(app.state().urls.size,1);
  app.context.confirm=()=>false;
  await app.context.navigate('publications');
  assert.equal(app.nodes.workspace.querySelector('form'),form);
  expired=true;
  await app.context.checkSession();
  assert.equal(app.state().urls.size,0);
  assert.equal(app.nodes.workspace.textContent,'');
  assert.equal(app.nodes['admin-shell'].hidden,true);
  assert.equal(writes(app).length,0);
});

test('论文分页、作者搜索和 PDF 状态筛选可组合使用',async()=>{
  const items=Array.from({length:27},(_,i)=>({version:1,data:{id:'r'+i,title:'Title '+i,year:2026,
    type:'conference',venue:{name:'Example',shortName:'EX'},authors:[{name:i<2?'Member':'Other'}],pdfPath:i%2?null:'/assets/p.pdf'}}));
  const app=harness({session:true,hash:'#/publications',override:(url)=>url.endsWith('/content/publications')?reply({items}):undefined});
  await settle();
  const view=app.nodes.workspace;
  assert.equal(view.querySelectorAll('tr').length,26);
  await findButton(view,'下一页').emit('click');
  assert.equal(view.querySelectorAll('tr').length,3);
  fill(view,{search:'member',pdf:'yes'});
  await view.querySelector('[name=search]').emit('input');
  await view.querySelector('[name=pdf]').emit('change');
  assert.equal(view.querySelectorAll('tr').length,2);
  assert.match(view.textContent,/Title 0/);
});

test('旧的个人主页书签在登录后转到成员列表，匿名不读取成员资料', async () => {
  const app = harness({ hash: '#/profile' }); await settle();
  assert.equal(app.calls.some(call => call.url.includes('/admin/')), false);
  await login(app);
  assert.equal(app.location.hash, '#/people');
  assert.match(app.nodes.workspace.textContent, /成员与校友/);
  assert.ok(findButton(app.nodes.workspace,'新增成员'));
  assert.equal(app.nodes.workspace.querySelector('[name=member]'),undefined);
});

test('成员身份、简介、照片和基本信息一次保存，旧身份规范化且保持原版本', async () => {
  const app = harness({session:true,hash:'#/people',override:(_,options)=>{
    if (options.method==='PUT') return reply({data:JSON.parse(options.body).data,version:8});
  }}); await settle();
  const record = {data: {id: 'synthetic-person', name: 'Synthetic Name', familyName: 'Name', givenName: 'Synthetic', englishName:null, title: 'Professor', bioMarkdown: 'Original', portrait: null, memberships: [{role: 'faculty', isCurrent: true}], links: [{label: 'Keep', url: 'https://example.org/'}], publicEmail: 'person@example.org', interests: ['Privacy'], alumniSince: null, publicationIds: ['paper-1']}, version: 7};
  const portrait = {url: '/assets/new.jpg', metadata: {mimeType: 'image/jpeg', alt: 'New portrait', caption: null, credit: ''}};
  await app.context.openEditor('people',record);
  const form=app.nodes.workspace.querySelector('form');
  assert.equal(app.nodes.workspace.querySelectorAll('form').length,1);
  const rich=form.querySelector('[contenteditable=true]');
  app.context.renderProfileMarkdown('New **biography**',rich);
  await rich.emit('input');
  assert.equal(form.querySelector('[name=bioMarkdown]').value,'New **biography**');
  assert.equal(form.querySelector('[class=profile-preview]').querySelector('strong').textContent,'biography');
  fill(form,{englishName:'Alex',photoURL:portrait.url,alt:portrait.metadata.alt});
  await form.querySelector('[name=photoURL]').emit('input');
  assert.equal(writes(app).length,0);
  await form.emit('submit');
  assert.equal(writes(app).length,1);
  assert.match(app.nodes.notice.textContent,/已保存/);
  const plain=JSON.parse(writes(app)[0].options.body);
  const expected = {...record.data,englishName:'Alex',memberships:[{role:'professor',isCurrent:true}],bioMarkdown: 'New **biography**', portrait};
  delete expected.name; delete expected.publicationIds;
  assert.deepEqual(plain, {data: expected, version: 7});
  assert.equal(record.data.bioMarkdown, 'Original');
  assert.equal(record.data.portrait, null);
  for (const bad of ['javascript:alert(1)', 'data:text/html,unsafe', 'https://user:password@example.org/']) assert.equal(app.context.safeProfileLink(bad), '');
  assert.equal(app.context.safeProfileLink('https://example.org/path'), 'https://example.org/path');
});

test('可视化编辑和成员预览保留粗体、列表和普通链接，阻止外部图片与活动 HTML',async()=>{
  const app=harness();await settle();
  const {renderProfileMarkdown,profileMarkdownFromEditor,profilePhotoURL}=app.context;
  const root=new Element('div');
  renderProfileMarkdown('**Profile**\n\n- [One](https://example.org/)\n- Two',root);
  assert.equal(root.querySelector('strong').textContent,'Profile');
  assert.equal(root.querySelectorAll('li').length,2);
  assert.equal(profileMarkdownFromEditor(root),'**Profile**\n\n- [One](https://example.org/)\n- Two');
  renderProfileMarkdown('<img src=x> [Bad](javascript:alert(1))',root);
  assert.equal(root.querySelector('img'),undefined);
  assert.equal(root.querySelector('a'),undefined);
  assert.match(root.textContent,/Bad/);
  assert.equal(profilePhotoURL('./assets/photo.png'),'/assets/photo.png');
  for (const url of ['/assets/../private/s.png','/assets/p.pdf','https://other.example.org/assets/x.jpg','/api/v1/admin/media/people/u'])
    assert.equal(profilePhotoURL(url),'');
});

// 从成员列表打开编辑页，检查照片来源、版本、权限与页面生命周期。
async function profileHarness(onSave) {
  const members=['alex','pat'].map(id=>({version:4,data:{id,name:id,givenName:id,familyName:'Test',
    publicationIds:['paper'],bioMarkdown:'**'+id+'**\n\n\nUnchanged.',portrait:null,interests:['Systems']}}));
  const assets=[{version:1,data:{id:'group',url:'/assets/group.jpg',metadata:{
    alt:'Group',purpose:'group_photo',mimeType:'image/jpeg',caption:'Original',credit:'Lab'}}}];
  const app=harness({hash:'#/people',session:true,override:(url,options)=>{
    if (url.endsWith('/content/people')) return reply({items:members});
    if (url.endsWith('/content/assets')) return reply({items:assets});
    if (options.method==='PUT') return onSave(options,members);
  }});
  await settle();
  async function edit(index) {
    await app.nodes.workspace.querySelectorAll('button').filter(b=>b.textContent==='编辑')[index].emit('click');
    return app.nodes.workspace.querySelector('form');
  }
  return {app,edit,form:await edit(0)};
}

test('成员选用资源库图片只保存照片字段，冲突不清空输入，成功后沿用服务器版本',async()=>{
  let conflict=true;
  const {app,edit,form}=await profileHarness((options,members)=>{
    if (conflict) return reply({detail:'其他管理员已修改此内容',code:'version_conflict'},409);
    const {data,version}=JSON.parse(options.body);
    members[0]={data,version:version+1};
    return reply(members[0]);
  });
  const library=form.querySelector('[name=library]');
  library.value='group';await library.emit('change');
  assert.equal(form.querySelector('img').getAttribute('src'),'/assets/group.jpg');
  assert.equal(writes(app).length,0);
  app.context.confirm=()=>false;
  await findButton(form,'取消').emit('click');
  assert.equal(app.nodes.workspace.querySelector('form'),form);
  await form.emit('submit');
  const {url,options}=writes(app)[0];
  assert.equal(url,'/api/v1/admin/content/people/alex');
  assert.equal(options.headers['X-CSRF-Token'],'test-csrf');
  const {data,version}=JSON.parse(options.body);
  assert.equal(version,4);
  assert.equal(data.bioMarkdown,'**alex**\n\n\nUnchanged.');
  assert.deepEqual(data.portrait.metadata,{alt:'Group',credit:'Lab',caption:'Original',mimeType:'image/jpeg'});
  assert.equal('publicationIds' in data||'name' in data,false);
  assert.equal(app.state().dirty,true);
  assert.equal(app.nodes.workspace.querySelector('form'),form);
  assert.match(app.nodes.message.textContent,/已修改/);
  assert.equal(form.querySelector('fieldset').disabled,false);
  conflict=false;await form.emit('submit');
  assert.equal(app.state().dirty,false);
  await (await edit(0)).emit('submit');
  assert.equal(JSON.parse(writes(app).at(-1).options.body).version,5);
});

test('成员换图在提交前不上传，账号失效时清除表单和暂存预览',async()=>{
  const {app,form}=await profileHarness(()=>reply({detail:'登录已失效'},401));
  const file={name:'avatar.png',size:2500};
  await choose(form,file);
  assert.equal(writes(app).length,0);
  assert.equal(app.state().urls.size,1);
  await form.emit('submit');
  const {body}=writes(app)[0].options;
  assert.equal(body.get('file'),file);
  assert.equal(JSON.parse(body.get('payload')).version,4);
  assert.equal(app.state().urls.size,0);
  assert.equal(app.nodes.workspace.textContent,'');
  assert.equal(app.nodes['admin-shell'].hidden,true);
});

test('恢复成员照片沿用成员表单，改用新上传的图片会取消恢复',async()=>{
  const {app}=await profileHarness(()=>reply({detail:'模拟冲突'},409));
  const member={version:3,data:{id:'alex',givenName:'Alex',familyName:'Test',bioMarkdown:'Original'}};
  const restored={id:'old-photo',name:'restored.webp',size:1200};
  await app.context.openEditor('people',member,restored);
  const form=app.nodes.workspace.querySelector('form');
  assert.equal(form.querySelector('img').getAttribute('src'),'/api/v1/admin/media/trash/old-photo');
  assert.match(form.textContent,/等待恢复/);
  fill(form,{alt:'Portrait'});
  await form.emit('submit');
  const first=writes(app)[0].options.body;
  assert.equal(first.get('restoreId'),restored.id);
  assert.equal(first.has('file'),false);
  assert.equal(JSON.parse(first.get('payload')).data.portrait.metadata.alt,'Portrait');
  const file={name:'new.jpg',size:5000};
  await choose(form,file);await form.emit('submit');
  const second=writes(app)[1].options.body;
  assert.equal(second.get('file'),file);
  assert.equal(second.has('restoreId'),false);
  await findButton(form,'取消选择').emit('click');
  assert.equal(app.state().urls.size,0);
  assert.equal(form.querySelector('img').hidden,true);
  await form.emit('submit');
  assert.equal(JSON.parse(writes(app)[2].options.body).data.portrait,null);
});

test('切换简介编辑方式保留输入，迟到的文件不能覆盖手动修改',async()=>{
  const {app,form}=await profileHarness(()=>reply({detail:'模拟冲突'},409));
  const pending=deferred(),loader=form.querySelector('[name=profileFile]');
  loader.files=[{size:60,text:()=>pending.promise}];
  const read=loader.emit('change');
  await findButton(form,'编辑原文').emit('click');
  const raw=form.querySelector('[name=bioMarkdown]');
  assert.equal(raw.hidden,false);
  raw.value='**Hello**\n\n- One\n- Two';
  await raw.emit('input');
  pending.resolve('{"bioMarkdown":"Late import"}');await read;
  assert.equal(form.querySelector('[class=profile-preview]').querySelectorAll('li').length,2);
  await findButton(form,'可视化编辑').emit('click');
  assert.equal(raw.hidden,true);
  assert.equal(form.querySelector('[contenteditable=true]').querySelector('strong').textContent,'Hello');
  await form.emit('submit');
  assert.equal(JSON.parse(writes(app)[0].options.body).data.bioMarkdown,raw.value);
});

test('单人资料只在本地读取，延迟返回不能改动新成员，导入文件也不能替换记录 ID、版本或账号',async()=>{
  const {app,edit,form}=await profileHarness(()=>reply({detail:'保留输入'},409));
  const pending=deferred(), first=form.querySelector('[name=profileFile]');
  first.files=[{size:80,text:()=>pending.promise}];
  const read=first.emit('change');
  await findButton(form,'取消').emit('click');
  const second=await edit(1);
  pending.resolve('{"bioMarkdown":"Old profile"}');await read;
  assert.doesNotMatch(second.textContent,/Old profile/);
  const upload=second.querySelector('[name=profileFile]');
  upload.files=[{size:64,text:async()=>'{"people":[],"users":[]}'}];
  await upload.emit('change');
  assert.match(app.nodes.message.textContent,/个人简介/);
  upload.files=[{size:128,text:async()=>'{"id":"other","version":80,"login":"other","bioMarkdown":"**Updated**"}'}];
  await upload.emit('change');
  assert.match(second.textContent,/Updated/);
  assert.equal(writes(app).length,0);
  await second.emit('submit');
  const {data,version}=JSON.parse(writes(app)[0].options.body);
  assert.equal(data.id,'pat');
  assert.equal(version,4);
  assert.equal(data.bioMarkdown,'**Updated**');
  assert.equal('login' in data,false);
});
