// 程序內 API／DOM 替身；直接執行正式頁面函式，不開瀏覽器或 HTTP listener。
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const source = fs.readFileSync(path.join(root, 'public_frontend/dist/api.js'), 'utf8');
const api = import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);
const base = () => ({siteSettings: {name: 'Synthetic Lab', fullName: 'Example Lab', institution: 'Example', links: []}, assets: [], opportunities: []});
const person = changes => ({id: 'amy', name: 'An EXAMPLE', englishName: 'Avery', title: 'PHD', portrait: null, status: 'member', alumniSince: null, ...changes});
const paper = (id, year=2026) => ({id, title: id, year, type: 'journal', venueName:'Synthetic Venue', venueShortName:'SV', tags:[], authors: [{personId: 'amy', name: 'Exact signature'}, {personId: null, name: 'External'}], sourceUrl: 'https://example.invalid/paper', pdfPath: null});
function response(body, status=200, type='application/json') {
  return {ok: status === 200, status, headers: {get: () => type}, json: async () => body};
}

// DOM 替身只提供頁面使用的介面；回傳的 HTML 仍由真實 lab.js 產生。
async function renderers(preview) {
  const adapter = await api;
  const elements = new Map();
  const element = selector => {
    if (!elements.has(selector)) elements.set(selector, {
      value: '', innerHTML: '', textContent: '', dataset: {}, style: {},
      addEventListener() {}, setAttribute() {}, removeAttribute() {}, focus() {}, scrollIntoView() {},
      querySelector: key => element(selector + ' ' + key), querySelectorAll: () => [],
      classList: {remove() {}, toggle() {return false;}},
    });
    return elements.get(selector);
  };
  const document = {querySelector: element, getElementById: id => element('#' + id), querySelectorAll: () => [], documentElement: {dataset: {}}, body: {style: {}}};
  const context = vm.createContext({...adapter, document, URL, URLSearchParams, Intl, Date, console,
    localStorage: {getItem() {}, setItem() {}}, location: {hash: '#home'}, history: {replaceState() {}},
    window: {frameElement: {labPreview:preview}, addEventListener() {}, scrollTo() {}}, navigator: {clipboard: {writeText: async () => {}}}});
  let code = fs.readFileSync(path.join(root, 'public_frontend/dist/lab.js'), 'utf8').replace(/^import .*;\n/gm, '').replace(/\nstart\(\);\s*$/, '');
  vm.runInContext(code + '\nglobalThis.render={prose,paperActions,paperLink,image,authors,photoStack,memberLink,home,people,publications,newsPage,join,route,start,setData(value){data=baseData=value;}};', context);
  context.render.setData({...base(), people: [], publications: []});
  return {render: context.render, element, context};
}

test('四個頁面各只呼叫指定API；不添加私人憑證或快取', async t => {
  const {readPage, readSettings} = await api;
  const cases = [ ['home', undefined, '/api/home'], ['member', undefined, '/api/people'],
    ['member', 'amy', '/api/people/amy'], ['publications', undefined, '/api/publications'] ];
  for (const [page, id, url] of cases) {
    const calls = [], body = {synthetic: true};
    t.mock.method(globalThis, 'fetch', async (target, options) => {calls.push({target, options}); return response(body);});
    assert.deepEqual(await readPage(page, id), body);
    assert.equal(calls.length, 1); assert.equal(calls[0].target, url);
    assert.equal(calls[0].options.credentials, 'omit'); assert.equal(calls[0].options.cache, 'no-store');
    t.mock.restoreAll();
  }
  t.mock.method(globalThis, 'fetch', async url => {assert.equal(url, '/data/site.json'); return response(base());});
  assert.deepEqual(await readSettings(), base());
});

