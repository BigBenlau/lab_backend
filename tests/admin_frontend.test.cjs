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
  setCustomValidity(text) { this.validationMessage=text; }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return this.attrs[key]; }
  removeAttribute(key) { delete this.attrs[key]; }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this._text = ''; this.children = children; }
  addEventListener(type, fn, options) {
    (this.events[type] ||= []).push(fn);
    options?.signal?.addEventListener('abort',()=>{this.events[type]=this.events[type].filter(item=>item!==fn);});
  }
  async emit(type,props={}) {
    for (const fn of this.events[type] || []) await fn({ currentTarget: this, target:this, preventDefault() {}, stopPropagation() {}, ...props });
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
  after(node) {this.adjacent=node;}
  remove() {}
  close() {this.open=false;}
  showModal() {this.open=true;}
}

// 回應包裝與延後完成工具，用於重現網路回應順序顛倒。
const reply = (data, status = 200) => ({ ok: status < 400, status, headers: {get: name => name==='Content-Type'?'application/json':null}, json: async () => data });
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const settle = () => new Promise((resolve) => setImmediate(resolve));
const identity = {expiresIn:1800, user: { id: 'admin1', displayName: 'Test Admin', active: true, version: 1 }, csrf: 'test-csrf' };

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
  const fallback = (url) => {
    if (url.endsWith('/session')) return session ? reply(identity) : reply({ detail: '需要登录' }, 401);
    if (url.endsWith('/login')) return reply(identity);
    if (url.endsWith('/dashboard')) return reply({counts:{members:0,alumni:0,publications:0,images:0,trash:0},recentActions:[],warnings:[]});
    if (url.includes('/references?')) return reply({ people: [], publications: [], assets: [] });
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
    window: { scrollY:0,innerHeight:900,addEventListener: (name, fn) => { events[name] = fn; } },
    requestAnimationFrame:()=>1,cancelAnimationFrame:()=>{},
    fetch: async (url, options) => { calls.push({ url, options }); return await (override(url, options) ?? fallback(url)); },
    FormData: class extends Map { constructor(form) { super(form?.querySelectorAll('input').map((input) => [input.getAttribute('name'), input.value])); } },
    confirm: () => true, structuredClone, console, URLSearchParams, AbortController, Event, performance,
    setTimeout:()=>1,clearTimeout:()=>{}, URL:class extends URL {
      static createObjectURL() {return 'blob:local';}
      static revokeObjectURL() {}
    },
  });
  vm.runInContext(script, context);
  return { context, nodes, calls, location, events, state: () => vm.runInContext('state', context) };
}

test('官网预览切换页面后只提交文字草稿，保留公开资料与图片', async () => {
  const view={version:'a'.repeat(64),data:{name:'Example',introduction:'Intro',aboutMarkdown:'Old',membersTitle:'Members'},
    preview:{people:[{name:'Member',portrait:'/assets/portrait.jpg'}],photos:{assets:[]},publications:[]}};
  const app=harness({session:true,hash:'#/homepage',override:(url,options)=>{
    if(url.endsWith('/homepage')) return reply(options.method==='PUT'?{ok:true}:structuredClone(view));
    if(url==='/preview/lab.html') return {ok:true,text:()=>'<script src="./lab.js"></script>'};
  }});
  await settle();
  const form=app.nodes.workspace.querySelector('form');
  const frame=form.querySelector('iframe');
  assert.match(frame.srcdoc,/src="\/preview\/lab.js"/);
  assert.deepEqual(frame.labPreview.preview,view.preview);
  const draft=frame.labPreview;
  draft.data.aboutMarkdown='New intro';
  draft.change();
  draft.navigate=path=>draft.select(path);
  await findButton(form,'成员').emit('click');
  assert.equal(app.state().copyPage,'member');
  draft.data.membersTitle='Team';
  draft.change();
  assert.equal(app.state().dirty,true);
  await form.emit('submit');
  const save=app.calls.find(call=>call.options.method==='PUT');
  assert.deepEqual(JSON.parse(save.options.body),{version:view.version,data:{...view.data,aboutMarkdown:'New intro',membersTitle:'Team'}});
});

test('SQLite11 校验路径定位到标签、研究方向和对应的链接输入框', async () => {
  const {context}=harness();
  await settle();
  const form=new Element('form');
  const inputs=['tag','interest','url','url'].map(name=>{
    const field=new Element('input');
    field.setAttribute('name',name);
    form.append(field);
    return field;
  });
  for (const [path,expected] of [[['tags',2],0],[['interests',3],1],[['links',1,'url'],3]]) {
    context.report({fields:[['body','data',...path]],message:'请检查格式'},'无法保存',form);
    assert.equal(inputs[expected].getAttribute('aria-invalid'),'true');
    assert.equal(inputs.filter(el=>el.getAttribute('aria-invalid')).length,1);
    await inputs[expected].emit('input');
    assert.equal(inputs[expected].getAttribute('aria-invalid'),undefined);
  }
});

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
  assert.equal(app.nodes.navigation.querySelectorAll('a').length, 9);
  assert.deepEqual(app.calls.filter(c=>c.url.includes('/admin/')).map(c=>c.url),['/api/v1/admin/dashboard']);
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

test('点击标志或名称返回工作台，从工作台新增时也会保护未保存内容',async()=>{
  const app=harness({session:true,hash:'#/people'});
  await settle();
  const link=app.nodes['dashboard-link'];
  assert.match(html,/<a [^>]*id="dashboard-link"[^>]*href="#\/dashboard"[^>]*><img [^>]*>CASINO Lab<\/a>/);
  assert.equal(app.state().page,'people');
  await link.emit('click');
  assert.equal(app.location.hash,'#/dashboard');
  await findButton(app.nodes.workspace,'新增成员').emit('click');
  const form=app.nodes.workspace.querySelector('form');
  await form.emit('input');
  app.context.confirm=()=>false;
  await link.emit('click');
  assert.equal(app.nodes.workspace.querySelector('form'),form);
  assert.equal(app.state().dirty,true);
  app.context.confirm=()=>true;
  await link.emit('click');
  assert.ok(app.nodes.workspace.querySelector('[class=stats]'));
  assert.equal(app.state().dirty,false);
});

test('工作台只列成员、校友、论文和图片，成员与校友可分别筛选，回收站仍可从导航进入',async()=>{
  const app=harness({override:url=>{
    if(url.endsWith('/dashboard')) return reply({counts:{members:9,alumni:3,publications:0,images:0,trash:5},
      recentActions:[],warnings:[]});
  }});
  await settle(); await login(app);
  const stats=app.nodes.workspace.querySelector('[class=stats]');
  assert.deepEqual(stats.querySelectorAll('button').map(b=>b.textContent),['在组成员9','校友3','论文0','图片0']);
  assert.doesNotMatch(app.nodes.workspace.textContent,/回收站/);
  assert.equal(app.nodes.navigation.querySelector('[href=#/trash]').textContent,'回收站');
  for(const [index,status] of [[0,'current'],[1,'alumni']]) {
    const card=app.nodes.workspace.querySelector('[aria-label=成员与校友]');
    assert.equal(card.getAttribute('role'),'group');
    const buttons=card.querySelectorAll('button');
    assert.deepEqual(buttons.map(b=>b.textContent),['在组成员9','校友3']);
    await buttons[index].emit('click');
    assert.equal(app.state().page,'people');
    assert.equal(app.state().filters.people.status,status);
    if(!index) await app.context.navigate('dashboard');
  }
});

test('登录后的工作台与操作记录都能显示空目标、成员、论文、资产和账号',async()=>{
  const refs={people:[{id:'m1',label:'Alex Test'}],publications:[{id:'p1',label:'A Paper'}],
    assets:[{id:'a1',label:'Team Photo'}]};
  const items=['','people/m1','publications/p1','assets/a1','second'].map((target,i)=>({
    at:'2026-01-01T00:00:00Z',actor:'admin1',action:i===0?'auth.login':i===4?'user.created':'content.updated',target,
  }));
  const app=harness({override:url=>{
    if(url.includes('/references?')) return reply(refs);
    if(url.endsWith('/dashboard')) return reply({counts:{members:1,alumni:0,publications:1,images:1,trash:0},
      recentActions:items.map((r,i)=>({...r,actorLabel:'Test Admin',targetLabel:['','Alex Test','A Paper','Team Photo','Second Admin'][i]})),
      warnings:['操作记录即将达到容量上限']});
    if(url.endsWith('/content/people')) return reply({items:[{data:{id:'m1',name:'Alex Test'}}]});
    if(url.endsWith('/content/publications')) return reply({items:[{data:{id:'p1',title:'A Paper'}}]});
    if(url.endsWith('/content/assets?view=images')) return reply({items:[{data:{id:'a1',url:'/assets/group.jpg',metadata:{caption:'Team Photo'}}}]});
    if(url.includes('/audit?')) return reply({items,total:items.length,warnings:['操作记录即将达到容量上限']});
  }});
  await settle();await login(app);
  for(const page of ['dashboard','audit']) {
    if(page==='audit') await app.context.navigate(page);
    assert.equal(app.calls.filter(c=>c.url.includes('/references?')).length,page==='dashboard'?0:1);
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
  const app = harness({ override: (url) => url.endsWith('/login') ?
    reply({ code:'invalid_credentials', detail:'账号或密码错误' },401) : undefined });
  await settle(); await login(app);
  assert.equal(app.nodes['admin-shell'].hidden, true);
  assert.equal(app.nodes['login-error'].textContent, '账号或密码错误');
  assert.equal(app.nodes.toast.hidden,true);
  assert.equal(app.nodes.toast.textContent,'');
  assert.ok(!app.nodes.message.open);
  assert.equal(app.state().user, null);
  assert.equal(app.calls.some((call) => call.url.includes('/admin/')), false);
  assert.equal(app.nodes['login-form'].querySelector('[name=login]').value,'tester');
  assert.equal(app.nodes['login-form'].querySelector('[name=password]').value, '');
  await app.nodes['login-form'].emit('input');
  assert.equal(app.nodes['login-error'].textContent,'');
});

test('登录服务异常的提示可关闭、替换和自动消失，不包含登录输入',async()=>{
  let status=503;
  const app=harness({override:url=>{
    if(!url.endsWith('/login')) return;
    if(status===401) return reply({detail:'账号或密码无效'},401);
    const response=reply({code:'unavailable',detail:'服务暂时不可用'},status);
    response.headers.get=name=>name==='Content-Type'?'application/json':name==='X-Request-ID'?'req-123':null;
    return response;
  }});
  await settle();
  const {toast,message}=app.nodes, timers=new Map();
  let serial=0, copied;
  app.context.setTimeout=(fn,ms)=>{assert.equal(ms,20000); timers.set(++serial,fn); return serial;};
  app.context.clearTimeout=id=>timers.delete(id);
  app.context.navigator={clipboard:{writeText:async text=>{copied=text;}}};
  await login(app);
  assert.ok(!message.open);
  assert.equal(app.nodes['login-error'].textContent,'');
  assert.equal(toast.hidden,false);
  assert.match(toast.querySelector('[role=alert]').textContent,/登录失败.*服务暂时不可用/);
  assert.equal(toast.querySelector('details').getAttribute('open'),undefined);
  await findButton(toast,'复制详情').emit('click');
  assert.match(copied,/unavailable.*\nHTTP  503\n请求编号  req-123/);
  assert.doesNotMatch(copied,/tester|example-password|test-csrf/);
  const oldTimer=timers.get(1);
  await login(app);
  assert.deepEqual([...timers.keys()],[2]);
  oldTimer();
  assert.equal(toast.hidden,false);
  await toast.querySelector('[aria-label=关闭提示]').emit('click');
  assert.equal(timers.size,0);
  assert.equal(toast.hidden,true);
  assert.equal(toast.textContent,'');
  await login(app);
  timers.get(3)();
  assert.equal(toast.hidden,true);
  assert.equal(toast.textContent,'');
  await login(app);
  status=401;
  await login(app);
  assert.equal(app.nodes['login-error'].textContent,'账号或密码无效');
  assert.equal(toast.hidden,true);
  assert.ok(!message.open);
});

test('技术提示的横条和倒计时同步暂停，悬停、键盘和标签页可见性分别生效',async()=>{
  const app=harness(); await settle();
  const {toast}=app.nodes, timers=new Map();
  let now=0, serial=0;
  app.context.performance={now:()=>now};
  app.context.setTimeout=(fn,ms)=>{timers.set(++serial,{fn,ms}); return serial;};
  app.context.clearTimeout=id=>timers.delete(id);
  // 用可控时钟检查动画和实际关闭时间，不让测试依赖浏览器帧率。
  const create=app.context.document.createElement;
  app.context.document.createElement=tag=>{
    const node=create(tag);
    node.animate=(frames,options)=>node.animation={frames,options,
      play(){this.state='running';},pause(){this.state='paused';},cancel(){this.state='cancelled';}};
    return node;
  };
  app.context.showToast('读取失败','请稍后重试','HTTP  503');
  const track=toast.querySelector('[class=toast-track]'), bar=track.querySelector('span').animation;
  assert.equal(track.getAttribute('aria-hidden'),'true');
  assert.equal(bar.options.duration,20000);
  assert.equal(bar.frames[0].transform,'scaleX(1)');
  assert.equal(bar.frames.at(-1).transform,'scaleX(0)');
  assert.deepEqual(Array.from(bar.frames,frame=>frame.backgroundColor),
    ['var(--timer-green)','var(--timer-gold)','var(--timer-red)','var(--timer-red)']);
  assert.equal(bar.frames[1].offset,0.5);
  assert.equal(bar.frames[2].offset,0.85);
  assert.equal(timers.get(1).ms,20000);
  const originalText=toast.textContent;
  now+=5000;
  await toast.emit('pointerenter',{pointerType:'mouse'});
  assert.equal(timers.size,0);
  assert.equal(bar.state,'paused');
  assert.equal(bar.currentTime,5000);
  assert.equal(toast.querySelector('[role=alert]').textContent,'读取失败请稍后重试');
  assert.equal(toast.textContent,originalText);
  now+=45000;
  const copy=findButton(toast,'复制详情');
  copy.matches=()=>false;
  await toast.emit('focusin',{target:copy});
  await toast.emit('pointerleave',{pointerType:'mouse'});
  assert.equal(timers.get(2).ms,15000);
  assert.equal(bar.state,'running');
  assert.equal(toast.textContent,originalText);

  now+=2000;
  const close=toast.querySelector('[aria-label=关闭提示]');
  close.matches=selector=>selector===':focus-visible';
  await toast.emit('focusin',{target:close});
  assert.equal(bar.state,'paused');
  assert.equal(bar.currentTime,7000);
  app.context.document.hidden=true; app.events.visibilitychange();
  await toast.emit('focusout',{relatedTarget:null});
  assert.equal(timers.size,0);
  now+=60000;
  app.context.document.hidden=false; app.events.visibilitychange();
  assert.equal(timers.get(3).ms,13000);
  assert.equal(bar.state,'running');
  await toast.emit('pointerenter',{pointerType:'mouse'});
  await close.emit('click');
  await toast.emit('pointerleave',{pointerType:'mouse'});
  assert.equal(bar.state,'cancelled');
  assert.equal(toast.hidden,true);
  assert.equal(timers.size,0);

  // 提示替换时鼠标可能已经在框内。触屏事件不应取消鼠标的暂停状态。
  app.context.window.matchMedia=()=>({matches:true});
  toast.matches=selector=>selector===':hover';
  app.context.showToast('保存失败','请重试');
  const next=toast.querySelector('[class=toast-track]').querySelector('span').animation;
  assert.equal(next.options.easing,'steps(20)');
  assert.equal(next.state,'paused');
  await toast.emit('pointerleave',{pointerType:'touch'});
  assert.equal(timers.size,0);
  await toast.emit('pointerleave',{pointerType:'mouse'});
  assert.equal(timers.get(4).ms,20000);
  timers.get(4).fn();
  assert.equal(toast.hidden,true);
  assert.equal(next.state,'cancelled');
});

test('手机展开技术详情暂停，收起后只计算剩余时间，旧详情不能影响新提示',async()=>{
  const app=harness(); await settle();
  const {toast}=app.nodes, timers=new Map();
  let now=0, serial=0;
  app.context.performance={now:()=>now};
  app.context.setTimeout=(fn,ms)=>{timers.set(++serial,ms); return serial;};
  app.context.clearTimeout=id=>timers.delete(id);
  app.context.window.matchMedia=query=>({matches:query==='(hover: none)'});
  app.context.showToast('保存失败','请稍后重试','HTTP  503');
  const info=toast.querySelector('details');
  const originalText=toast.textContent;
  now+=8000;
  info.open=true; await info.emit('toggle');
  assert.equal(timers.size,0);
  assert.equal(toast.textContent,originalText);
  now+=60000;
  app.context.document.hidden=true; app.events.visibilitychange();
  info.open=false; await info.emit('toggle');
  assert.equal(timers.size,0);
  app.context.document.hidden=false; app.events.visibilitychange();
  assert.deepEqual([...timers.values()],[12000]);
  assert.equal(toast.textContent,originalText);

  now+=2000;
  info.open=true; await info.emit('toggle');
  info.open=false; await info.emit('toggle');
  assert.deepEqual([...timers.values()],[10000]);
  app.context.showToast('读取失败','请重试');
  info.open=true; await info.emit('toggle');
  assert.deepEqual([...timers.values()],[20000]);
});

test('同一设备上触摸展开暂停，鼠标展开仍按悬停状态计时',async()=>{
  const app=harness(); await settle();
  const {toast}=app.nodes;
  let running=false;
  app.context.setTimeout=()=>{running=true; return 1;};
  app.context.clearTimeout=()=>{running=false;};
  app.context.window.matchMedia=query=>({matches:query==='(any-hover: hover)'});
  toast.matches=()=>false;
  app.context.showToast('读取失败','请重试','HTTP  503');
  assert.equal(running,true);
  const info=toast.querySelector('details'), summary=info.querySelector('summary');
  await summary.emit('pointerdown',{pointerType:'touch'});
  info.open=true; await info.emit('toggle');
  assert.equal(running,false);
  info.open=false; await info.emit('toggle');
  assert.equal(running,true);
  await toast.emit('pointerenter',{pointerType:'mouse'});
  await summary.emit('pointerdown',{pointerType:'mouse'});
  info.open=true; await info.emit('toggle');
  assert.equal(running,false);
  await toast.emit('pointerleave',{pointerType:'mouse'});
  assert.equal(running,true);
});

test('修改密码时旧密码错误只显示红字，不弹窗或显示技术详情',async()=>{
  const app=harness({session:true,hash:'#/account',override:url=>url.endsWith('/password')?
    reply({code:'wrong_password',fields:[['currentPassword']],detail:'当前密码不正确'},400):undefined});
  await settle();
  const form=app.nodes.workspace.querySelector('form');
  fill(form,{currentPassword:'incorrect',newPassword:'Example!234',confirmPassword:'Example!234'});
  await form.emit('submit');
  assert.match(form.textContent,/当前密码不正确/);
  assert.doesNotMatch(form.textContent,/技术详情|wrong_password/);
  assert.equal(app.nodes.toast.hidden,true);
  assert.ok(!app.nodes.message.open);
  const input=form.querySelector('[name=currentPassword]');
  assert.equal(input.getAttribute('aria-invalid'),'true');
  await input.emit('input');
  assert.doesNotMatch(form.textContent,/当前密码不正确/);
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
  assert.equal(app.nodes.toast.hidden,true);
  assert.ok(!app.nodes.message.open);
  assert.equal(app.calls.some((call) => call.options.method === 'POST'), false);
  fill(form, { confirmPassword: 'long-new-password3' }); await form.emit('submit');
  assert.match(app.nodes.toast.textContent, /登录名称已存在/);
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
  await form.querySelector('[name=familyName]').emit('blur');
  assert.equal(form.querySelector('[name=familyName]').value,'NEW PERSON');
  assert.equal(form.querySelectorAll('[name=role]').length,1);
  assert.doesNotMatch(form.textContent,/添加身份|职衔|照片替代文字/);
  await form.emit('submit');
  assert.equal(row,null);
  fill(form,{role:'phd_student'});
  await form.emit('submit');
  await findButton(app.nodes.workspace,'编辑').emit('click');
  form = app.nodes.workspace.querySelector('form');
  form.querySelectorAll('input')[0].value = 'Changed';
  await form.emit('submit');
  assert.match(app.nodes.toast.textContent, /修改冲突/);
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
  const record = { data: { id: 'amy', familyName: 'Chen', givenName: 'Amy', englishName: null, alumniSince: '2026-06', role:'masters_student', name: 'Amy Chen', publicationIds: ['paper-1'], portrait: null }, version: 1, created: {at: '2026-11-06T00:00:00Z', by: 'admin1'}, updated: {at: '2026-11-06T00:00:00Z', by: 'admin1'} };
  const app = harness({ session: true, override: (url, options) => {
    if (url.includes('/references?')) return reply({people: [{id: 'amy', label: 'Amy Chen'}], publications: [{id: 'paper-1', label: 'Linked Paper'}], assets: []});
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
  const form=app.nodes.workspace.querySelector('form');
  const footer=form.querySelector('[class=sticky]');
  assert.match(footer.querySelector('[class=editor-dates muted]').textContent,/创建于.+上次更新/);
  assert.deepEqual(footer.querySelectorAll('button').map(b=>b.textContent),['取消','保存']);
  await form.emit('submit');
  const call = app.calls.find(c => c.url.endsWith('/people/amy') && c.options.method === 'PUT');
  const body = JSON.parse(call.options.body);
  assert.equal(body.data.familyName, 'CHEN'); assert.equal(body.data.givenName, 'Amy');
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

test('学位可搜索和筛选，后台表单、作者候选和回收站保留身份代码与独立中文状态',async()=>{
  const degrees=[['undergraduate','本科生（BSC）'],['masters_student','硕士研究生（MSC）'],['phd_student','博士研究生（PHD）']];
  const members=degrees.map(([role],i)=>({id:'m'+i,givenName:'Name'+i,familyName:'TEST',role,
    portrait:null,alumniSince:null,links:[],interests:[]}));
  const items=members.map(data=>({version:1,data}));
  const app=harness({session:true,hash:'#/people',override:url=>url.endsWith('/content/people')?reply({items}):undefined});
  await settle();
  const work=app.nodes.workspace, search=work.querySelector('[name=search]'), filter=work.querySelector('[name=role]');
  for (const [i,[role,label]] of degrees.entries()) {
    assert.equal(filter.querySelector('[value='+role+']').textContent,label);
    filter.value=role; await filter.emit('change');
    assert.equal(work.querySelectorAll('tr').length,2);
    assert.ok(work.querySelectorAll('tr')[1].textContent.includes(label+'在读学生'));
    const data={...members[i],alumniSince:'2024-06'};
    assert.ok(app.context.trashDetails({kind:'people',data,relatedPapers:[]}).textContent.includes(label+' · 已毕业'));
  }
  filter.value=''; await filter.emit('change');
  search.value='bSc'; await search.emit('input');
  assert.equal(work.querySelectorAll('tr').length,2);
  await findButton(work,'编辑').emit('click');
  const form=work.querySelector('form'), role=form.querySelector('[name=role]');
  assert.equal(role.value,'undergraduate');
  assert.equal(role.querySelector('[value=undergraduate]').textContent,'本科生（BSC）');
  const month=form.querySelector('[name=alumniSince]');
  month.value='2024-06'; await month.emit('input');
  assert.equal(form.querySelector('[class=identity-heading]').querySelector('[role=status]').textContent,'已毕业');
  assert.equal(role.value,'undergraduate');

  const paper=await newPaper(null,{members});
  await paper.field('personId').emit('click');
  for (const [,label] of degrees) assert.ok(memberOptions(paper.form).some(node=>node.textContent.includes(label)));
  assert.doesNotMatch(paper.form.textContent,/STUDENT/);
});

test('毕业日期使用月份控件，选填、月份范围、清空和原值都正确',async()=>{
  const record={data:{id:'old',givenName:'Amy',familyName:'Chen',role:'masters_student',
      alumniSince:'2025-06',portrait:null},version:1};
  const app=harness({session:true,override:url=>url.endsWith('/content/people')?reply({items:[record]}):undefined});
  await settle();await app.context.navigate('people');await findButton(app.nodes.workspace,'编辑').emit('click');
  const form=app.nodes.workspace.querySelector('form'),month=form.querySelector('[name=alumniSince]');
  assert.equal(month.attrs.type,'month');assert.ok(!month.disabled);
  assert.equal(month.attrs.min,'0001-01');assert.equal(month.attrs.max,new Date(Date.now()+8*3600000).toISOString().slice(0,7));
  assert.equal(month.value,'2025-06');assert.match(month.value,new RegExp(month.attrs.pattern));
  assert.doesNotMatch('2026-13',new RegExp(month.attrs.pattern));
  const status=form.querySelector('[class=identity-heading]').querySelector('[role=status]');
  const clear=findButton(form,'清空'),role=form.querySelector('[name=role]');
  assert.equal(status.textContent,'已毕业');assert.equal(clear.hidden,false);
  await clear.emit('click');
  assert.equal(status.textContent,'在读学生');assert.equal(clear.hidden,true);
  role.value='professor';await role.emit('change');
  assert.equal(status.textContent,'在组');
  month.value='2025-06';await month.emit('input');
  assert.equal(status.textContent,'已离组');assert.equal(clear.hidden,false);
  await clear.emit('click');role.value='masters_student';await role.emit('change');
  fill(form,{englishName:'Avery'});await form.emit('submit');
  const body=JSON.parse(app.calls.find(c=>c.options.method==='PUT').options.body);
  assert.equal(body.data.alumniSince,null);assert.equal(body.data.englishName,'Avery');
});

test('未来年月保留输入并阻止提交，UTC+8 跨年后可重新提交',async()=>{
  const record={data:{id:'member',givenName:'Alex',familyName:'Test',role:'phd_student',alumniSince:null,portrait:null},version:1};
  const app=harness({session:true,override:url=>url.endsWith('/content/people')?reply({items:[record]}):undefined});
  let clock=Date.parse('2026-12-31T15:59:59Z');
  app.context.Date=class extends Date {static now(){return clock;}};
  await settle();await app.context.navigate('people');await findButton(app.nodes.workspace,'编辑').emit('click');
  const form=app.nodes.workspace.querySelector('form'), month=form.querySelector('[name=alumniSince]');
  assert.equal(form.querySelector('[name=isCurrent]'),undefined);
  const status=form.querySelector('[class=identity-heading]').querySelector('[role=status]');
  const error=form.querySelector('[id='+month.attrs['aria-describedby']+']');
  assert.equal(status.textContent,'在读学生');
  for(const bad of ['2026-00','2026-13','2027-01']) {
    month.value=bad; await month.emit('input'); await form.emit('submit');
    assert.equal(month.value,bad);assert.equal(writes(app).length,0);
    assert.ok(month.validationMessage);
    assert.equal(error.textContent,month.validationMessage);
    assert.equal(status.textContent,'');
  }
  assert.equal(month.max,'2026-12');assert.equal(month.validationMessage,'毕业／离组年月不能晚于当前月份');
  clock+=1000;await month.emit('focus');
  assert.equal(month.max,'2027-01');assert.equal(month.validationMessage,'');
  assert.equal(error.textContent,'');assert.equal(status.textContent,'已毕业');
  await form.emit('submit');
  assert.equal(JSON.parse(writes(app)[0].options.body).data.alumniSince,'2027-01');
});

test('图片描述及用途可修改，移除已有 PDF 只提交空引用，不出现路径输入',async()=>{
  const data={id:'a',url:'/assets/a.png',metadata:{caption:'Old',mimeType:'image/png',purpose:'other'}};
  const paper={id:'p',title:'One',year:2025,type:'conference',authors:[{name:'Amy'}],tags:[],venueName:null,venueShortName:null,pdfPath:'/assets/p.pdf'};
  const app=harness({session:true,override:url=>{
    if(url.endsWith('/content/assets?view=images')) return reply({items:[{data,version:1}]});
    if(url.endsWith('/content/publications')) return reply({items:[{data:paper,version:1}]});
  }});
  await settle();await app.context.navigate('assets');await findButton(app.nodes.workspace,'编辑').emit('click');
  let form=app.nodes.workspace.querySelector('form');fill(form,{caption:'New',purpose:'group_photo'});
  await form.querySelector('[name=purpose]').emit('change');
  const month=form.querySelector('[name=takenAt]');
  assert.equal(month.getAttribute('type'),'month');
  assert.match(form.textContent,/拍摄年月/);
  fill(form,{takenAt:'2025-11-12'});
  await form.emit('submit');
  assert.equal(writes(app).length,0);
  assert.equal(month.value,'2025-11-12');
  fill(form,{takenAt:'2025-11'});
  await form.emit('submit');
  const saved=JSON.parse(app.calls.find(c=>c.options.method==='PUT').options.body);
  assert.equal(saved.data.metadata.takenAt,'2025-11');
  assert.equal(saved.data.metadata.caption,'New');assert.equal(saved.data.metadata.purpose,'group_photo');
  assert.equal(Object.hasOwn(saved.data.metadata,'width'),false);assert.equal(Object.hasOwn(saved.data.metadata,'height'),false);
  await app.context.navigate('publications');await findButton(app.nodes.workspace,'编辑').emit('click');
  form=app.nodes.workspace.querySelector('form');assert.equal(form.querySelector('[name=pdfPath]'),undefined);
  await findButton(form,'移除文件').emit('click');await form.emit('submit');
  assert.equal(JSON.parse(app.calls.filter(c=>c.options.method==='PUT')[1].options.body).data.pdfPath,null);
});

test('旧合照回填年月，清空后为 null，切换用途不提交隐藏的年月',async()=>{
  const app=harness({session:true});
  await settle();
  const meta={purpose:'group_photo',takenAt:'2024-02-29',mimeType:'image/png'};
  const purpose=app.context.select('purpose',{group_photo:'首页合照',other:'一般图片'},'group_photo');
  const fields=app.context.metadataFields(meta,true,purpose);
  const month=fields.box.querySelector('[name=takenAt]');
  assert.equal(month.value,'2024-02');
  month.value='';
  assert.equal(fields.read().takenAt,null);
  month.type='month';
  await month.emit('paste',{clipboardData:{getData:()=> '2026-13'}});
  assert.equal(month.value,'2026-13');
  assert.throws(()=>fields.read(),/拍摄年月/);
  purpose.value='other';await purpose.emit('change');
  assert.ok(month.disabled);
  assert.ok(!Object.hasOwn(fields.read(),'takenAt'));
});

test('保存等待期间锁定整份内容表单，失败解锁且保留输入', async () => {
  const pending = deferred();
  const app = harness({ session: true, override: (url, options) => {

    if (url.endsWith('/content/people') && options.method === 'POST') return pending.promise;
  }});
  await settle(); await app.context.navigate('people');
  await findButton(app.nodes.workspace, '新增成员').emit('click');
  const form = app.nodes.workspace.querySelector('form'), group = form.querySelector('fieldset');
  fill(form,{role:'postdoc'});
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
  assert.match(app.nodes.toast.textContent, /Too large/);
  assert.doesNotMatch(form.textContent, /Too large/);
  assert.ok(!app.nodes.message.open);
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
    attempts.push({id:data.id,name:file.name,month:data.metadata.takenAt});
    return attempts.length===2?reply({detail:'合成失败'},422):reply({data,version:1},201);
  }});
  await settle();
  for(const title of ['成员照片','首页合照','一般图片']) assert.ok(app.nodes.workspace.textContent.includes(title));
  app.context.batchImages('group_photo');
  const form=app.nodes.workspace.querySelector('form');
  const files=Array.from({length:10},(_,i)=>({name:'photo'+i+'.svg',size:1234}));
  await choose(form,...files);
  assert.match(form.textContent,/已选择 10 \/ 10/);
  const months=form.querySelectorAll('[name=takenAt]');
  assert.equal(months.length,10);
  months[0].value='2024-12';months[1].value='2025-01';
  await choose(form,files[0]);
  assert.match(app.nodes.toast.textContent,/最多选择 10/);
  assert.equal(writes(app).length,0);
  await form.emit('submit');
  assert.equal(attempts.length,10);
  assert.deepEqual(attempts.slice(0,3).map(a=>a.month),['2024-12','2025-01',null]);
  assert.match(form.textContent,/已保存 9 张/);
  assert.match(app.nodes.toast.textContent,/合成失败/);
  assert.ok(app.state().dirty);
  await findButton(form,'重试').emit('click');
  assert.deepEqual(attempts[10],attempts[1]);
  assert.equal(attempts.length,11);
  assert.equal(app.state().dirty,false);
  assert.match(form.textContent,/已保存 10 张/);
});

// 以下使用 PDF.js 的文本块形状和内存文件，真实后台和外部网络均不参与识别。
const paperFile=name=>({name,size:64,arrayBuffer:async()=>new ArrayBuffer(64)});
const memberOptions=form=>form.querySelectorAll('[class=member-option]');
const authorHandles=form=>form.querySelectorAll('[class=author-handle]');
// 模拟浏览器的行位置与指针捕获。通过真实的把手事件触发预览、取消或落位。
async function startAuthorDrag(form,index,heights=[]) {
  const rows=form.querySelectorAll('[class=repeat-row]');
  let top=100;
  rows.forEach((row,i)=>{
    const height=heights[i]||100,rect={top,height,bottom:top+height};
    top+=height+12;
    row.getBoundingClientRect=()=>rect;
    row.style={};
  });
  const handle=authorHandles(form)[index];
  let captured=null;
  handle.setPointerCapture=id=>{captured=id;};
  handle.hasPointerCapture=id=>id===captured;
  handle.releasePointerCapture=()=>{captured=null;};
  const send=(type,clientY,pointerId=4)=>handle.emit(type,{pointerId,clientY,isPrimary:true,button:0});
  await send('pointerdown',rows[index].getBoundingClientRect().top+40);
  return {rows,handle,send};
}
async function chooseExternalAuthor(form,index) {
  await form.querySelectorAll('[name=personId]')[index].emit('click');
  const [external]=memberOptions(form);
  assert.match(external.textContent,/外部作者/);
  await external.emit('click');
}
const block=(str,y,height=10,x=30)=>({str,height,width:str.length*height*.5,transform:[height,0,0,height,x,y]});
const firstPage=[
  block("Proceedings of the 2024 ACM Conference on Testing (ACT '24)",780),
  block('A Better Model',720,20),block('for Synthetic Inputs',695,20),
  block('Li Yu²',640,14,300),block('Jane Doe¹',640,14),
  block('Example University',615),block('Abstract',580),
  block('An article about experiments from 1972.',560),
  block('https://doi.org/10.1234/abc.123.',30),
];
async function newPaper(row,{members=[{id:'member',givenName:'Jane',familyName:'Doe'}],papers=[],onSave}={}) {
  const app=harness({session:true,hash:'#/publications',override:(url,opts)=>{
    if(opts.method==='POST'||opts.method==='PUT') return onSave?.(opts.body)||
      reply({data:JSON.parse(opts.body.get('payload')).data,version:2});
    if(url.endsWith('/references?for=publication')) return reply({
      people:members.map(p=>({...p,label:p.name||[p.givenName,p.familyName].filter(Boolean).join(' '),
        role:p.role||'phd_student',aliases:papers.flatMap(paper=>(paper.authors||[]).filter(a=>a.personId===p.id).map(a=>a.name))})),
      publications:papers.map(p=>({id:p.id,label:p.title,year:p.year||2025,sourceUrl:p.sourceUrl||null,tags:p.tags||[],hasPdf:!!p.pdfPath})),assets:[]});
    if(url.endsWith('/content/publications')) return reply({items:papers.map(p=>({version:1,data:{authors:[],tags:[],venueName:null,venueShortName:null,year:2025,...p}}))});
  }});
  await settle();await app.context.openEditor('publications',row);
  const form=app.nodes.workspace.querySelector('form'),field=name=>form.querySelector('[name='+name+']');
  const names=()=>form.querySelectorAll('[name=name]').map(n=>n.value);
  return {app,form,field,names,save:findButton(form,'保存')};
}
test('论文首先选择 PDF，按首页位置预填可编辑字段，核对后才提交原文件和最终署名',async()=>{
  const {app,form,field,names,save}=await newPaper();
  assert.equal(form.querySelector('h2').textContent,'论文 PDF · 选填');
  assert.match(form.textContent,/自动填写.*可能有误.*核对.*拖放 PDF/);
  let destroyed=0,options,requested,chunk={value:{items:firstPage}};
  app.context.loadPdfReader=async()=>({getDocument:opts=>{
    options=opts;
    return {destroy:async()=>{destroyed++;},promise:Promise.resolve({
      getMetadata:async()=>({info:{Title:'untitled',Author:'anonymous',CreationDate:'D:19990101'}}),
      getPage:async n=>{
        requested=n;
        return {streamTextContent:()=>({getReader:()=>({read:async()=>{const next=chunk;chunk={done:true};return next;}})})};
      }
    })};
  }});
  const file=paperFile('study.pdf'), calls=app.calls.length;
  await choose(form,file);await settle();
  assert.equal(requested,1);assert.equal(destroyed,1);assert.equal(options.data.byteLength,64);
  assert.equal(options.url,undefined);assert.equal(app.calls.length,calls);
  assert.equal(field('title').value,'A Better Model for Synthetic Inputs');
  assert.equal(field('year').value,'2024');assert.equal(field('type').value,'conference');
  assert.equal(field('venueName').value,'ACM Conference on Testing');assert.equal(field('shortName').value,'ACT');
  assert.equal(field('sourceUrl').value,'https://doi.org/10.1234/abc.123');
  assert.equal(field('pdfName').value,'2024_ACT_A_Better_Model_for');
  assert.deepEqual(names(),['Jane Doe','Li Yu']);assert.equal(field('personId').value,'');
  assert.match(form.textContent,/已预填/);assert.equal(save.disabled,false);
  assert.equal(field('title').adjacent.hidden,false);
  assert.match(field('title').adjacent.textContent,/PDF 识别/);
  assert.equal(form.querySelector('[class=pdf-hint]').hidden,false);
  await findButton(form,'关联 Jane Doe · 博士研究生（PHD）').emit('click');
  assert.equal(field('personId').value,'member');assert.deepEqual(names(),['Jane Doe','Li Yu']);
  field('title').value='Corrected Title';await field('title').emit('input');
  field('name').value='J. Doe';await field('name').emit('input');
  assert.equal(field('title').adjacent.hidden,true);
  assert.equal(field('year').adjacent.hidden,false);
  assert.equal(form.querySelector('[class=pdf-hint]').hidden,true);
  assert.equal(field('pdfName').value,'2024_ACT_Corrected_Title');
  await form.emit('submit');
  assert.equal(writes(app).length,1);
  const body=writes(app)[0].options.body, payload=JSON.parse(body.get('payload'));
  assert.equal(body.get('file'),file);assert.equal(payload.data.title,'Corrected Title');
  assert.deepEqual(payload.data.authors,[{name:'J. Doe',personId:'member'},{name:'Li Yu',personId:null}]);
});

test('多种署名按原顺序提示成员，同名不自动关联，手动调整、撤销及历史署名均保留',async()=>{
  const members=[{id:'a',givenName:'Yi',familyName:'Chen',englishName:'Anna',role:'phd_student'},
    {id:'b',givenName:'Yi',familyName:'Chen',englishName:'Bo',role:'masters_student'}];
  const papers=[{id:'older',title:'Previous',authors:[{personId:'a',name:'Y. C. Chen'},{personId:null,name:'Unknown Person'}]}];
  const {app,form,names}=await newPaper(null,{members,papers});
  app.context.readPaperPdf=async()=>({title:'Another Paper',authors:['CHEN, Yi','Outside Name','Anna Chen','Unknown Person']});
  await choose(form,paperFile('new.pdf'));await settle();
  assert.match(form.textContent,/多位同名候选人/);
  const ids=()=>form.querySelectorAll('[name=personId]').map(node=>node.value);
  assert.deepEqual(ids(),['','','','']);
  await findButton(form,'关联 Bo Yi Chen · 硕士研究生（MSC）').emit('click');
  await findButton(form,'关联 Anna Yi Chen · 博士研究生（PHD）').emit('click');
  assert.deepEqual(ids(),['b','','a','']);
  await chooseExternalAuthor(form,2);
  const author=form.querySelectorAll('[name=name]')[2];
  author.value='Y.C. CHEN';await author.emit('input');
  await findButton(form,'关联 Anna Yi Chen · 博士研究生（PHD）').emit('click');
  assert.deepEqual(names(),['CHEN, Yi','Outside Name','Y.C. CHEN','Unknown Person']);
  await authorHandles(form)[0].emit('keydown',{key:'ArrowDown'});
  await form.emit('submit');
  assert.deepEqual(JSON.parse(writes(app)[0].options.body.get('payload')).data.authors,[
    {name:'Outside Name',personId:null},{name:'CHEN, Yi',personId:'b'},
    {name:'Y.C. CHEN',personId:'a'},{name:'Unknown Person',personId:null}]);
});

test('批量粘贴自动关联唯一姓名，改写署名时清除过期关联，只提供姓氏时不猜人',async()=>{
  const {form,field}=await newPaper();
  form.querySelector('textarea').value='Jane Doe\nOutside Name';
  await findButton(form,'批量添加').emit('click');
  const picker=field('personId');
  assert.equal(picker.value,'member');
  assert.equal(picker.attrs['data-linked'],'true');
  assert.match(picker.attrs['aria-label'],/自动关联，Jane Doe/);
  assert.equal(findButton(form,'关联 Jane Doe · 博士研究生（PHD）'),undefined);
  field('name').value='JANE  DOE';await field('name').emit('input');
  assert.equal(picker.value,'member');
  field('name').value='Doe';await field('name').emit('input');
  assert.equal(picker.value,'');assert.equal(picker.attrs['data-linked'],'false');
  assert.equal(findButton(form,'关联 Jane Doe · 博士研究生（PHD）'),undefined);
  field('name').value='DOE, JANE';await field('name').emit('input');
  assert.ok(findButton(form,'关联 Jane Doe · 博士研究生（PHD）'));assert.equal(field('personId').value,'');
});

test('批量添加保留逗号、换行和原署名顺序，自动关联姓名，历史缩写仍需确认',async()=>{
  const members=[{id:'a',givenName:'Chon Kit',familyName:'LAO',englishName:'Ben'},
    {id:'b',givenName:'Jane',familyName:'DOE'},{id:'c',givenName:'Li',familyName:'YU'},
    {id:'d',givenName:'Li',familyName:'YU',role:'professor'},{id:'e',givenName:'Alex',familyName:'CHEN'}];
  const papers=[{id:'old',title:'Earlier',authors:[{name:'A. Chen',personId:'e'},{name:'Guest',personId:null}]}];
  let saved;
  const {app,form,field,names}=await newPaper(null,{members,papers,onSave:body=>{
    saved=JSON.parse(body);return reply({data:saved.data,version:1});
  }});
  const paste=form.querySelector('textarea'),ids=()=>form.querySelectorAll('[name=personId]').map(n=>n.value);
  field('title').value='A new paper';
  paste.value=' Ben Chon Kit Lao, "DOE, Jane"， Li Yu,,\r\n Guest, A.CHEN，Lao \n ';
  const before=app.calls.length;
  await findButton(form,'批量添加').emit('click');
  assert.equal(paste.value,'');
  const expected=['Ben Chon Kit Lao','DOE, Jane','Li Yu','Guest','A.CHEN','Lao'];
  assert.deepEqual(names(),expected);
  assert.deepEqual(ids(),['a','b','','','','']);
  assert.match(form.textContent,/多位同名候选人/);
  assert.match(form.textContent,/已添加 6 位作者，自动关联 2 位成员/);
  assert.ok(findButton(form,'关联 Alex CHEN · 博士研究生（PHD）'));
  await findButton(form,'确认关联 1 位成员').emit('click');
  assert.equal(app.calls.length,before);
  assert.deepEqual(ids(),['a','b','','','e','']);
  assert.deepEqual(names(),expected);
  await findButton(form,'关联 Li YU · 教授（PROFESSOR）').emit('click');
  await form.emit('submit');
  assert.deepEqual(saved.data.authors,expected.map((name,i)=>({name,personId:['a','b','d',null,'e',null][i]})));
});

test('批量追加保留原关联和重复署名，遇到同一成员的多个署名不批量关联',async()=>{
  const row={data:{id:'r',title:'Saved',year:2025,type:'journal',tags:[],authors:[{name:'J. Doe',personId:'a'}]},version:3};
  const members=[{id:'a',givenName:'Jane',familyName:'Doe'},{id:'b',givenName:'Yi',familyName:'Chen',englishName:'Anna'}];
  const {form,field,names}=await newPaper(row,{members});
  const original=field('name'),paste=form.querySelector('textarea');
  await findButton(form,'添加作者').emit('click');
  paste.value='Jane Doe, Anna Chen, Yi Chen, Guest, Guest';
  await findButton(form,'批量添加').emit('click');
  assert.equal(field('name'),original);
  assert.deepEqual(names(),['J. Doe','Jane Doe','Anna Chen','Yi Chen','Guest','Guest']);
  assert.deepEqual(form.querySelectorAll('[name=personId]').map(n=>n.value),['a','','','','','']);
  assert.equal(field('personId').attrs['data-linked'],'true');
  assert.match(field('personId').attrs['aria-label'],/已关联，Jane Doe/);
  assert.equal(form.querySelectorAll('[data-linked=false]').length,5);
  assert.match(form.textContent,/3 位同名或重复匹配/);
  assert.equal(form.querySelectorAll('button').some(b=>b.textContent.startsWith('确认关联')),false);
});

test('自动关联可撤销或手动改选，换序和下一批追加都不覆盖已做的选择',async()=>{
  const members=[{id:'ben',givenName:'Chon Kit',familyName:'LAO',englishName:'Ben'},
    {id:'nora',givenName:'Sinong',familyName:'LU',englishName:'Nora'},
    {id:'ye',givenName:'Ye',familyName:'WANG',englishName:'Kanye'}];
  const {form,names}=await newPaper(null,{members});
  const paste=form.querySelector('textarea'),add=findButton(form,'批量添加');
  const pickers=()=>form.querySelectorAll('[name=personId]');
  paste.value='Chon Kit Lao, Nora Sinong Lu, Outside Name';await add.emit('click');
  assert.deepEqual(pickers().map(p=>p.value),['ben','nora','']);
  assert.deepEqual(pickers().map(p=>p.attrs['data-linked']),['true','true','false']);
  assert.doesNotMatch(form.textContent,/确认关联|可能是实验室成员/);
  await chooseExternalAuthor(form,0);
  assert.equal(pickers()[0].attrs['data-linked'],'false');
  await pickers()[1].emit('click');
  await memberOptions(form)[1].emit('click');
  assert.match(pickers()[1].attrs['aria-label'],/已关联，Ben Chon Kit LAO/);
  const drag=await startAuthorDrag(form,0);
  await drag.send('pointermove',252);
  await drag.send('pointerup',252);
  paste.value='Kanye Wang';await add.emit('click');
  assert.deepEqual(names(),['Nora Sinong Lu','Chon Kit Lao','Outside Name','Kanye Wang']);
  assert.deepEqual(pickers().map(p=>p.value),['ben','','','ye']);
  assert.deepEqual(pickers().map(p=>p.attrs['data-linked']),['true','false','false','true']);
});

test('拖动把手可跨越不同高度的作者行，松手才改变署名、关联、序号和删除目标',async()=>{
  const {form,names,app}=await newPaper();
  assert.equal(authorHandles(form)[0].disabled,true);
  form.querySelector('textarea').value='Same, Jane Doe, Other, Same';
  await findButton(form,'批量添加').emit('click');
  assert.equal(findButton(form,'上移'),undefined);
  assert.equal(findButton(form,'下移'),undefined);
  const inputs=form.querySelectorAll('[name=name]');
  const picker=form.querySelectorAll('[name=personId]')[1];
  await picker.emit('click');
  const {send,rows,handle}=await startAuthorDrag(form,1,[160,100,190,120]);
  assert.equal(picker.attrs['aria-expanded'],'false');
  await send('pointermove',600);
  assert.equal(rows[1].attrs['data-dragging'],'true');
  assert.equal(rows[3].style.transform,'translateY(-112px)');
  assert.deepEqual(names(),['Same','Jane Doe','Other','Same']);
  await send('pointerup',600);
  assert.equal(handle.hasPointerCapture(4),false);
  assert.deepEqual(names(),['Same','Other','Same','Jane Doe']);
  assert.match(form.textContent,/已添加 4 位作者，自动关联 1 位成员/);
  assert.equal(form.querySelectorAll('[name=name]')[2],inputs[3]);
  assert.equal(form.querySelectorAll('[name=personId]')[3],picker);
  assert.equal(picker.value,'member');
  assert.match(picker.attrs['aria-label'],/自动关联/);
  const next=await startAuthorDrag(form,3);
  await next.send('pointermove',50);await next.send('pointerup',50);
  assert.deepEqual(names(),['Jane Doe','Same','Other','Same']);
  await findButton(form.querySelectorAll('[class=repeat-row]')[2],'移除').emit('click');
  assert.deepEqual(names(),['Jane Doe','Same','Same']);
  assert.deepEqual(authorHandles(form).map(b=>b.textContent),['1','2','3']);
  assert.equal(writes(app).length,0);
});

test('取消、失去指针、另一根手指及原地松手均不改作者顺序或未保存状态',async()=>{
  const row={data:{id:'p',title:'Saved',year:2025,type:'journal',tags:[],
    authors:[{name:'Jane Doe',personId:'member'},{name:'Guest'}]},version:1};
  const {app,form,names}=await newPaper(row);
  for(const end of ['pointercancel','lostpointercapture','Escape','blur','pointerup']) {
    const {send,rows,handle}=await startAuthorDrag(form,0);
    await send('pointermove',256,8);
    assert.equal(rows[0].attrs['data-dragging'],undefined);
    await send('pointermove',end==='pointerup'?141:256);
    await send('pointerup',256,8);
    assert.equal(handle.hasPointerCapture(4),true);
    if(end==='Escape') await handle.emit('keydown',{key:'Escape'});
    else await send(end,141);
    await send('pointerup',256);
    assert.equal(rows[0].attrs['data-dragging'],undefined);
    assert.equal(rows[1].style.transform,'');
    assert.equal(app.state().cancelAuthorDrag,null);
    assert.deepEqual(names(),['Jane Doe','Guest']);
    assert.equal(app.state().dirty,false);
  }
  await authorHandles(form)[0].emit('keydown',{key:'ArrowUp'});
  assert.equal(app.state().dirty,false);
  await authorHandles(form)[0].emit('keydown',{key:'End'});
  assert.deepEqual(names(),['Guest','Jane Doe']);
  assert.equal(app.state().dirty,true);
  await authorHandles(form)[1].emit('keydown',{key:'Home'});
  assert.deepEqual(names(),['Jane Doe','Guest']);
  assert.equal(writes(app).length,0);
});

test('在松手前提交会撤销排序预览，保存期间不能重新排序',async()=>{
  const pending=deferred();
  const {app,form,field,names}=await newPaper(null,{onSave:()=>pending.promise});
  field('title').value='Ordering';
  form.querySelector('textarea').value='Jane Doe, Guest';
  await findButton(form,'批量添加').emit('click');
  const {send,handle}=await startAuthorDrag(form,0);
  await send('pointermove',256);
  const saving=form.emit('submit');
  await settle();
  assert.equal(app.state().cancelAuthorDrag,null);
  assert.equal(handle.hasPointerCapture(4),false);
  await send('pointerup',256);
  await handle.emit('keydown',{key:'End'});
  assert.deepEqual(names(),['Jane Doe','Guest']);
  const data=JSON.parse(writes(app)[0].options.body).data;
  assert.deepEqual(data.authors,[{name:'Jane Doe',personId:'member'},{name:'Guest',personId:null}]);
  pending.resolve(reply({data,version:1}));
  await saving;
});

test('历史署名与他人姓名冲突、同名候选跨行冲突、拼写相近时均不自动关联',async()=>{
  const members=[{id:'a',givenName:'Yi',familyName:'Chen',englishName:'Anna'},
    {id:'b',givenName:'Yi',familyName:'Chen'},{id:'c',givenName:'Jane',familyName:'Doe'}];
  const papers=[{id:'older',title:'Old',authors:[{personId:'b',name:'Jane Doe'}]}];
  const {form}=await newPaper(null,{members,papers});
  form.querySelector('textarea').value='Anna Yi Chen, Yi Chen, Jane Doe, Jane Do, Chen';
  await findButton(form,'批量添加').emit('click');
  assert.deepEqual(form.querySelectorAll('[name=personId]').map(p=>p.value),['','','','','']);
  assert.equal(form.querySelectorAll('[data-linked=true]').length,0);
  assert.match(form.textContent,/3 位同名或重复匹配/);
  assert.equal(form.querySelectorAll('button').some(b=>b.textContent.startsWith('确认关联')),false);
});

test('仅匹配历史缩写时，改回外部作者或移除后，一键确认只处理本批剩余候选',async()=>{
  const members=['Anna','Bo','Dan','Eve'].map(first=>({id:first,givenName:first,familyName:'Li'}));
  const papers=[{id:'older',title:'Old',authors:members.map(p=>({personId:p.id,name:p.id[0]+'. Li'}))}];
  const {form,names}=await newPaper(null,{members,papers});
  const paste=form.querySelector('textarea'),add=findButton(form,'批量添加');
  paste.value='A. Li';await add.emit('click');
  paste.value='B. Li, D. Li, E. Li';await add.emit('click');
  assert.ok(findButton(form,'确认关联 3 位成员'));
  await findButton(form,'关联 Bo Li · 博士研究生（PHD）').emit('click');
  await chooseExternalAuthor(form,1);
  assert.ok(findButton(form,'确认关联 2 位成员'));
  await findButton(form.querySelectorAll('[class=repeat-row]')[2],'移除').emit('click');
  await findButton(form,'确认关联 1 位成员').emit('click');
  assert.deepEqual(names(),['A. Li','B. Li','E. Li']);
  assert.deepEqual(form.querySelectorAll('[name=personId]').map(n=>n.value),['','','Eve']);
});

test('批量添加先验证整批，错误保留输入，修正后可重试，原候选在修改后失效',async()=>{
  const {app,form,field,names}=await newPaper();
  const paste=form.querySelector('textarea'),add=findButton(form,'批量添加');
  field('name').value='First';
  for(const value of [',， \n', 'Second, "Doe, Jane', 'Second, '+ '陈'.repeat(501),Array(100).fill('Second').join(',')]) {
    paste.value=value;await paste.emit('input');await add.emit('click');
    assert.deepEqual(names(),['First']);assert.equal(paste.value,value);
    assert.equal(paste.attrs['aria-invalid'],'true');assert.ok(form.querySelector('[id=author-paste-error]').textContent);
  }
  paste.value='Jane Doe, "O""Brien, Alex"';await paste.emit('input');await add.emit('click');
  assert.equal(paste.attrs['aria-invalid'],undefined);
  assert.deepEqual(names(),['First','Jane Doe','O"Brien, Alex']);
  assert.equal(form.querySelectorAll('[name=personId]')[1].value,'member');
  const second=form.querySelectorAll('[name=name]')[1];
  second.value='Guest';await second.emit('input');
  assert.equal(form.querySelectorAll('[name=personId]')[1].value,'');
  assert.equal(findButton(form,'确认关联 1 位成员'),undefined);
  assert.equal(writes(app).length,0);
});

test('关联成员展开后才可搜索，支持英文名和历史署名，回车不保存，改选不改署名',async()=>{
  const members=[{id:'a',givenName:'Yi',familyName:'Chen',englishName:'Anna'},{id:'b',givenName:'Jane',familyName:'Doe'}];
  const papers=[{id:'old',title:'Older',authors:[{name:'A. Lee',personId:'a'}]}];
  const {app,form,field,names}=await newPaper(null,{members,papers});
  await findButton(form,'添加作者').emit('click');
  const [one,two]=form.querySelectorAll('[name=personId]');
  assert.equal(field('memberSearch'),undefined);
  assert.equal(one.getAttribute('aria-expanded'),'false');
  await one.emit('click');
  const search=field('memberSearch');
  assert.equal(one.getAttribute('aria-expanded'),'true');
  assert.equal(form.querySelector('[id='+one.attrs['aria-controls']+']').contains(search),true);
  assert.equal(memberOptions(form).length,3);
  for(const term of ['ann','a.le','cHe']) {
    search.value=term;await search.emit('input');
    assert.equal(memberOptions(form).length,1);
    assert.match(memberOptions(form)[0].textContent,/Anna Yi Chen/);
    assert.equal(two.getAttribute('aria-expanded'),'false');
    assert.equal(one.value,'');assert.deepEqual(names(),['','']);
  }
  let prevented=false;
  await search.emit('keydown',{key:'Enter',preventDefault:()=>{prevented=true;}});
  assert.equal(prevented,true);
  await memberOptions(form)[0].emit('click');
  assert.equal(one.value,'a');assert.equal(field('memberSearch'),undefined);
  assert.equal(one.attrs['data-linked'],'true');assert.match(one.attrs['aria-label'],/已关联/);
  assert.deepEqual(names(),['Yi Chen','']);
  field('name').value='My signature';await field('name').emit('input');
  await one.emit('click');
  assert.equal(memberOptions(form)[1].attrs['aria-pressed'],'true');
  const next=field('memberSearch');
  assert.equal(next.value,'');
  next.value='doe';await next.emit('input');
  assert.equal(one.value,'a');assert.equal(memberOptions(form).length,1);
  await memberOptions(form)[0].emit('click');
  assert.equal(one.value,'b');assert.equal(two.value,'');
  assert.deepEqual(names(),['My signature','']);assert.equal(writes(app).length,0);
  await chooseExternalAuthor(form,0);
  assert.equal(one.value,'');assert.equal(field('name').value,'My signature');
  assert.equal(one.attrs['data-linked'],'false');assert.match(one.attrs['aria-label'],/外部作者/);
});

test('成员筛选无结果时保留原关联，Esc、点击外部、切换作者或离开编辑页均能收起',async()=>{
  const row={data:{id:'p',title:'Paper',authors:[{name:'J. Doe',personId:'member'},{name:'Guest'}],
    year:2025,tags:[],type:'journal'},version:1};
  const {app,form,field,names}=await newPaper(row);
  const [one,two]=form.querySelectorAll('[name=personId]');
  await one.emit('click');
  const search=field('memberSearch');
  search.value='nobody';
  let stopped=false;
  await search.emit('input',{stopPropagation:()=>{stopped=true;}});
  assert.ok(stopped);assert.match(form.textContent,/未找到匹配的成员/);
  assert.equal(memberOptions(form).length,0);
  await app.state().memberPicker.box.emit('keydown',{target:search,key:'Escape'});
  assert.equal(field('memberSearch'),undefined);assert.equal(one.value,'member');
  await one.emit('click');await two.emit('click');
  assert.equal(one.attrs['aria-expanded'],'false');assert.equal(two.attrs['aria-expanded'],'true');
  assert.equal(form.querySelectorAll('[name=memberSearch]').length,1);
  app.events.pointerdown({target:field('name')});
  assert.equal(field('memberSearch'),undefined);
  assert.deepEqual(names(),['J. Doe','Guest']);assert.equal(app.state().dirty,false);
  await one.emit('click');await app.context.navigate('dashboard');
  assert.equal(app.state().memberPicker,null);assert.equal(writes(app).length,0);
});

test('PDF 识别延迟返回不会覆盖批量添加的作者及自动关联',async()=>{
  const {app,form,names}=await newPaper();
  const pending=deferred();
  app.context.readPaperPdf=()=>pending.promise;
  await choose(form,paperFile('late.pdf'));
  form.querySelector('textarea').value='Jane Doe, Second';
  await findButton(form,'批量添加').emit('click');
  pending.resolve({title:'Article',authors:['Wrong']});await settle();
  assert.deepEqual(names(),['Jane Doe','Second']);
  await form.emit('submit');
  assert.deepEqual(JSON.parse(writes(app)[0].options.body.get('payload')).data.authors,[
    {name:'Jane Doe',personId:'member'},{name:'Second',personId:null}]);
});

test('选文件后按标题和来源提醒，排除自身，修改及取消后不残留过期提醒',async()=>{
  const papers=[{id:'p1',title:'Prior Study',sourceUrl:'https://doi.org/10.1234/EXAMPLE',pdfPath:'/assets/papers/2025/demo.pdf'},
    {id:'p2',title:'Preprint',sourceUrl:'https://arxiv.org/pdf/2305.12345v1.pdf'}];
  const {app,form,field}=await newPaper(null,{papers});
  app.context.readPaperPdf=async()=>({title:'prior  STUDY',authors:['Jane Doe']});
  await choose(form,paperFile('different.pdf'));await settle();
  assert.match(form.textContent,/标题相同.*Prior Study/);
  assert.equal(form.querySelector('a').getAttribute('href'),'/api/v1/admin/media/publications/p1');
  field('title').value='New';await field('title').emit('input');assert.doesNotMatch(form.textContent,/可能重复/);
  field('sourceUrl').value='https://dx.doi.org/10.1234/example?source=x';await field('sourceUrl').emit('input');
  assert.match(form.textContent,/来源编号相同.*Prior Study/);
  field('sourceUrl').value='https://arxiv.org/abs/2305.12345v3';await field('sourceUrl').emit('input');
  assert.match(form.textContent,/来源编号相同.*Preprint/);
  await findButton(form,'取消选择').emit('click');assert.doesNotMatch(form.textContent,/可能重复/);
  assert.equal(writes(app).length,0);
  await app.context.openEditor('publications',{data:{...papers[0],authors:[{name:'Outside Name'}]},version:1});
  const edit=app.nodes.workspace.querySelector('form');
  await choose(edit,paperFile('revision.pdf'));await settle();
  assert.doesNotMatch(edit.textContent,/可能重复/);
});

test('服务端重复警告可返回修改，仅明确确认后重交一次，不沿用到其他文件',async()=>{
  const {app,form,field}=await newPaper(null,{onSave:body=>body.has('confirmDuplicate')?
    reply({code:'media_busy',detail:'请稍后重试'},409):reply({code:'pdf_duplicate',detail:'PDF 内容相同。已有论文《Old》。'},409)});
  const file=paperFile('revision.pdf');
  app.context.readPaperPdf=async()=>({title:'New',authors:['Test Name']});
  await choose(form,file);await settle();await form.emit('submit');
  assert.match(app.nodes.message.textContent,/可能重复上传.*Old/);
  await findButton(app.nodes.message,'返回修改').emit('click');
  assert.equal(writes(app).length,1);assert.equal(field('title').value,'New');
  await form.emit('submit');
  await findButton(app.nodes.message,'确认继续保存').emit('click');await settle();
  assert.equal(writes(app).length,3);assert.equal(writes(app)[2].options.body.get('file'),file);
  assert.match(app.nodes.toast.textContent,/请稍后重试/);
  assert.ok(!app.nodes.message.open);
  await app.nodes.toast.querySelector('[aria-label=关闭提示]').emit('click');
  await choose(form,paperFile('other.pdf'));await settle();await form.emit('submit');
  assert.deepEqual(writes(app).map(call=>call.options.body.get('confirmDuplicate')),[undefined,undefined,'true',undefined]);
});

test('文档属性补全期刊、作者和来源，忽略工具占位符、创建日期及正文中的年份',async()=>{
  const {context:c}=harness();await settle();
  const xmp={'dc:title':'A Study of Data','dc:creator':['Léa Martin','李明'],'prism:doi':'10.1234/demo'};
  const hints=c.paperHints({metadata:{get:key=>xmp[key]},info:{Author:'anonymous',Title:'untitled',
    Subject:'Journal of Sample Research, Vol. 7, No. 2, 2023',CreationDate:'D:20000101'}});
  assert.equal(hints.title,xmp['dc:title']);assert.deepEqual([...hints.authors],xmp['dc:creator']);
  assert.equal(hints.type,'journal');assert.equal(hints.year,'2023');
  assert.equal(hints.venueName,'Journal of Sample Research');assert.equal(hints.sourceUrl,'https://doi.org/10.1234/demo');
  const plain=c.paperHints({info:{Title:'Untitled',CreationDate:'D:20240101'}},c.pdfLines([
    block('An Evaluation from 2020',700,20),block('Jane Doe and 李明',660,14),block('Abstract',610),
    block('We study data since 2018.',590)]));
  assert.deepEqual([...plain.authors],['Jane Doe','李明']);assert.equal(plain.year,'');
});

test('首页可跨行读取出版信息，单位和地址不作署名，预印本编号不作发表日期',async()=>{
  const {context:c}=harness();await settle();
  const header=[block('Learning from Examples',715,21),block('Elena Wu, Example University; Sam Kim, Sample Institute',680,14),
    block('San Jose, USA',655),block('Abstract',600)];
  const conference=c.paperHints({},c.pdfLines([...header,block('An Example. In Proceedings of the',80),
    block('2024 ACM Workshop on Learning',65),block("(AWL ’24), May 29, 2024",50)]));
  assert.deepEqual([...conference.authors],['Elena Wu','Sam Kim']);
  assert.equal(conference.venueName,'ACM Workshop on Learning');assert.equal(conference.shortName,'AWL');
  assert.equal(conference.type,'workshop');assert.equal(conference.year,'2024');
  const preprint=c.paperHints({},c.pdfLines([...header,block('We consider the conference held in 2018.',500),
    block('arXiv:2305.12345v2 [cs.CR] 15 May 2023',45)]));
  assert.equal(preprint.sourceUrl,'https://arxiv.org/abs/2305.12345v2');
  assert.equal(preprint.year,'');assert.equal(preprint.venueName,'');
});

test('快速换 PDF 只采用最后一次结果，保护读取期间的人工修改，撤销选择只清除自动值',async()=>{
  const {app,form,field,names,save}=await newPaper();
  const a=deferred(),b=deferred(),signals=[];
  app.context.readPaperPdf=(file,signal)=>{signals.push(signal);return file.name==='a.pdf'?a.promise:b.promise;};
  const originalYear=field('year').value;
  await choose(form,paperFile('a.pdf'));assert.equal(save.disabled,true);
  await form.emit('submit');assert.equal(writes(app).length,0);
  await choose(form,paperFile('b.pdf'));assert.equal(signals[0].aborted,true);
  field('title').value='Manual';await field('title').emit('input');
  field('pdfName').value='KeepName';await field('pdfName').emit('input');
  a.resolve({title:'A',year:'2023',authors:['Old Author']});await settle();
  assert.equal(save.disabled,true);assert.deepEqual(names(),['']);
  b.resolve({title:'B',year:'2025',authors:['New Author'],shortName:'XX',type:'journal'});await settle();
  assert.equal(save.disabled,false);assert.equal(field('title').value,'Manual');
  assert.equal(field('pdfName').value,'KeepName');assert.equal(field('year').value,'2025');
  assert.deepEqual(names(),['New Author']);
  field('shortName').value='Correct';await field('shortName').emit('input');
  await findButton(form,'取消选择').emit('click');
  assert.equal(field('title').value,'Manual');assert.equal(field('shortName').value,'Correct');
  assert.equal(field('year').value,originalYear);assert.equal(field('type').value,'conference');
  assert.deepEqual(names(),['']);assert.equal(writes(app).length,0);
});

test('替换已有论文只补空白，绝不替换已关联作者和原有出版信息',async()=>{
  const row={version:3,data:{id:'r1',title:'Saved',year:2021,type:'journal',venueName:'Saved Journal',tags:[],
    authors:[{name:'J. Doe',personId:'member'}],pdfPath:'/assets/papers/2021/old.pdf'}};
  const {app,form,field,names}=await newPaper(row);
  app.context.readPaperPdf=async()=>({title:'New Title',year:'2026',authors:['Other Name'],type:'conference',
    venueName:'Another Conference',sourceUrl:'https://doi.org/10.1234/example'});
  await choose(form,paperFile('revision.pdf'));await settle();
  assert.equal(field('title').value,'Saved');assert.equal(Number(field('year').value),2021);
  assert.equal(field('type').value,'journal');assert.equal(field('venueName').value,'Saved Journal');
  assert.deepEqual(names(),['J. Doe']);assert.equal(field('personId').value,'member');
  assert.equal(field('sourceUrl').value,'https://doi.org/10.1234/example');
  await form.emit('submit');
  const body=JSON.parse(writes(app)[0].options.body.get('payload'));
  assert.equal(body.version,3);assert.deepEqual(body.data.authors,row.data.authors);
});

test('跳过识别、读取失败、空白 PDF 及退出登录均不会提交或回填迟到结果',async()=>{
  const {app,form,field,save}=await newPaper();
  const pending=deferred();
  app.context.readPaperPdf=()=>pending.promise;
  await choose(form,paperFile('skip.pdf'));
  await findButton(form,'跳过识别').emit('click');assert.equal(save.disabled,false);
  pending.resolve({title:'Skipped'});await settle();assert.equal(field('title').value,'');
  app.context.readPaperPdf=async()=>{throw new Error('internal detail');};
  await choose(form,paperFile('bad.pdf'));await settle();
  assert.match(form.textContent,/手动填写/);assert.doesNotMatch(form.textContent,/internal detail/);
  app.context.readPaperPdf=async()=>({});
  await choose(form,paperFile('blank.pdf'));await settle();assert.match(form.textContent,/扫描件/);
  const last=deferred();
  app.context.readPaperPdf=()=>last.promise;
  await choose(form,paperFile('late.pdf'));
  const job=app.state().pdfRead;
  app.context.showLogin();last.resolve({title:'Late'});await settle();
  assert.equal(job.signal.aborted,true);assert.equal(field('title').value,'');
  assert.equal(app.nodes.workspace.textContent,'');assert.equal(writes(app).length,0);
});

test('拖放 PDF 时限到达即释放读取任务，保留人工署名与已选择的文件',async()=>{
  const {app,form,field,save}=await newPaper();
  const file=paperFile('slow.pdf'),slow=deferred();
  let timeout,destroyed=0;
  app.context.setTimeout=(fn,ms)=>{if(ms===15000) timeout=fn;return 1;};
  app.context.loadPdfReader=async()=>({getDocument:()=>({promise:slow.promise,destroy:async()=>{destroyed++;}})});
  const zone=form.querySelectorAll('label').find(n=>n.getAttribute('class')==='dropzone');
  await zone.emit('drop',{dataTransfer:{files:[file]}});await settle();
  assert.equal(save.disabled,true);
  field('name').value='Manual Author';await field('name').emit('input');
  timeout();assert.equal(destroyed,1);assert.equal(save.disabled,false);assert.match(form.textContent,/读取超时/);
  slow.resolve({getMetadata:async()=>({info:{Author:'Another Author',Title:'Too Late'}})});
  await settle();
  assert.equal(destroyed,1);assert.equal(field('title').value,'');assert.equal(field('name').value,'Manual Author');
  assert.equal(writes(app).length,0);
  field('title').value='Typed Title';await form.emit('submit');
  assert.equal(writes(app)[0].options.body.get('file'),file);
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
  assert.match(app.nodes.toast.textContent,/超过 10 MiB/);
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
  assert.match(app.nodes.toast.textContent,/响应异常/);
  assert.ok(!app.nodes.message.open);
  assert.equal(app.state().dirty,true);
  assert.equal(form.querySelector('[name=title]').value,'New');
  await app.context.openEditor('publications',row,{id:'012345',name:'from.pdf',size:100});
  assert.equal(app.nodes.toast.hidden,true);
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
  assert.match(app.nodes.toast.textContent,/一个文件/);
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
    type:'conference',venueName:'Example',venueShortName:'EX',tags:[],authors:[{name:i<2?'Member':'Other'}],pdfPath:i%2?null:'/assets/p.pdf'}}));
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
  const record = {data: {id: 'synthetic-person', name: 'Synthetic Name', familyName: 'Name', givenName: 'Synthetic', englishName:null, bioMarkdown: 'Original', portrait: null, role:'faculty', links: [{label: 'Keep', url: 'https://example.org/'}], publicEmail: 'person@example.org', interests: ['Privacy'], alumniSince: null, publicationIds: ['paper-1']}, version: 7};
  const portrait = '/assets/new.jpg';
  record.data.portrait=portrait;
  await app.context.openEditor('people',record);
  const form=app.nodes.workspace.querySelector('form');
  assert.equal(app.nodes.workspace.querySelectorAll('form').length,1);
  const rich=form.querySelector('[contenteditable=true]');
  app.context.renderProfileMarkdown('New **biography**',rich);
  await rich.emit('input');
  assert.equal(form.querySelector('[name=bioMarkdown]').value,'New **biography**');
  assert.equal(form.querySelector('[class=profile-preview]').querySelector('strong').textContent,'biography');
  fill(form,{englishName:'Alex'});
  assert.equal(form.querySelector('[name=alt]'),undefined);
  assert.equal(form.querySelector('[name=caption]'),undefined);
  assert.equal(form.querySelector('[name=title]'),undefined);
  assert.equal(writes(app).length,0);
  await form.emit('submit');
  assert.equal(writes(app).length,1);
  assert.match(app.nodes.notice.textContent,/已保存/);
  const plain=JSON.parse(writes(app)[0].options.body);
  const expected = {...record.data,familyName:'NAME',englishName:'Alex',role:'professor',bioMarkdown: 'New **biography**', portrait};
  delete expected.name; delete expected.publicationIds;
  assert.deepEqual(plain, {data: expected, version: 7});
  assert.equal(record.data.bioMarkdown, 'Original');
  assert.equal(record.data.portrait,portrait);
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
  const members=['alex','pat'].map(id=>({version:4,data:{id,name:id,givenName:id,familyName:'TEST',role:'phd_student',alumniSince:null,
    publicationIds:['paper'],bioMarkdown:'**'+id+'**\n\n\nUnchanged.',portrait:null,interests:['Systems']}}));
  const app=harness({hash:'#/people',session:true,override:(url,options)=>{
    if (url.endsWith('/content/people')) return reply({items:members});
    if (url.includes('/references?for=person&personId=')) return reply({people:[],publications:[],assets:[],
      portraitHistory:url.endsWith('=alex')?[{id:'a'.repeat(32),at:'2026-11-01T00:00:00Z'}]:[]});
    if (options.method==='PUT') return onSave(options,members);
  }});
  await settle();
  async function edit(index) {
    await app.nodes.workspace.querySelectorAll('button').filter(b=>b.textContent==='编辑')[index].emit('click');
    return app.nodes.workspace.querySelector('form');
  }
  return {app,edit,form:await edit(0)};
}