test('API失敗或HTML回應報錯，不回退lab.json或空陣列', async t => {
  const {readPage} = await api;
  for (const result of [response(null, 503), response(null, 200, 'text/html')]) {
    let calls = 0;
    t.mock.method(globalThis, 'fetch', async () => {calls++; return result;});
    await assert.rejects(readPage('home')); assert.equal(calls, 1); t.mock.restoreAll();
  }
});

test('首页文字从公开配置读取，按钮和介绍中的 HTML 作为纯文字展示', async () => {
  const {render,element}=await renderers();
  const data=base();
  Object.assign(data.siteSettings,{heroPhotoAssetIds:[],aboutMarkdown:'Intro\nDepartment A\nDepartment B',
    homeText:{papersLink:'<em>Read</em>',recruitmentLink:'Jobs & positions'}});
  render.setData(data);
  render.home();
  const html=element('#content').innerHTML;
  assert.match(html,/Intro<br>Department A<br>Department B/);
  assert.match(html,/&lt;em&gt;Read&lt;\/em&gt;/);
  assert.match(html,/Jobs &amp; positions/);
});

test('预览使用官网页面和图片，成员姓名、个人照片、论文标题与署名不带编辑标记', async () => {
  const {render,element}=await renderers({});
  const data=base();
  render.setData({...data,people:[person({portrait:'/assets/person.png'})],publications:[paper('Paper One')]});
  render.people();
  let html=element('#content').innerHTML;
  assert.match(html,/data-copy="membersTitle"/);
  assert.match(html,/src="\/assets\/person.png"/);
  assert.doesNotMatch(html,/data-copy="[^"]+"[^>]*>An EXAMPLE/);
  render.publications();
  html=element('#content').innerHTML;
  assert.match(html,/data-copy="publicationsTitle"/);
  assert.doesNotMatch(html,/data-copy="[^"]+"[^>]*>(Paper One|Exact signature)/);
});