test('成员只选本人历史，不加载通用资产，冲突保留选择和简介，成功后沿用服务器版本',async()=>{
  let conflict=true;
  const {app,edit,form}=await profileHarness((options,members)=>{
    if (conflict) return reply({detail:'其他管理员已修改此内容',code:'version_conflict'},409);
    const {data,version}=JSON.parse(typeof options.body==='string'?options.body:options.body.get('payload'));
    members[0]={data,version:version+1};
    return reply(members[0]);
  });
  assert.equal(form.querySelector('[name=library]'),undefined);
  assert.equal(form.querySelector('[name=photoURL]'),undefined);
  assert.equal(app.calls.some(r=>r.url.includes('/content/assets')),false);
  const choice=form.querySelector('[class=portrait-choice]');
  await choice.emit('click');
  assert.equal(choice.getAttribute('aria-pressed'),'true');
  assert.equal(form.querySelector('[class=profile-preview]').querySelector('img').getAttribute('src'),
    '/api/v1/admin/media/people/alex?portraitId='+'a'.repeat(32));
  assert.equal(writes(app).length,0);
  app.context.confirm=()=>false;
  await findButton(form,'取消').emit('click');
  assert.equal(app.nodes.workspace.querySelector('form'),form);
  await form.emit('submit');
  const {url,options}=writes(app)[0];
  assert.equal(url,'/api/v1/admin/content/people/alex');
  assert.equal(options.headers['X-CSRF-Token'],'test-csrf');
  assert.equal(options.body.get('restoreId'),'a'.repeat(32));
  const {data,version}=JSON.parse(options.body.get('payload'));
  assert.equal(version,4);
  assert.equal(data.bioMarkdown,'**alex**\n\n\nUnchanged.');
  assert.equal(data.portrait,null);
  assert.equal('publicationIds' in data||'name' in data,false);
  assert.equal(app.state().dirty,true);
  assert.equal(app.nodes.workspace.querySelector('form'),form);
  assert.match(app.nodes.toast.textContent,/已修改/);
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

test('选用历史照片和新上传互斥，取消后恢复原状态',async()=>{
  const {app,form}=await profileHarness(()=>reply({detail:'模拟冲突'},409));
  await form.querySelector('[class=portrait-choice]').emit('click');
  assert.match(form.textContent,/已选历史照片/);
  await form.emit('submit');
  const first=writes(app)[0].options.body;
  assert.equal(first.get('restoreId'),'a'.repeat(32));
  assert.equal(first.has('file'),false);
  assert.equal(JSON.parse(first.get('payload')).data.portrait,null);
  const file={name:'new.jpg',size:5000};
  await choose(form,file);await form.emit('submit');
  const second=writes(app)[1].options.body;
  assert.equal(second.get('file'),file);
  assert.equal(second.has('restoreId'),false);
  await findButton(form,'取消选择').emit('click');
  assert.equal(app.state().urls.size,0);
  assert.equal(form.querySelector('[class=profile-preview]').querySelector('img').hidden,true);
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
  assert.equal(second.querySelector('[class=portrait-choice]'),undefined);
  pending.resolve('{"bioMarkdown":"Old profile"}');await read;
  assert.doesNotMatch(second.textContent,/Old profile/);
  const upload=second.querySelector('[name=profileFile]');
  upload.files=[{size:64,text:async()=>'{"people":[],"users":[]}'}];
  await upload.emit('change');
  assert.match(app.nodes.toast.textContent,/个人简介/);
  upload.files=[{size:180,text:async()=>'{"id":"other","version":80,"login":"other","portrait":{"url":"/assets/other.jpg","metadata":{}},"bioMarkdown":"**Updated**"}'}];
  await upload.emit('change');
  assert.match(second.textContent,/Updated/);
  assert.equal(writes(app).length,0);
  await second.emit('submit');
  const {data,version}=JSON.parse(writes(app)[0].options.body);
  assert.equal(data.id,'pat');
  assert.equal(data.portrait,null);
  assert.equal(version,4);
  assert.equal(data.bioMarkdown,'**Updated**');
  assert.equal('login' in data,false);
});

test('资产管理能找到只剩历史的成员，删除与恢复只操作该照片',async()=>{
  const id='a'.repeat(32), bin='b'.repeat(32);
  const person={id:'alex',name:'Alex Test',portrait:null,role:'phd_student',alumniSince:null};
  let trashed=false, prompt='';
  const app=harness({hash:'#/assets',session:true,override:(url,opts)=>{
    if(url.endsWith('/content/people?view=images')) return reply({items:trashed?[]:[{data:{...person,historyCount:1},fileSize:null}]});
    if(url.endsWith('/content/people?id=alex')) return reply({items:[{data:person,version:7}]});
    if(url.endsWith('/references?for=person&personId=alex')) return reply({people:[],assets:[],publications:[],
      portraitHistory:[{id,at:'2026-12-10T00:00:00Z'}]});
    if(url.endsWith('/content/people/alex')&&opts.method==='PUT') {
      assert.deepEqual(JSON.parse(opts.body),{version:7,data:{removePortraitId:id}});
      trashed=true;
      return reply({data:person,version:8});
    }
    if(url.includes('/trash?')) return reply({items:trashed?[{id:bin,name:'Alex Test',kind:'portraits',
      category:'images',expiresAt:'2099-01-10T00:00:00Z'}]:[],total:Number(trashed)});
    if(url.endsWith('/trash/'+bin+'/restore')&&opts.method==='POST') {
      trashed=false;
      return reply({ok:true});
    }
  }});
  await settle();
  const work=app.nodes.workspace;
  await findButton(work,'历史照片 · 1').emit('click');
  assert.match(work.textContent,/Alex Test · 历史照片/);
  assert.match(work.querySelector('img').getAttribute('src'),/people\/alex\?portraitId=a{32}$/);
  app.context.confirm=text=>{prompt=text;return false;};
  await findButton(work,'删除照片').emit('click');
  assert.match(prompt,/当前照片不变.*30 天/);
  assert.equal(writes(app).length,0);
  app.context.confirm=()=>true;
  await findButton(work,'删除照片').emit('click');
  assert.equal(trashed,true);
  assert.equal(app.calls.some(c=>c.options.method==='DELETE'),false);
  await app.context.navigate('trash');
  await findButton(work,'恢复到本人历史').emit('click');
  assert.equal(trashed,false);
  assert.match(app.nodes.notice.textContent,/当前照片不变/);
  assert.equal(app.calls.some(c=>c.url.includes('for=restore')),false);
});

test('旧版回收照片缺少成员归属时不展示恢复入口',async()=>{
  const item={id:'c'.repeat(32),name:'old.png',kind:'portraits',category:'images',recoverable:false,expiresAt:'2099-01-10T00:00:00Z'};
  const app=harness({hash:'#/trash',session:true,override:url=>url.includes('/trash?')?reply({items:[item],total:1}):undefined});
  await settle();
  assert.match(app.nodes.workspace.textContent,/缺少原成员信息/);
  assert.doesNotMatch(app.nodes.workspace.textContent,/恢复到本人历史/);
});

test('资产页仅按当前标签请求文件，进入编辑才取完整记录，慢响应不覆盖新标签',async()=>{
  const late=deferred();
  const paper={id:'p',title:'Paper title',pdfPath:'/assets/papers/2026/p.pdf'};
  const app=harness({session:true,hash:'#/assets',override:url=>{
    if(url.endsWith('?view=other')) return late.promise;
    if(url.endsWith('?view=papers')) return reply({items:[{data:paper,fileSize:500}]});
    if(url.endsWith('/publications?id=p')) return reply({items:[{version:1,data:{...paper,authors:[],year:2026,tags:[],venueName:null,venueShortName:null}}]});
  }});
  await settle();
  const queries=()=>app.calls.filter(c=>c.url.includes('/content/')).map(c=>c.url.split('/content/')[1]);
  assert.deepEqual(queries().sort(),['assets?view=images','people?view=images']);
  const slow=findButton(app.nodes.workspace,'其他').emit('click');
  await findButton(app.nodes.workspace,'论文 PDF').emit('click');
  late.resolve(reply({items:[]}));await slow;
  assert.match(app.nodes.workspace.textContent,/Paper title/);
  assert.equal(queries().at(-1),'publications?view=papers');
  await findButton(app.nodes.workspace,'编辑论文').emit('click');
  assert.equal(queries().at(-1),'publications?id=p');
  assert.ok(app.calls.some(c=>c.url.endsWith('references?for=publication')));
  assert.equal(app.nodes.workspace.querySelector('[name=title]').value,'Paper title');
});

test('回收站按类别、名称和时间查询，查看快照并明确确认冲突后才恢复',async()=>{
  const row={id:'x1',kind:'publications',category:'publications',name:'Title',deletedBy:'Admin A',
    expiresAt:new Date(Date.now()+86400000).toISOString(),deletedAt:new Date().toISOString()};
  const restores=[];
  const app=harness({session:true,hash:'#/trash',override:(url,opts)=>{
    if(url.endsWith('/trash?id=x1')) return reply({items:[{...row,relatedPapers:[],data:{
      title:'Title',authors:[{name:'Alex'}],year:2026,tags:[],venueName:null,venueShortName:null,type:'conference'}}]});
    if(url.includes('/trash?')) return reply({items:restores.length>1?[]:[row],total:restores.length>1?0:1});
    if(url.endsWith('/trash/x1/restore')) {
      assert.equal(opts.headers['X-CSRF-Token'],'test-csrf');
      restores.push(JSON.parse(opts.body));
      return restores.length===1?reply({code:'pdf_name_taken',suggestion:'Title_1.pdf',detail:'重名'},409):reply({ok:true});
    }
  }});
  await settle();
  const work=app.nodes.workspace;
  assert.match(work.textContent,/Admin A/);
  assert.match(work.textContent,/剩 1 天/);
  assert.doesNotMatch(work.textContent,/永久删除/);
  await findButton(work,'论文').emit('click');
  work.querySelector('[name=q]').value='Title';
  work.querySelector('[name=order]').value='asc';
  await findButton(work,'查询').emit('click');
  assert.match(app.calls.at(-1).url,/order=asc&category=publications&q=Title/);
  await findButton(work,'查看').emit('click');
  assert.ok(app.nodes.message.open);
  assert.equal(restores.length,0);
  await findButton(app.nodes.message,'恢复').emit('click');
  assert.match(app.nodes.message.textContent,/Title_1\.pdf/);
  assert.deepEqual(restores,[{}]);
  await findButton(app.nodes.message,'使用建议名称').emit('click');
  assert.deepEqual(restores,[{},{pdfName:'Title_1.pdf'}]);
  assert.match(work.textContent,/暂无符合条件/);
});

test('删除成员显示论文及照片数，恢复关联冲突时须明确确认跳过',async()=>{
  const row={data:{id:'alex',name:'Alex',role:'professor',alumniSince:null,portrait:'/assets/p.webp',publicationIds:['p1','p2']},version:7};
  let prompt='',moved=false;
  const app=harness({session:true,hash:'#/people',override:(url,opts)=>{
    if(url.endsWith('/content/people')) return reply({items:moved?[]:[row]});
    if(url.endsWith('/people/alex?version=7')&&opts.method==='DELETE') {moved=true; return reply({ok:true});}
    if(url.includes('/trash?')) return reply({items:[{id:'t1',kind:'people',name:'Alex',expiresAt:'2099-01-01'}],total:1});
    if(url.endsWith('/t1/restore')) return JSON.parse(opts.body).confirm?reply({ok:true}):
      reply({code:'restore_authors_changed',detail:'署名已改变'},409);
  }});
  await settle();
  app.context.confirm=text=>{prompt=text;return false;};
  await findButton(app.nodes.workspace,'删除').emit('click');
  assert.match(prompt,/Alex.*\n.*2 篇.*1 张/);assert.equal(moved,false);
  app.context.confirm=()=>true;
  await findButton(app.nodes.workspace,'删除').emit('click');assert.equal(moved,true);
  await app.context.navigate('trash');
  await findButton(app.nodes.workspace,'恢复').emit('click');
  assert.match(app.nodes.message.textContent,/署名已改变/);
  await findButton(app.nodes.message,'跳过冲突并恢复').emit('click');
  assert.deepEqual(app.calls.filter(c=>c.url.endsWith('/restore')).map(c=>JSON.parse(c.options.body)),[{}, {confirm:true}]);
});

test('论文标签支持回车、去重、移除、建议和保存，类型使用英文',async()=>{
  let result;
  const row={data:{id:'test',title:'Test',authors:[{name:'Signature'}],type:'workshop',
    year:2026,venueName:'Annual Meeting',venueShortName:'AM',tags:['Existing']},version:3};
  const {form,field}=await newPaper(row,{papers:[{id:'one',title:'One',tags:['Vision','VISION','ML']}],
    onSave:body=>{result=JSON.parse(body);return reply({data:result.data,version:4});}});
  assert.match(form.textContent,/ConferenceJournalWorkshop/);
  assert.deepEqual(form.querySelector('datalist').querySelectorAll('option').map(o=>o.attrs.value),['Vision','ML']);
  const tag=field('tag');
  for(const text of [' Privacy ','PRIVACY','   ','ML']) {
    tag.value=text;await tag.emit('keydown',{key:'Enter'});
  }
  await findButton(form,'Existing  ×').emit('click');
  await form.emit('submit');
  assert.deepEqual(result.data.tags,['Privacy','ML']);
  assert.equal(result.data.type,'workshop');
  assert.equal(result.data.venueName,'Annual Meeting');
  assert.equal(result.data.venueShortName,'AM');
  assert.ok(!('venue' in result.data));
});

test('论文管理按标签文本部分搜索、按下拉选项精确匹配',async()=>{
  const items=['Security','Cybersecurity','SECURITY'].map((tag,i)=>({data:{id:'p'+i,title:'Test'+i,
    authors:[{name:'Signature'}],year:2026,type:'journal',venueName:null,venueShortName:null,tags:[tag]},version:1}));
  const app=harness({session:true,hash:'#/publications',override:url=>url.endsWith('/content/publications')?reply({items}):undefined});
  await settle();
  const view=app.nodes.workspace;
  fill(view,{search:'ECUr'});await view.querySelector('[name=search]').emit('input');
  assert.equal(view.querySelectorAll('tr').length,4);
  fill(view,{tag:'security'});await view.querySelector('[name=tag]').emit('change');
  assert.equal(view.querySelectorAll('tr').length,3);
  assert.match(view.textContent,/Test0.*Test2/);assert.doesNotMatch(view.textContent,/Test1/);
});

test('到期提示使用服务器剩余秒数，轮询不会恢复为完整有效期',async()=>{
  const app=harness({session:true,override:url=>{
    if(url.endsWith('/auth/session')) return reply({...identity,expiresIn:15});
    if(url.endsWith('/admin/users')) {
      const response=reply({items:[]}),read=response.headers.get;
      response.headers.get=key=>key==='X-Session-Expires-In'?'1777':read(key);
      return response;
    }
  }});
  await settle();
  const timers=[];
  app.context.setTimeout=(fn,ms)=>{timers.push({fn,ms});return timers.length;};
  await app.context.api('admin/users');
  assert.equal(timers.length,3);
  assert.ok(Math.abs(timers[0].ms-1477000)<50&&Math.abs(timers[1].ms-1777000)<50);
  assert.equal(timers[2].ms,60000);
  assert.equal(app.nodes.expiry.hidden,true);
  await app.context.checkSession();
  assert.equal(app.nodes.expiry.hidden,false);
  assert.equal(app.nodes['expiry-time'].textContent,'0:15');
  assert.ok(Math.abs(timers.at(-2).ms-15000)<50);
  timers.at(-2).fn();
  assert.equal(app.state().user,null);
  assert.equal(app.nodes['login-page'].hidden,false);
});

test('使用服务器时间校准月份上限，粘贴或文本控件出错时保留输入',async()=>{
  const app=harness({session:true,override:url=>{
    if(url.endsWith('/auth/session')) {
      const response=reply(identity),read=response.headers.get;
      response.headers.get=key=>key==='X-Lab-Time'?String(Date.parse('2025-01-31T16:00:00Z')):read(key);
      return response;
    }
  }});
  await settle();await app.context.openEditor('people');
  const form=app.nodes.workspace.querySelector('form'), month=form.querySelector('[name=alumniSince]');
  fill(form,{familyName:'Test',givenName:'Alex',role:'phd_student'});
  assert.equal(month.max,'2025-02');
  month.type='month';
  for (const text of ['2025-03','2025-13']) {
    await month.emit('paste',{clipboardData:{getData:()=>text}});
    assert.equal(month.value,text);
    assert.ok(month.validationMessage);
    await form.emit('submit');assert.equal(writes(app).length,0);
  }
  assert.equal(month.type,'text');
  month.value='2025-03';await month.emit('input');
  assert.equal(month.validationMessage,'毕业／离组年月不能晚于当前月份');
  month.value='2025-02';await month.emit('change');assert.equal(month.validationMessage,'');
});

test('SQLite11 升级后的管理列表、表单、资产和账号与真实 API 双向核对',async()=>{
  const capture=require('./sqlite11_bridge.cjs');
  let pages=capture();
  const edits={};
  const app=harness({session:true,override:(url,opts)=>{
    if(opts.method==='PUT') {
      edits[url.split('/content/')[1]]=JSON.parse(opts.body);
      pages=capture(edits);
    }
    if(Object.hasOwn(pages,url)) return reply(pages[url]);
  }});
  await settle();
  const work=app.nodes.workspace;
  await app.context.navigate('people');
  fill(work,{search:'ben chon kit lao'});
  await work.querySelector('[name=search]').emit('input');
  assert.equal(work.querySelectorAll('tr').length,2);
  assert.match(work.textContent,/博士研究生（PHD）/);
  await findButton(work,'编辑').emit('click');
  let form=work.querySelector('form');
  assert.equal(form.querySelector('[name=url]').value,'/assets/paper.pdf');
  assert.match(form.textContent,/Synthetic research/);
  fill(form,{familyName:'lAu',englishName:'Evan',alumniSince:'2024-05'});
  await form.emit('submit');
  assert.equal(pages['/api/people/m0'].person.name,'Chon Kit LAU');
  assert.equal(pages['/api/people/m0'].person.englishName,'Evan');
  assert.equal(pages['/api/people/m0'].person.status,'alumni');
  assert.equal(pages['/api/people/m0'].person.portrait,'/assets/person.png');
  assert.equal(pages['/api/v1/admin/content/people/m0'].version,2);
  await app.context.navigate('publications');
  assert.match(work.textContent,/Workshop.*AI.*Systems/);
  await findButton(work,'编辑').emit('click');
  form=work.querySelector('form');
  fill(form,{venueName:'Changed Venue',tag:'Privacy'});
  await form.querySelector('[name=tag]').emit('keydown',{key:'Enter'});
  await form.emit('submit');
  const [paper]=pages['/api/publications'];
  assert.equal(paper.venueName,'Changed Venue');
  assert.deepEqual(paper.tags,['AI','Systems','Privacy']);
  assert.deepEqual(paper.authors,[{personId:'m0',name:'C. Lao'},{personId:null,name:'External'}]);
  assert.equal(pages['/api/v1/admin/content/publications/paper'].version,3);
  await app.context.navigate('assets');
  assert.match(work.textContent,/Lab photo/);
  assert.match(work.textContent,/Chon Kit LAU/);
  await app.context.navigate('users');
  assert.match(work.textContent,/Synthetic/);
  assert.doesNotMatch(work.textContent,/undefined|\[object Object\]/);
});

test('SQLite11 批量署名拖动后保存，官网按新顺序显示原署名及对应的成员关联',async()=>{
  const capture=require('./sqlite11_bridge.cjs');
  let pages=capture();
  const app=harness({session:true,hash:'#/publications',override:(url,opts)=>{
    if(opts.method==='PUT') pages=capture({'publications/paper':JSON.parse(opts.body)});
    if(Object.hasOwn(pages,url)) return reply(pages[url]);
  }});
  await settle();
  await findButton(app.nodes.workspace,'编辑').emit('click');
  const form=app.nodes.workspace.querySelector('form');
  await findButton(form,'移除').emit('click');
  await findButton(form,'移除').emit('click');
  const names=['Nora Sinong Lu','Chon Kit Lao','Outside One','Outside Two','Outside Three','Outside Four'];
  form.querySelector('textarea').value=names.join(', ');
  await findButton(form,'批量添加').emit('click');
  assert.deepEqual(form.querySelectorAll('[name=personId]').map(n=>n.value),['m1','m0','','','','']);
  assert.doesNotMatch(form.textContent,/确认关联/);
  const drag=await startAuthorDrag(form,0);
  await drag.send('pointermove',700);await drag.send('pointerup',700);
  await form.emit('submit');
  const [paper]=pages['/api/publications'];
  const expected=names.map((name,i)=>({name,personId:['m1','m0'][i]??null}));
  assert.deepEqual(paper.authors,[...expected.slice(1),expected[0]]);
  for(const id of ['m0','m1']) assert.deepEqual(pages['/api/people/'+id].publications.map(p=>p.id),['paper']);
});

test('SQLite11 管理列表阻止用旧记录编辑，图片表单只提交受支持的说明字段',async()=>{
  const app=harness({session:true,override:url=>url.includes('/content/')?
    reply({items:[{version:1,data:{id:'legacy',title:'Old data'}}]}):undefined});
  await settle();
  for(const key of ['people','publications','assets']) await assert.rejects(app.context.records(key),/SQLite11/);
  const metadata=app.context.metadataFields({mimeType:'image/png',caption:' Photo ',credit:'old',displayName:'old'},true);
  assert.deepEqual({...metadata.read()},{mimeType:'image/png',caption:'Photo'});
});

test('轮询发现账号版本已变时清空旧工作区，即使用户 ID 和 CSRF 仍相同',async()=>{
  let version=1;
  const app=harness({session:true,override:url=>url.endsWith('/auth/session')?
    reply({...identity,user:{...identity.user,version}}):undefined});
  await settle();
  assert.equal(app.state().user.version,1);
  version=2;
  await app.context.checkSession();
  assert.equal(app.state().user,null);
  assert.equal(app.state().csrf,'');
  assert.equal(app.nodes.workspace.textContent,'');
  assert.equal(app.nodes['login-page'].hidden,false);
});

const refPaper=(id,names,version=1)=>({id,label:'Paper '+id,year:2025,version,
  slots:names.map((name,index)=>({name,index,ambiguous:false,proof:id+'-'+index+'-'+version}))});
async function newMember(papers,write) {
  const app=harness({session:true,override:(url,options)=>{
    if(url.endsWith('/references?for=person-match')) return reply({people:[],assets:[],publications:structuredClone(papers)});
    if(options.method==='POST') return write(options);
  }});
  await settle();await app.context.openEditor('people');
  const form=app.nodes.workspace.querySelector('form');
  fill(form,{familyName:'Lao',givenName:'Chon Kit',englishName:'Ben',role:'phd_student'});
  await form.querySelector('[name=givenName]').emit('input');
  return {app,form,checks:()=>form.querySelectorAll('[name=paperLink]')};
}
test('新增成员预选唯一完整姓名，简写、重名及同文重复留给人工，取消全部仅保存成员',async()=>{
  const papers=[refPaper('a',['Chon Kit Lao']),refPaper('b',['Ben Chon Kit LAO']),refPaper('c',['C. K. Lao']),
    refPaper('d',['Chon Kit Lao','Ben Lao']),refPaper('e',['LAO']),refPaper('f',['CHON KIT LAO'])];
  papers.at(-1).slots[0].ambiguous=true;
  const {app,form,checks}=await newMember(papers,()=>reply({version:1,data:{id:'saved'}},201));
  assert.deepEqual(checks().map(c=>c.checked),[true,true,false,false,false,false]);
  for(const check of checks().slice(0,2)) {check.checked=false;await check.emit('change');}
  await form.querySelector('[name=familyName]').emit('change');
  assert.equal(checks().some(c=>c.checked),false);
  await form.emit('submit');
  const data=JSON.parse(writes(app)[0].options.body);
  assert.equal(data.data.familyName,'LAO');
  assert.ok(!data.paperLinks&&!data.data.publicationIds);
});
test('多篇及再次冲突保留照片和主动取消项，允许复核移位，排除全部可仅保存成员',async()=>{
  const papers=['a','b','c','d','e'].map(id=>refPaper(id,['Chon Kit Lao']));
  const file={name:'a.png',size:350}, sent=[];
  const {app,form,checks}=await newMember(papers,options=>{
    const body=JSON.parse(options.body.get('payload'));
    sent.push(body);
    if(sent.length===1) {
      papers.splice(0,3,refPaper('b',[],2),refPaper('c',['Other','Chon Kit Lao'],2));
      return reply({code:'paper_link_conflict',fields:[['paperLinks',0,'missing'],['paperLinks',1,'occupied'],['paperLinks',2,'changed']]},409);
    }
    if(sent.length===2) {
      papers.length=0;
      return reply({code:'paper_link_conflict',fields:[['paperLinks',0,'missing'],['paperLinks',1,'missing']]},409);
    }
    return reply({version:1,data:{id:'saved'}},201);
  });
  checks()[4].checked=false;await checks()[4].emit('change');
  await choose(form,file);await form.emit('submit');
  assert.equal(sent.length,1);
  assert.equal(app.nodes.workspace.querySelector('form'),form);
  assert.equal(form.querySelector('[name=givenName]').value,'Chon Kit');
  assert.ok(findButton(form,'保存成员并关联 1 篇'));
  assert.equal(form.querySelectorAll('[name=excludedPaper]').filter(n=>n.disabled).length,3);
  assert.match(form.textContent,/已关联其他成员/);assert.match(form.textContent,/论文已删除/);
  assert.match(form.textContent,/第 2 位 · Chon Kit Lao/);
  assert.deepEqual(checks().map(c=>c.checked),[false,true,false]);
  checks()[0].checked=true;await checks()[0].emit('change');
  assert.ok(findButton(form,'保存成员并关联 2 篇'));
  await form.emit('submit');
  assert.ok(findButton(form,'仅保存成员'));
  await form.emit('submit');
  assert.deepEqual(sent.map(payload=>payload.paperLinks?.map(p=>[p.id,p.index])),
    [[['a',0],['b',0],['c',0],['d',0]],[['c',1],['d',0]],undefined]);
  assert.equal(new Set(sent.map(p=>p.data.id)).size,1);
  assert.ok(writes(app).every(call=>call.options.body.get('file')===file));
});
test('编辑冲突逐项核对，取消时保留输入，确认后保留其他人修改并使用最新版本',async()=>{
  const row={version:2,data:{id:'m',familyName:'A',givenName:'One',englishName:'Name',portrait:null,role:'professor',alumniSince:null}};
  const latest={version:3,data:{...row.data,givenName:'Remote',englishName:'Latest'}};
  const app=harness({session:true,override:(url,options)=>{
    if(url.endsWith('?id=m')) return reply({items:[latest]});
    if(options.method==='PUT') return JSON.parse(options.body).version===2?
      reply({code:'version_conflict'},409):reply({version:4,data:{id:'m'}});
  }});
  await settle();await app.context.openEditor('people',row);
  const {workspace,message}=app.nodes,form=workspace.querySelector('form');
  fill(form,{givenName:'Mine'});await form.emit('submit');
  assert.equal(message.open,true);assert.match(message.textContent,/Mine.*Remote/);
  await findButton(message,'返回修改').emit('click');
  assert.equal(form.querySelector('[name=givenName]').value,'Mine');
  await form.emit('submit');
  await findButton(message,'核对后保存').emit('click');
  assert.equal(writes(app).length,2);
  message.querySelector('[name=resolution]').value='local';
  await findButton(message,'核对后保存').emit('click');await settle();
  const result=JSON.parse(writes(app).at(-1).options.body);
  assert.equal(result.version,3);
  assert.equal(result.data.englishName,'Latest');assert.equal(result.data.givenName,'Mine');
});
test('断线后先核对稳定 ID，读取失败不重发，已写入的新增不重复提交',async()=>{
  let saved,lookups=0;
  const app=harness({session:true,override:(url,options)=>{
    if(options.method==='POST'){saved=JSON.parse(options.body).data;throw Error('offline');}
    if(url.includes('?id=')) {lookups++;return lookups===1?reply({},503):reply({items:[{data:saved,version:1}]});}
  }});
  await settle();await app.context.openEditor('people');
  const form=app.nodes.workspace.querySelector('form');
  fill(form,{givenName:'An',familyName:'Ex',role:'postdoc'});
  await form.emit('submit');assert.match(app.nodes.toast.textContent,/先查询/);
  await form.emit('submit');assert.match(app.nodes.toast.textContent,/停止重复新增/);
  assert.equal(writes(app).length,1);assert.equal(lookups,2);
});
test('后端不再发送回收站计数，限流提示和字段定位可同时保留表单',async()=>{
  const app=harness({session:true,override:url=>{
    if(url.endsWith('/dashboard')) return reply({counts:{members:1,alumni:2,publications:3,images:4},recentActions:[],warnings:[]});
    if(url.includes('/audit')) {
      const res=reply({},429),get=res.headers.get;
      res.headers.get=k=>k==='Retry-After'?'42':get(k);return res;
    }
  }});
  await settle();assert.match(app.nodes.workspace.textContent,/在组成员/);
  await assert.rejects(app.context.api('admin/audit'),/42 秒/);
  await app.context.openEditor('people');
  const form=app.nodes.workspace.querySelector('form');
  app.context.report({fields:[['data','givenName'],['data','familyName']],message:'请检查'},'检查',form);
  assert.equal(form.querySelectorAll('[aria-invalid=true]').length,2);
});
test('临期轮询不续期，主动继续才续闲置时间，绝对期限和切换账号不续期',async()=>{
  let absolute=800,remaining=250,csrf=identity.csrf;
  const app=harness({hash:'#/people',session:true,override:url=>{
    if(!url.endsWith('/session')&&!url.endsWith('/dashboard'))return;
    const poll=url.endsWith('/session');
    const res=reply(poll?{...identity,expiresIn:remaining,csrf}:{counts:{members:0,alumni:0,publications:0,images:0},recentActions:[],warnings:[]});
    const get=res.headers.get;
    res.headers.get=k=>k==='X-Session-Absolute-In'?String(absolute):!poll&&k==='X-Session-Expires-In'?'800':get(k);
    return res;
  }});
  await settle();await app.context.checkSession();
  const extend=app.nodes['continue-session'];
  assert.equal(app.nodes.expiry.hidden,false);assert.equal(extend.hidden,false);
  assert.ok(!app.calls.some(r=>r.url.endsWith('/dashboard')));
  await extend.emit('click');assert.equal(app.nodes.expiry.hidden,true);
  absolute=remaining=120;await app.context.checkSession();
  assert.equal(extend.hidden,true);assert.match(app.nodes['expiry-label'].textContent,/8 小时/);
  csrf='other';await app.context.checkSession();
  assert.equal(app.state().user,null);assert.equal(app.nodes.expiry.hidden,true);
});

test('旧接口切换期间仍能保存成员，暂不发送任何论文指令',async()=>{
  const app=harness({session:true,override:(url,options)=>{
    if(url.endsWith('?for=person-match')) return reply({code:'invalid_fields'},422);
    if(options.method==='POST') return reply({data:{id:'added'},version:1},201);
  }});
  await settle();await app.context.openEditor('people');
  const form=app.nodes.workspace.querySelector('form');
  assert.match(form.textContent,/本次仅保存成员/);
  fill(form,{familyName:'Kang',givenName:'An',role:'phd_student'});
  await form.emit('submit');
  assert.equal('paperLinks' in JSON.parse(writes(app)[0].options.body),false);
});

test('冲突刷新断网只排除冲突行，其余论文和原署名保持可提交',async()=>{
  let reads=0;
  const app=harness({session:true,override:(url,options)=>{
    if(url.endsWith('?for=person-match')) {
      if(++reads>1) throw Error('offline');
      return reply({people:[],assets:[],publications:[refPaper('first',['Alex Doe']),refPaper('second',['Alex Doe'])]});
    }
    if(options.method==='POST') return writes(app).length===1?
      reply({code:'paper_link_conflict',fields:[['paperLinks',1,'occupied']]},409):
      reply({data:{id:'ok'},version:1},201);
  }});
  await settle();await app.context.openEditor('people');
  const form=app.nodes.workspace.querySelector('form');
  fill(form,{familyName:'Doe',givenName:'Alex',role:'professor'});
  await form.querySelector('[name=familyName]').emit('input');
  await form.emit('submit');
  assert.match(app.nodes.toast.textContent,/冲突项已排除/);
  assert.equal(form.querySelectorAll('[name=paperLink]').length,1);
  await form.emit('submit');
  assert.deepEqual(JSON.parse(writes(app)[1].options.body).paperLinks.map(r=>r.id),['first']);
});