test('管理预览的成员详情保留可编辑文案，无照片时不占栏，切换论文不读取官网历史', async () => {
  const editor={path:'member/amy',preview:{people:[person()],publications:[paper('linked')]}};
  const {render,context,element}=await renderers(editor);
  const site=base();
  site.siteSettings.pageText={memberPapers:'Selected work'};
  render.setData(site);
  Object.defineProperty(context.history,'state',{get(){assert.fail('预览不应读取浏览历史');}});
  context.history.replaceState=()=>assert.fail('预览不应改写浏览历史');
  await render.route();
  const content=element('#content');
  assert.match(content.innerHTML,/data-copy="memberPapers"[^>]*>Selected work/);
  assert.match(content.innerHTML,/#publications\/linked/);
  assert.doesNotMatch(content.innerHTML,/<aside>/);
  editor.path='publications';
  await render.route();
  assert.match(content.innerHTML,/data-copy="publicationsTitle"/);
});

test('子页面标题独立于导航和成员、论文记录，动态文字按纯文本显示', async () => {
  const {render,element}=await renderers();
  const data=base();
  Object.assign(data.siteSettings,{heroPhotoAssetIds:[],homeText:{members:'Members'},
    pageText:{pageKicker:'CASINO',membersTitle:'Our Team',alumniTitle:'Former Members',
      publicationsTitle:'Research',newsTitle:'Lab Updates',newsDescription:'<img src=x>',
      contactTitle:'Contact us',contactDescription:'Get in touch',copyEmailLabel:'Copy address'},
    publicEmail:'lab@example.org'});
  render.setData({...data,people:[person()],publications:[paper('Paper One')]});
  const html=()=>element('#content').innerHTML;
  render.people();
  assert.match(html(),/Our Team/);
  assert.match(html(),/Former Members/);
  assert.match(html(),/An EXAMPLE/);
  render.publications();
  assert.match(html(),/Research/);
  assert.match(html(),/Paper One/);
  render.newsPage();
  assert.match(html(),/Lab Updates/);
  assert.match(html(),/&lt;img src=x&gt;/);
  render.join();
  assert.match(html(),/Contact us/);
  assert.match(html(),/Get in touch/);
  assert.match(html(),/Copy address/);
});

test('聯絡頁不用內容API；相簿讀home；無效ID不發送請求，404回找不到', async t => {
  const {readPage} = await api;
  const calls = [];
  t.mock.method(globalThis, 'fetch', async url => {calls.push(url); return response(null, 404);});
  assert.equal(readPage('contact'), undefined);
  for (const id of ['bad/id', '../private', 'amy\n']) assert.equal(readPage('member', id), null);
  assert.equal(calls.length, 0);
  assert.equal(await readPage('member', 'missing'), null);
  await assert.rejects(readPage('news'));
  assert.deepEqual(calls, ['/api/people/missing', '/api/home']);
});

test('PDF僅允許同源assets路徑且產生download連結', async () => {
  const {pdfPath} = await api;
  const {render} = await renderers();
  for (const value of ['/assets/paper.pdf', '/assets/papers/paper-1.PDF']) {
    assert.equal(pdfPath(value), value);
    assert.match(render.paperActions({pdfPath: value}), / download>Download PDF/);
  }
  for (const value of [null, '', '//evil/p.pdf', 'https://evil/p.pdf', '/etc/passwd', '/assets/../secret.pdf', '/assets/%2e%2e/p.pdf', '/assets/a.pdf?x=1', '/assets/a.pdf#x', '/assets/a.png', '/assets/a.pdf\n']) {
    assert.equal(pdfPath(value), '');
    assert.doesNotMatch(render.paperActions({pdfPath: value}), /Download PDF/);
  }
  assert.match(render.paperActions(paper('a')), /href="https:\/\/example.invalid\/paper"/);
});

test('照片地址與署名跳脫；不需全體成員即可生成作者連結', async () => {
  const {pageData} = await api, {render,element} = await renderers();
  const row = person({portrait: '/assets/合照.jpg'});
  const data = pageData(base(), 'member', undefined, [row]); render.setData(data);
  assert.deepEqual(data.assets, []);
  render.people();
  const html = element('#content').innerHTML;
  assert.doesNotMatch(html, /\balt=/); assert.match(html, /\/assets\/合照.jpg/);
  assert.doesNotMatch(html, /width=|height=/);
  render.setData({...base(), people: [], publications: []});
  assert.match(render.paperLink({pageUrl: '#publications/PAPER_1', title: 'Paper'}), /href="#publications\/PAPER_1"/);
  const authors = render.authors({authors: [{name: '<Author>', personId: 'amy'}, {name: 'External', personId: null}]});
  assert.match(authors, /href="#member\/amy"/); assert.match(authors, /&lt;Author&gt;/); assert.match(authors, /External/);
  for (const url of ['/assets/../secret.jpg', '/assets/%2e%2e/secret.jpg', '//evil/a.jpg', 'javascript:alert(1)', 'https://name:password@example.invalid/a.jpg']) {
    render.setData({...base(), assets: [{id: 'unsafe', url}]});
    assert.equal(render.image('unsafe'), '');
  }
});

test('個人頁與單頁列表維持API論文順序，初始展示全部且不分頁', async () => {
  const {pageData} = await api, {render, element} = await renderers();
  const papers = [paper('new', 2020), ...Array.from({length: 12}, (_, i) => paper('middle-' + i)), paper('old', 2026)];
  const detail = pageData(base(), 'member', 'amy', {person: person(), publications: papers});
  assert.deepEqual(detail.publications.map(p => p.id), papers.map(p => p.id));
  render.setData(detail); render.people('amy');
  const html = element('#content').innerHTML;
  assert.ok(html.indexOf('>new</a>') < html.indexOf('>old</a>'));
  render.setData(pageData(base(), 'publications', undefined, papers));
  render.publications();
  const list = element('#content').innerHTML;
  assert.equal((list.match(/<article class="paper">/g) || []).length, papers.length);
  assert.deepEqual([...list.matchAll(/<h3><a href="#publications\/([^"]+)"/g)].map(match => match[1]), papers.map(p => p.id));
  assert.match(list, /id="paper-count"[^>]*>14 publications<\/span>/);
  assert.match(list, /href="#member\/amy"[^>]*>Exact signature<\/a>/);
  assert.doesNotMatch(list, /<input\b|<select\b|class="toolbar"|id="(?:paper-year|paper-type|paper-sort|clear-filters|pagination)"|data-page=|data-reset-papers/);
  render.setData(pageData(base(), 'publications', undefined, [paper('single')])); render.publications();
  assert.match(element('#content').innerHTML, /id="paper-count"[^>]*>1 publication<\/span>/);
  render.setData(pageData(base(), 'publications', undefined, [])); render.publications();
  const empty = element('#content').innerHTML;
  assert.match(empty, /0 publications/); assert.match(empty, /No publications listed yet\./);
  assert.doesNotMatch(empty, /filters|class="paper"|id="pagination"|data-page=/);
});

test('首頁保留全部合照且不顯示近期論文，英文名可空且不改作者署名', async () => {
  const {pageData} = await api, {render, element} = await renderers();
  render.setData(pageData(base(), 'home', undefined, {
    assets: [{id: 'a', url: '/assets/合照.jpg', metadata: {caption: 'Group A',takenAt:'2025-11',purpose:'group_photo',mimeType:'image/jpeg'}}, {id: 'b', url: '/assets/b.jpg', metadata: {caption: 'Group B',purpose:'group_photo',mimeType:'image/jpeg'}}],
  }));
  render.home(); const html = element('#content').innerHTML;
  assert.match(html, /\/assets\/合照.jpg/); assert.match(html, /\/assets\/b.jpg/);
  assert.match(html, /class="gallery-date"[^>]*>2025\.11<\/div>/);
  assert.doesNotMatch(html, /1 \/ 2|View full photo/);
  assert.doesNotMatch(html, /hm-stories|FROM THE LAB|Recent publications/);
  assert.doesNotMatch(html, /View all 55 publications|>third<\/a>|>second<\/a>|>first<\/a>/);
  for (const englishName of ['Avery', null, '', '   ']) {
    const data = pageData(base(), 'member', undefined, [person({englishName})]); render.setData(data);
    assert.equal(data.people[0].name, englishName === 'Avery' ? 'Avery An EXAMPLE' : 'An EXAMPLE');
    assert.match(render.authors(paper('a')), />Exact signature<\/a>/);
  }
});

test('首页合照只显示年月，兼容旧日期并保留空值占位',async()=>{
  const {pageData}=await api, {render,element}=await renderers();
  for(const [takenAt,label] of [['2025-01','2025.01'],['2024-02-29','2024.02'],[null,'YYYY.MM'],
      [undefined,'YYYY.MM'],['2025-13','YYYY.MM'],['<i>bad</i>','YYYY.MM']]){
    const metadata={takenAt,purpose:'group_photo',mimeType:'image/jpeg'};
    render.setData(pageData(base(),'home',null,{assets:[{id:'g',url:'/assets/g.jpg',metadata}]}));
    render.home();
    assert.equal(element('#content').innerHTML.match(/class="gallery-date"[^>]*>(.*?)<\/div>/)[1],label);
  }
});

test('列表和详情统一把选填英文名放在最前，忽略重复前缀，区分相近名字', async () => {
  const {pageData} = await api;
  for(const [englishName,name,expected] of [
    ['Ben','Chon Kit LAO','Ben Chon Kit LAO'], ['Nora','Sinong LU','Nora Sinong LU'],
    ['Maggie','Yongqi GUAN','Maggie Yongqi GUAN'], ['','Zhuangtong HUANG','Zhuangtong HUANG'],
    ['ben','Ben Chon Kit LAO','Ben Chon Kit LAO'], ['Ben','Benny LAO','Ben Benny LAO']
  ]) {
    const row=person({name,englishName});
    assert.equal(pageData(base(),'member',null,[row]).people[0].name,expected);
    assert.equal(pageData(base(),'member',row.id,{person:row,publications:[]}).people[0].name,expected);
  }
});

test('官网和管理预览共用学位标签，仅三种在读学生加一次 STUDENT', async () => {
  const {pageData}=await api;
  const titles=['BSC','MSC','PHD','PROFESSOR','POSTDOC','RESEARCH ASSISTANT','VISITING RESEARCHER'];
  const rows=['member','alumni'].flatMap(status=>titles.map((title,i)=>person({
    id:status+i, title, status, alumniSince:status==='member'?null:'2024-06',
    bioMarkdown:'PhD alumnus · October 2026.\n\n**Original**'
  })));
  const expected=['BSC STUDENT','MSC STUDENT','PHD STUDENT',...titles.slice(3),...titles];
  for (const editor of [undefined,{path:'member',preview:{people:rows,publications:[]}}]) {
    const {render,element}=await renderers(editor);
    const html=()=>element('#content').innerHTML;
    if (editor) await render.route();
    else {
      render.setData(pageData(base(),'member',null,rows));
      render.people();
    }
    assert.deepEqual([...html().matchAll(/<span class="news-type">([^<]+)<\/span>/g)].map(m=>m[1]),expected);
    for (const [i,row] of rows.entries()) {
      if (editor) {
        editor.path='member/'+row.id;
        await render.route();
      } else {
        render.setData(pageData(base(),'member',row.id,{person:row,publications:[]}));
        render.people(row.id);
      }
      assert.ok(html().includes('</h1><p>'+expected[i]+'</p></header>'),row.id);
      assert.match(html(),/PhD alumnus · October 2026\.<\/p><p><strong>Original<\/strong>/);
    }
  }
  assert.deepEqual(rows.map(row=>row.title),[...titles,...titles]);
});

test('校友卡片只显示身份英文，列表和详情均不生成图片替代文字',async()=>{
  const {pageData}=await api, {render,element}=await renderers();
  const rows=['PHD','MSC'].map((title,i)=>person({id:'alum'+i,status:'alumni',title,
    alumniSince:'2026-10',portrait:'/assets/person'+i+'.jpg'}));
  render.setData(pageData(base(),'member',undefined,rows));
  render.people();
  const html=element('#content').innerHTML;
  for(const [i,row] of rows.entries()) {
    assert.ok(html.includes('<span class="news-type">'+row.title+'</span>'));
    assert.doesNotMatch(html,/\balt=|ALUMNUS/);
    render.setData(pageData(base(),'member',row.id,{person:row,publications:[]}));
    render.people(row.id);
    assert.doesNotMatch(element('#content').innerHTML,/\balt=|ALUMNUS/);
  }
});

test('同英文名校友的身份英文来自各自记录，列表和详情都一致', async () => {
  const {pageData} = await api;
  for (const englishName of ['Molly','Brian']) {
    const rows=['RESEARCH ASSISTANT','MSC'].map((title,i)=>person({id:'example'+i, englishName, title,
      status:'alumni',alumniSince:'2025-06'}));
    assert.deepEqual(pageData(base(),'member',null,rows).people.map(p=>p.title),rows.map(p=>p.title));
    for (const row of rows) {
      const detail=pageData(base(),'member',row.id,{person:row,publications:[]});
      assert.equal(detail.people[0].title,row.title);
    }
  }
});

test('校友年月在列表和個人頁一致；在讀成員不誤判校友；保留API人名排序', async () => {
  const {pageData} = await api, {render, element} = await renderers();
  const alum = person({status: 'alumni', alumniSince: '2025-06'});
  const active = person({id: 'new-person', status: 'member', englishName: null});
  const data = pageData(base(), 'member', undefined, [alum, active]); render.setData(data);
  assert.deepEqual(data.people.map(p => p.status), ['alumni', 'member']);
  assert.deepEqual(data.people.map(p => p.id), ['amy', 'new-person']);
  render.people(); assert.match(element('#content').innerHTML, /datetime="2025-06">June 2025/);
  assert.match(element('#content').innerHTML, /<p class="eyebrow">Synthetic<\/p><h1>Members<\/h1>/);
  assert.doesNotMatch(element('#content').innerHTML, /Other members/);
  render.setData(pageData(base(), 'member', 'amy', {person: alum, publications: []}));
  render.people('amy'); assert.match(element('#content').innerHTML, /datetime="2025-06">June 2025/);
});

test('啟動先讀固定設定，再讀home；換頁重新讀API且無原始快照fallback', async t => {
  const calls = [];
  t.mock.method(globalThis, 'fetch', async url => {
    calls.push(url);
    if (url === '/data/site.json') return response(base());
    if (url === '/api/home') return response({assets: []});
    return response([person()]);
  });
  const {render, context} = await renderers(); await render.start();
  assert.deepEqual(calls, ['/data/site.json', '/api/home']);
  context.location.hash = '#member'; await render.route(); await render.route();
  assert.deepEqual(calls.slice(2), ['/api/people', '/api/people']);
  assert.ok(!calls.some(url => url.endsWith('lab.json')));
  const page = fs.readFileSync(path.join(root, 'public_frontend/dist/lab.js'), 'utf8');
  assert.doesNotMatch(page, /apiMode|data\/lab\.json|isDemo|publishState/);
});

test('首次固定設定讀取失敗仍可點 Retry 載入首頁', async t => {
  const {render, element, context} = await renderers();
  render.setData(undefined);
  context.console = {error() {}};
  let failed = true;
  t.mock.method(globalThis, 'fetch', async url => {
    if (url === '/data/site.json') return failed ? response({}, 503) : response(base());
    return response({assets: []});
  });
  await render.start();
  assert.match(element('#content').innerHTML, /Retry/);
  failed = false;
  await element('#retry').onclick();
  assert.doesNotMatch(element('#content').innerHTML, /could not be loaded/);
});

test('简介显示Markdown链接和粗体，保留列表且不会执行HTML或危险链接', async () => {
  const {render} = await renderers();
  const html = render.prose('Hello **Researcher**. [University](https://example.org/a_(b)).\n\n- **Privacy**\n- [Email](mailto:lab@example.org)');
  assert.match(html, /<strong>Researcher<\/strong>/);
  assert.match(html, /href="https:\/\/example.org\/a_\(b\)"/);
  assert.match(html, /<ul><li><strong>Privacy<\/strong><\/li>/);
  assert.match(html, /href="mailto:lab@example.org"/);
  const unsafe = render.prose('<img src=x onerror=alert(1)> [Bad](javascript:alert(1)) [Secret](https://user:pass@example.org/)');
  assert.doesNotMatch(unsafe, /<img|href="(?:javascript:|data:|https:\/\/user:)/);
  assert.match(unsafe, /&lt;img/);
  assert.match(unsafe, /Bad/);
});

test('含标签的论文仍按原顺序完整列出，搜索和筛选不出现，详情只显示转义后的标签',async()=>{
  const {render,element}=await renderers();
  const rows=[{...paper('recent'),tags:['Media','<privacy>']},{...paper('next'),tags:['Multimedia']},
    {...paper('first'),tags:['MEDIA'],venueName:null,venueShortName:null}];
  render.setData((await api).pageData(base(),'publications',undefined,rows));render.publications();
  const page=element('#content').innerHTML;
  assert.match(page,/3 publications/);
  assert.doesNotMatch(page,/<input\b|<select\b|paper-search|paper-query|paper-tag|class="tag-row"|privacy|>null</);
  assert.deepEqual([...page.matchAll(/<h3><a href="#publications\/([^"]+)"/g)].map(match=>match[1]),rows.map(p=>p.id));
  render.publications('recent');
  const detail=element('#content').innerHTML;
  assert.match(detail,/&lt;privacy&gt;/);
  assert.doesNotMatch(detail,/<privacy>|<input\b|<select\b/);
});

test('SQLite11 升级后的四个实际 GET 响应可直接显示成员、合照、论文与站内链接',async t=>{
  const pages=require('./sqlite11_bridge.cjs')();
  t.mock.method(globalThis,'fetch',async url=>{
    assert.ok(Object.hasOwn(pages,url),url);
    return response(pages[url]);
  });
  const {render,element,context}=await renderers();
  await render.start();
  const html=()=>element('#content').innerHTML;
  assert.match(html(),/\/assets\/group.png/);
  for(const [hash,pattern] of [['#news',/Lab photo/],['#member',/Ben Chon Kit LAO/],
    ['#member\/m1',/Nora Sinong LU/],['#member\/m0',/C\. Lao/],['#publications',/Example Workshop/],
    ['#publications\/paper',/Synthetic research/]]) {
    context.location.hash=hash;
    await render.route();
    assert.match(html(),pattern);
    assert.doesNotMatch(html(),/ALUMNUS|\balt=|\[object Object\]|undefined|>null</);
    if(hash==='#member/m1') assert.match(html(),/March 2024/);
    if(hash==='#member/m0') {
      assert.match(html(),/src="\/assets\/person.png"/);
      assert.match(html(),/href="\/assets\/paper.pdf"[^>]*>Local PDF/);
    }
    if(hash.startsWith('#publications')) {
      assert.match(html(),/href="#member\/m0"[^>]*>C\. Lao/);
      assert.match(html(),/download>Download PDF/);
      if(hash==='#publications') assert.doesNotMatch(html(),/<input\b|<select\b|class="tag-row"/);
      else assert.match(html(),/>AI<.*>Systems</);
    }
  }
  context.location.hash='#contact';
  await render.route();
  assert.doesNotMatch(html(),/id="copy-email"/);
});

test('旧式照片、缺失标签、错误成员详情和状态冲突不会当作有效页面',async()=>{
  const {pageData}=await api;
  for(const row of [person({portrait:{url:'/assets/a.png'}}),person({status:'alumni'}),
                     person({alumniSince:'2025-03'}),person({status:undefined})])
    assert.throws(()=>pageData(base(),'member',null,[row]));
  assert.throws(()=>pageData(base(),'member','other',{person:person(),publications:[]}));
  assert.throws(()=>pageData(base(),'publications',null,[{...paper('p'),tags:undefined}]));
  assert.throws(()=>pageData(base(),'home',null,{assets:[{metadata:{mimeType:'application/pdf',purpose:'group_photo'}}]}));
});

test('异步载入后按论文 ID 恢复标题高度与键盘焦点，删除时使用原滚动距离',async t=>{
  const {context,render,element}=await renderers();
  const hash='#publications/p35',scrolls=[];
  let focused=false;
  context.location.hash='#publications';
  context.history.state={reading:{hash,top:210,y:3500}};
  context.window.scrollY=0;
  context.window.scrollTo=({top})=>scrolls.push(top);
  const link={hash,getBoundingClientRect:()=>({top:4510}),focus:({preventScroll})=>{focused=preventScroll;}};
  element('#content').querySelectorAll=()=>[link];
  const original=global.fetch;
  t.after(()=>{global.fetch=original;});
  let release;
  global.fetch=()=>new Promise(resolve=>{release=resolve;});
  const pending=render.route();
  assert.deepEqual(scrolls,[]);
  release(response([paper('new'),paper('p35')]));
  await pending;
  assert.equal(focused,true);assert.deepEqual(scrolls,[4300]);
  element('#content').querySelectorAll=()=>[];
  global.fetch=async()=>response([paper('new')]);
  await render.route();
  assert.deepEqual(scrolls,[4300,3500]);
});
