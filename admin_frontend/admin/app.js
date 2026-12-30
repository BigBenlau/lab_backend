// CASINO Lab 后台。所有表单都只提交可写字段，版本号和关联标识由程序维护。
const $ = selector => document.querySelector(selector);
const work = $('#workspace'), notice = $('#notice'), loginForm = $('#login-form'), loginError = $('#login-error');
const pages = {dashboard:'工作台', homepage:'页面文字', people:'成员与校友', publications:'论文管理', assets:'资产管理',
  users:'管理员账号', audit:'操作记录', trash:'回收站', account:'账号与密码'};
const roles = {professor:'教授（PROFESSOR）', phd_student:'博士研究生（PHD）', masters_student:'硕士研究生（MSC）',
  undergraduate:'本科生（BSC）', postdoc:'博士后（POSTDOC）',
  research_assistant:'研究助理（RESEARCH ASSISTANT）', visiting_researcher:'访问学者（VISITING RESEARCHER）'};
const monthRule={pattern:'^(?:[1-9][0-9]{3}|0[1-9][0-9]{2}|00[1-9][0-9]|000[1-9])-(?:0[1-9]|1[0-2])$'};
const validMonth=new RegExp(monthRule.pattern);
const types = {conference:'Conference', journal:'Journal', workshop:'Workshop'};
const actions = {'homepage.updated':'编辑网站文字','auth.login':'登录后台','auth.password':'修改密码','content.created':'新增内容',
  'portrait.deleted':'删除历史照片','portrait.restored':'恢复历史照片','portrait.selected':'选用历史照片',
  'content.updated':'编辑内容','content.deleted':'移至回收站','content.restored':'恢复记录','user.created':'新增管理员',
  'user.access_changed':'变更账号状态','user.recovered':'恢复账号','file.restored':'恢复文件',
  'file.renamed':'文件改名','content.import':'导入内容','audit.archived':'归档操作记录','storage.restored':'恢复数据','storage.upgraded':'升级数据库'};
const kinds = {portraits:'成员照片', groups:'首页合照', images:'一般图片', papers:'论文 PDF', documents:'其他 PDF'};
// epoch 隔离不同登录会话，view 区分同一会话中的页面和表单。异步返回时按所属范围检查。
const state = {user:null, copyPage:'home', csrf:'', epoch:0, view:0, page:'', nextPage:'dashboard', dirty:false,
  saving:false, urls:new Set(), filters:{}, assetTab:'images', controller:null, pdfRead:null};
const apiRoot = '/api/v1/';
const iconPaths = {
  homepage:'M3 10l9-8 9 8v11h-7v-7h-4v7H3z',
  eye:'M2 12Q6 5 12 5T22 12Q18 19 12 19T2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  dashboard:'M3 3h7v8H3zM14 3h7v5h-7zM3 15h7v6H3zM14 12h7v9h-7z',
  people:'M15 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M3 21v-2a6 5 0 0 1 6-5h4a6 5 0 0 1 6 5v2M18 4a4 4 0 0 1 0 8M19 15q3 1 3 5',
  publications:'M5 2h10l5 5v15H5zM14 2v6h6M9 12h7M9 16h5',
  assets:'M3 4h18v16H3zM3 17l5-5 4 4 4-5 5 5M10 9a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0',
  audit:'M4 6a10 10 0 1 1-1 10M4 2v5h5M12 7v5l4 2',
  users:'M12 2l8 3v7q0 6-8 10-8-4-8-10V5zM9 12l2 2 4-5',
  trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7',
  account:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0M4 21v-2a8 5 0 0 1 16 0v2',
  grip:'M9 5h.01M15 5h.01M9 12h.01M15 12h.01M9 19h.01M15 19h.01',
  search:'M16.5 10a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0M15 15l6 6',
  down:'M6 9l6 6 6-6',check:'M5 12l4 4L19 6',
  upload:'M12 16V3M6 9l6-6 6 6M3 15v5h18v-5', plus:'M12 4v16M4 12h16'
};

// 统一使用文本节点显示管理员输入，避免把上传文件名或介绍当作 HTML。
function el(tag, text='', attrs={}) {
  const node = document.createElement(tag);
  if (text !== '') node.textContent = text;
  for (const [key,value] of Object.entries(attrs)) if (value != null) node.setAttribute(key, value);
  return node;
}
function icon(id) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns,'svg'), path = document.createElementNS(ns,'path');
  svg.setAttribute('viewBox','0 0 24 24'); svg.setAttribute('aria-hidden','true');
  path.setAttribute('d',iconPaths[id]); svg.append(path); return svg;
}
function group(cls, ...children) {
  const box = el('div','',{class:cls}); box.append(...children.filter(Boolean)); return box;
}
function button(label, fn, cls='', symbol) {
  const node = el('button',label,{type:'button',class:cls});
  if (symbol) node.prepend(icon(symbol));
  node.addEventListener('click',fn); return node;
}
const muted = text => el('p', text, {class:'muted'});
const badge = (text, cls='') => el('span',text,{class:'badge '+cls});
const heading = (title,...buttons) => group('heading',el('h1',title),group('buttons',...buttons));
function card(title,...body) {
  const label=el('h2',title.replace(/ \*$/,''));
  if(title.endsWith(' *')) label.append(el('b',' *',{class:'required'}));
  return group('card',label,...body);
}
const urlFor = (resource,id) => apiRoot+'admin/media/'+resource+'/'+encodeURIComponent(id);
const portraitURL = (personId,id) => urlFor('people',personId)+'?portraitId='+encodeURIComponent(id);
const personReferences = id => api('admin/references?for=person&personId='+encodeURIComponent(id));
const historyImage = (personId,item) => el('img','',{loading:'lazy',decoding:'async',class:'portrait-thumb',
  src:portraitURL(personId,item.id)});
const contentPath = key => 'admin/content/'+key;
// 文件视图仅含预览信息。完整记录须符合当前格式，防止旧响应把身份、标签或照片覆盖为空。
async function records(key,query='') {
  const {items}=await api(contentPath(key)+query);
  for(const {data,version} of items) {
    if(!data?.id) throw issue('记录缺少标识，请刷新重试');
    if(key!=='assets'&&query.startsWith('?view=')) continue;
    const valid=key==='people' ? Object.hasOwn(roles,data.role) &&
        (data.alumniSince===null||validMonth.test(data.alumniSince)) &&
        (data.portrait===null||typeof data.portrait==='string') :
      key==='publications' ? Array.isArray(data.tags)&&Array.isArray(data.authors)&&
        Object.hasOwn(data,'venueName')&&Object.hasOwn(data,'venueShortName') :
      data.metadata && typeof data.metadata.mimeType==='string';
    if(!valid||!Number.isSafeInteger(version)||version<1)
      throw issue('记录格式与 SQLite11 不符，请核对管理页及接口版本');
  }
  return items;
}
const uniqueId = () => 'r'+Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
const localDate = iso => iso ? new Date(iso).toLocaleString('zh-CN',{hour12:false}) : '—';
const sizeText = size => size == null ? '—' : size < 1048576 ? (size/1024).toFixed(1)+' KiB' : (size/1048576).toFixed(2)+' MiB';
const memberName = p => p.name || [p.givenName,p.familyName].filter(Boolean).join(' ');
function websiteName(person) {
  const name=memberName(person).trim(), english=person.englishName?.trim();
  return english && !(name.toLowerCase()+' ').startsWith(english.toLowerCase()+' ') ? english+' '+name : name;
}
function assetName(a) {
  const meta=a.metadata||{};
  const kind=isImage(a)?(meta.purpose==='group_photo'?'首页合照':'一般图片'):(external(a.url)?'外部链接':'PDF');
  return meta.displayName?.trim()||meta.caption?.trim()||kind+' · '+a.id;
}
const nameOf = (key,d) => key==='people' ? memberName(d) : key==='assets' ? assetName(d) : d.title;
const filename = path => (path || '').split('/').pop();
// 先设置延迟加载和异步解码，再给浏览器地址，避免创建整页图片时立即发出所有请求。
const picture = (key,id,cls='thumb') => el('img','',{loading:'lazy',decoding:'async',class:cls,src:urlFor(key,id)});
const download = (key,id) => el('a','下载',{href:urlFor(key,id),download:'',class:'link'});
const message = $('#message'), toast = $('#toast');
const toastDuration = 20_000;
let toastClock;

// 多个暂停条件可能重叠，全部解除后才继续使用剩余时间。
function syncToastClock() {
  const clock=toastClock;
  if (!clock) return;
  const pause=clock.hover || clock.keyboard || clock.reading || document.hidden;
  if (pause) {
    if (clock.timer!==null) {
      clearTimeout(clock.timer);
      clock.timer=null;
      clock.remaining=Math.max(0,clock.deadline-performance.now());
    }
    if (clock.animation) {
      clock.animation.pause();
      // 对齐计时器和动画帧，避免多次暂停后横条偏离实际剩余时间。
      clock.animation.currentTime=toastDuration-clock.remaining;
    }
  } else if (clock.timer===null) {
    clock.deadline=performance.now()+clock.remaining;
    clock.timer=setTimeout(()=>{if(toastClock===clock) dismissToast();},clock.remaining);
    clock.animation?.play();
  }
}
toast.addEventListener('pointerenter',event=>{
  if (!toastClock || event.pointerType==='touch') return;
  toastClock.hover=true;
  syncToastClock();
});
toast.addEventListener('pointerleave',event=>{
  if (!toastClock || event.pointerType==='touch') return;
  toastClock.hover=false;
  syncToastClock();
});
toast.addEventListener('focusin',event=>{
  if (!toastClock) return;
  // 鼠标点击“复制详情”后焦点仍在按钮上，移出提示框时也应继续倒计时。
  toastClock.keyboard=event.target.matches(':focus-visible');
  syncToastClock();
});
toast.addEventListener('focusout',event=>{
  if (!toastClock || toast.contains(event.relatedTarget)) return;
  toastClock.keyboard=false;
  syncToastClock();
});

// 提示不抢焦点。新错误替换旧提示并重新计时，离开页面时一并清空诊断信息。
function dismissToast() {
  if (toastClock) {
    clearTimeout(toastClock.timer);
    toastClock.animation?.cancel();
    toastClock=null;
  }
  toast.hidden=true;
  toast.replaceChildren();
}
function showToast(title, detail, diagnostic) {
  dismissToast();
  const close=button('×',dismissToast,'toast-close');
  close.setAttribute('aria-label','关闭提示');
  const text=group('toast-text',el('strong',title),el('p',detail));
  text.setAttribute('role','alert');
  const body=group('toast-body',text), bar=el('span');
  const track=group('toast-track',bar);
  track.setAttribute('aria-hidden','true');
  toast.replaceChildren(body,close,track);
  if (diagnostic) {
    // 只复制 api() 整理的诊断字段，排除请求正文和输入值。
    const info=el('details'), copied=el('span','',{'aria-live':'polite'});
    const copy=button('复制详情',async()=>{
      try { await navigator.clipboard.writeText(diagnostic); copied.textContent='已复制'; }
      catch { copied.textContent='请选中上方内容手动复制'; }
    });
    // 手机展开详情后可一直阅读。带鼠标的触屏设备也按实际触控操作判断。
    const summary=el('summary','技术详情');
    let touch=false;
    summary.addEventListener('pointerdown',event=>{touch=event.pointerType==='touch';});
    info.addEventListener('toggle',()=>{
      // toggle 异步派发，旧提示可能已经关闭或被新提示替换。
      if (!toast.contains(info)) return;
      toastClock.reading=info.open && (touch || window.matchMedia?.('(hover: none)').matches);
      syncToastClock();
    });
    info.append(summary,el('pre',diagnostic),group('buttons',copy,copied));
    body.append(info);
  }
  toast.hidden=false;
  // 长度线性缩短，颜色在剩余 10 秒时过渡到金黄，最后 3 秒保持红色。
  // 两者共用一条动画，暂停时同时冻结。偏好减少动态效果时每秒缩短一格。
  const animation=bar.animate?.([
    {transform:'scaleX(1)',backgroundColor:'var(--timer-green)'},
    {offset:0.5,backgroundColor:'var(--timer-gold)'},
    {offset:0.85,backgroundColor:'var(--timer-red)'},
    {transform:'scaleX(0)',backgroundColor:'var(--timer-red)'}
  ],{
    duration:toastDuration,fill:'forwards',
    easing:window.matchMedia?.('(prefers-reduced-motion: reduce)').matches?`steps(${toastDuration/1000})`:'linear'
  });
  const hover=window.matchMedia?.('(any-hover: hover)').matches && toast.matches(':hover');
  toastClock={remaining:toastDuration,timer:null,animation,hover,keyboard:false,reading:false};
  syncToastClock();
}

// 仅需要明确选择的操作使用对话框，避免提示超时后代替管理员做决定。
function confirmAction(title, detail, accept, onAccept) {
  dismissToast();
  message.replaceChildren(el('h2',title,{id:'message-title'}),el('p',detail),
    group('buttons end',button('返回修改',()=>message.close()),
      button(accept,()=>{message.close(); return onAccept();},'primary')));
  if (!message.open) message.showModal();
}
function report(error, title='无法完成操作', form=null) {
  if (error.stale) return;
  const invalid=new Set();
  for(const path of error.fields||[]) {
    const target=errorControl(form,path);
    if (!target || invalid.has(target)) continue;
    invalid.add(target);
    target.setAttribute('aria-invalid','true');
    const note=el('small',error.message,{class:'error field-error'});
    target.after(note);
    target.addEventListener('input',()=>{note.remove(); target.removeAttribute('aria-invalid');},{once:true});
  }
  invalid.values().next().value?.focus();
  showToast(title,error.message,error.diagnostic);
}
function errorControl(form,path) {
  // 作者和链接可以有多行，保留错误路径中的数组下标才能定位到实际出错的控件。
  // 标签和研究方向共用一个输入框，数组下标属于已录入的条目。
  const key=Number.isInteger(path.at(-1))?path.at(-2):path.at(-1);
  const index=['tags','interests'].includes(key)?0:(path.find(Number.isInteger)??0);
  const names={venueShortName:'shortName',authors:'name',links:'label',interests:'interest',tags:'tag'};
  const fieldName=Object.hasOwn(names,key)?names[key]:key;
  return form && Array.from(form.querySelectorAll('[name]')).filter(n=>n.getAttribute('name')===fieldName)[index];
}
function issue(detail, field) {
  return Object.assign(new Error(detail),{fields:field ? [[field]] : []});
}
const fallbackErrors={400:'提交内容不完整，请核对输入',401:'登录已过期，请重新登录',403:'没有权限，请从管理入口重新登录',
  404:'所选内容不存在，请刷新',409:'内容已变更，请刷新后核对',413:'文件过大，单个文件上限为 10 MiB',
  415:'文件格式不受支持',422:'请核对必填项和输入格式',429:'操作过于频繁，请稍后再试',
  502:'管理服务连接失败，请稍后重试',503:'服务暂时不可用，请稍后重试',504:'处理超时，请刷新确认操作结果'};

// 同一登录周期内发出的请求共享取消信号。成功状态码还需核对响应形状。
async function api(path, method='GET', body) {
  const epoch=state.epoch, write=method!=='GET', headers={Accept:'application/json'};
  const options={method,headers,credentials:'same-origin',cache:'no-store',signal:state.controller?.signal};
  // 写入超时不能说明交易失败。调用端会先按稳定 ID 读取结果，再决定是否需要重试。
  if (typeof AbortSignal!=='undefined' && AbortSignal.any && AbortSignal.timeout && options.signal)
    options.signal=AbortSignal.any([options.signal,AbortSignal.timeout(write?90000:20000)]);
  if (write && state.csrf) headers['X-CSRF-Token']=state.csrf;
  // 让浏览器为 FormData 同时生成请求头和分隔符，手填 Content-Type 会丢失 boundary。
  if (body instanceof FormData) options.body=body;
  else if (body!==undefined) { headers['Content-Type']='application/json'; options.body=JSON.stringify(body); }
  let response, data;
  try {
    response=await fetch(apiRoot+path,options);
    if (response.headers?.get('Content-Type')?.includes('application/json')) data=await response.json();
  } catch (e) { if(e?.name==='TimeoutError') response={status:504}; }
  if (epoch!==state.epoch) throw {stale:true};
  const clock=Number(response?.headers?.get('X-Lab-Time'));
  if(Number.isFinite(clock)&&clock>0) serverOffset=clock-Date.now();
  const status=response?.status || 0;
  if (response?.ok && data && typeof data==='object') {
    const valid=path==='auth/login'||path==='auth/session' ? data.user?.active===true && data.user.id && Number.isSafeInteger(data.user.version) && data.user.version>0 &&
        typeof data.csrf==='string' && data.csrf && Number.isInteger(data.expiresIn) && data.expiresIn>0 :
      path==='admin/homepage' ? (write ? data.ok===true :
        /^[a-f0-9]{64}$/.test(data.version) && typeof data.data?.name==='string' &&
        typeof data.data.aboutMarkdown==='string' && typeof data.data.introduction==='string') :
      path==='admin/dashboard' ? ['members','alumni','publications','images'].every(k=>Number.isInteger(data.counts?.[k])) &&
        Array.isArray(data.recentActions) && Array.isArray(data.warnings) :
      path.startsWith('admin/references') ? ['assets','people','publications'].every(k=>Array.isArray(data[k])) :
      !write ? Array.isArray(data.items) : method==='DELETE'||path.endsWith('/restore')||path.startsWith('auth/') ? data.ok===true :
      Number.isSafeInteger(data.version) && data.version>0 && (path.startsWith('admin/users') ? data.id : data.data?.id);
    if (valid) {
      const remaining=Number(response.headers.get('X-Session-Expires-In'));
      const absolute=Number(response.headers.get('X-Session-Absolute-In'));
      if (absolute>0) state.absoluteUntil=Date.now()+absolute*1000;
      if(state.user&&remaining>0) scheduleExpiry({expiresIn:remaining});
      const bytes=response.headers.get('X-File-Size');
      if (bytes) data.fileSize=Number(bytes);
      return data;
    }
  }
  const detail=typeof data?.detail==='string' && !response.ok ? data.detail :
    path==='auth/login' && status===401 ? '账号或密码错误' :
    fallbackErrors[status] || (status?'服务器响应异常，请刷新确认保存结果':'网络连接失败，请检查网络后重试');
  const err=issue(detail);
  const retry=Number(response?.headers?.get('Retry-After'));
  if(status===429 && retry>0) err.message+='（请在 '+Math.ceil(retry)+' 秒后重试）';
  err.status=status; err.fields=data?.fields; err.code=data?.code; err.suggestion=data?.suggestion;
  const action=path.startsWith('admin/content/')?pages[path.split('/')[2]]:pages[state.page];
  err.diagnostic=['操作  '+(action||'登录')+' · '+method,'时间  '+localDate(Date.now()),
    '错误代码  '+(err.code||(status?'invalid_response':'network_error')),'HTTP  '+(status||'无响应'),
    '请求编号  '+(response?.headers?.get('X-Request-ID')||'无')].join('\n');
  if ((status===401 || err.code==='csrf_invalid') && state.user) {
    showLogin('登录已失效，请重新登录'); err.stale=true;
  }
  throw err;
}

function releaseFiles() {
  for (const url of state.urls) URL.revokeObjectURL(url);
  state.urls.clear();
}
let serverOffset=0;
const labMonth=()=>new Date(Date.now()+serverOffset+8*3600000).toISOString().slice(0,7);
function beginView() {
  state.uncertain=new Set();
  clearTimeout(state.monthTimer);
  state.cancelAuthorDrag?.();
  state.memberPicker?.close();
  state.pdfRead?.abort();
  dismissToast();
  concealSecret(); releaseFiles(); state.dirty=false; notice.textContent='';
  if (message.open) message.close();
  message.replaceChildren();
  return ++state.view;
}
const current = view => view===state.view && !!state.user;
function showLogin(text='') {
  state.controller?.abort(); state.epoch++; clearTimeout(state.timer); clearTimeout(state.recheck); beginView();
  clearTimeout(state.warning); $('#expiry').hidden=true; state.absoluteUntil=0;
  Object.assign(state,{csrf:'',user:null,saving:false,page:'',filters:{},controller:null});
  work.replaceChildren(); $('#navigation').replaceChildren(); $('#identity').textContent='';
  $('#admin-shell').hidden=true; $('#login-page').hidden=false;
  loginForm.querySelector('[name=password]').value='';
  loginError.textContent=text; document.title='管理员登录 · CASINO Lab';
}
// 用服务端给出的期限减去经过时间，后台标签页暂停计时后也不会从旧数字继续倒数。
function showCountdown() {
  clearTimeout(state.warning);
  const left=state.expiresAt-Date.now();
  const banner=$('#expiry');
  banner.hidden=left>300000;
  if (!banner.hidden) {
    const limit=state.absoluteUntil>0 && state.absoluteUntil-Date.now()<=300000;
    const label=limit?'即将达到 8 小时上限，请先保存再重新登录':'登录即将到期，请及时保存';
    if ($('#expiry-label').textContent!==label) $('#expiry-label').textContent=label;
    $('#continue-session').hidden=limit;
    const seconds=Math.max(0,Math.ceil(left/1000));
    $('#expiry-time').textContent=Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0');
  }
  if(left>0) state.warning=setTimeout(showCountdown,banner.hidden?left-300000:1000);
}
function scheduleExpiry(identity) {
  clearTimeout(state.timer); clearTimeout(state.recheck);
  state.expiresAt=Math.min(Date.now()+identity.expiresIn*1000,state.absoluteUntil||Infinity);
  showCountdown();
  state.timer=setTimeout(()=>showLogin('登录已过期，请重新登录'),Math.max(0,state.expiresAt-Date.now()));
  // 最后再核对一次其他标签页的操作。轮询只读会话，断网时原有到期时间仍生效。
  if(identity.expiresIn>10) state.recheck=setTimeout(checkSession,Math.min(60000,(identity.expiresIn-10)*1000));
}
$('#continue-session').addEventListener('click',async()=>{
  const epoch=state.epoch, trigger=$('#continue-session');
  trigger.disabled=true;
  try {
    // 先检查跨标签页登录是否已变更。只有主动点击才发起可续闲置期的业务请求。
    if (await checkSession() && epoch===state.epoch) {
      await api('admin/dashboard');
      if(!$('#expiry').hidden) await checkSession();
    } else if(epoch===state.epoch) showToast('未能核对登录状态','请检查网络后重试');
  } catch(e) {report(e,'未能延长登录，请重试');}
  finally {trigger.disabled=false;}
});
async function enter(identity) {
  ++state.epoch;
  state.controller=new AbortController(); state.csrf=identity.csrf;
  state.user=identity.user; scheduleExpiry(identity);
  $('#login-page').hidden=true; $('#admin-shell').hidden=false;
  $('#identity').textContent=identity.user.displayName+'  ▾';
  const nav=$('#navigation'); nav.replaceChildren();
  for (const [page,label] of Object.entries(pages)) {
    if (page==='people' || page==='users') nav.append(el('p',page==='people'?'内容管理':'系统管理'));
    const link=el('a',label,{href:'#/'+page});
    link.prepend(icon(page)); link.addEventListener('click',event=>{ event.preventDefault(); return navigate(page); });
    nav.append(link);
  }
  await navigate(state.nextPage,true);
}
// 只在按住眼睛时显示当前输入框。捕获指针，移出按钮再松开也能恢复遮挡。
let activeSecret=null;
function concealSecret() {
  if (!activeSecret) return;
  activeSecret.input.type='password';
  activeSecret.control.setAttribute('aria-pressed','false');
  activeSecret=null;
}
function holdToReveal(input,control,label) {
  const hint='按住显示'+label;
  control.replaceChildren(icon('eye'));
  control.setAttribute('aria-label',hint);
  control.setAttribute('title',hint+'，松开隐藏');
  control.setAttribute('aria-controls',input.getAttribute('id'));
  control.setAttribute('aria-pressed','false');
  function reveal() {
    concealSecret();
    activeSecret={input,control};
    input.type='text';
    control.setAttribute('aria-pressed','true');
  }
  function hide() { if(activeSecret?.control===control) concealSecret(); }
  control.addEventListener('pointerdown',event=>{
    if(event.button!==0 || event.isPrimary===false) return;
    event.preventDefault();
    control.setPointerCapture?.(event.pointerId);
    reveal();
  });
  for(const type of ['pointerup','pointercancel','lostpointercapture','blur']) control.addEventListener(type,hide);
  control.addEventListener('contextmenu',event=>event.preventDefault());
  control.addEventListener('keydown',event=>{
    if(event.key==='Escape') hide();
    if(event.key!==' ' && event.key!=='Enter') return;
    event.preventDefault();
    if(!event.repeat) reveal();
  });
  control.addEventListener('keyup',event=>{if(event.key===' '||event.key==='Enter') hide();});
}
// 切换应用、浏览器标签或提交表单时，松开事件可能无法送达原按钮。
for (const type of ['blur','pagehide','pointerup','pointercancel']) window.addEventListener(type,concealSecret);
document.addEventListener('visibilitychange',()=>{concealSecret();syncToastClock();});
holdToReveal(loginForm.querySelector('[name=password]'),$('#reveal'),'密码');
const loginButton=loginForm.querySelector('[type=submit]');
localizeValidation(loginForm);
loginForm.addEventListener('input',()=>{loginError.textContent='';});
loginForm.addEventListener('submit',async event=>{
  event.preventDefault();
  if (loginButton.disabled) return;
  concealSecret(); dismissToast(); loginError.textContent=''; loginButton.disabled=true;
  const form=new FormData(loginForm);
  try {
    const result=await api('auth/login','POST',{login:form.get('login').trim(),password:form.get('password')});
    loginForm.querySelector('[name=password]').value='';
    await enter(result);
  } catch (e) {
    if (e.stale) return;
    // 账号或密码错误只在表单内提示。保留账号，清空密码，方便重新输入。
    if (e.code==='invalid_credentials'||e.status===401||e.status===422) {
      showLogin(e.message);
      loginForm.querySelector('[name=password]').focus();
    } else {
      showLogin();
      report(e,'登录失败');
    }
  } finally {loginButton.disabled=false;}
});
// 从工作台直接新增时地址仍是 #/dashboard。点击标志也要检查未保存内容。
$('#dashboard-link').addEventListener('click',event=>{
  if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey) return;
  event.preventDefault();
  return navigate('dashboard',state.page==='dashboard');
});
$('#identity').addEventListener('click',()=>navigate('account'));
$('#logout').addEventListener('click',async()=>{
  if (state.dirty && !confirm('将丢弃尚未保存的内容，确认退出？')) return;
  try { await api('auth/logout','POST'); showLogin(); }
  catch(e) {if (!e.stale) {showLogin('退出请求未确认，请关闭浏览器后重试'); report(e,'退出未确认');}}
});

// 切换页面、返回和编辑均递增 view，迟到的旧请求不能覆盖当前输入。
function pageFromHash() {
  const page=location.hash.slice(2);
  if (page==='profile') return 'people'; // 旧书签统一回到成员列表。
  return Object.hasOwn(pages,page)?page:'dashboard';
}
async function navigate(page,replace=false) {
  if (!state.user) return;
  if (state.saving || (state.dirty && !confirm('尚有未保存的更改，确认离开？'))) {
    history.replaceState(null,'','#/'+state.page); return;
  }
  const view=beginView(); state.page=state.nextPage=page;
  history[replace?'replaceState':'pushState'](null,'','#/'+page);
  document.title=pages[page]+' · CASINO Lab';
  for (const link of $('#navigation').querySelectorAll('a')) {
    if(link.getAttribute('href')==='#/'+page) link.setAttribute('aria-current','page');
    else link.removeAttribute('aria-current');
  }
  work.replaceChildren(muted('正在读取…'));
  try {
    const body=await ({dashboard,homepage,people:()=>listing('people'),publications:()=>listing('publications'),
      assets,users,account:()=>accountForm(false),audit:()=>auditPage(view),trash:()=>trashPage(view)})[page]();
    if (current(view)) {work.replaceChildren(body); work.focus();}
  } catch(e) {
    if (current(view)) {
      work.replaceChildren(heading(pages[page]),button('重新读取',()=>navigate(page,true)));
      report(e,'读取失败');
    }
  }
}
window.addEventListener('hashchange',()=>navigate(pageFromHash(),true));
window.addEventListener('beforeunload',e=>{if(state.dirty){e.preventDefault();e.returnValue='';}});
async function checkSession() {
  if (!state.user) return;
  const epoch=state.epoch;
  try {
    const info=await api('auth/session');
    if(epoch!==state.epoch) return;
    if (info.csrf!==state.csrf || info.user.id!==state.user.id || info.user.version!==state.user.version)
      showLogin('登录状态已改变，请重新登录');
    else {scheduleExpiry(info);return true;}
  } catch(e) {
    // 明确失效由 api 立即退出。短暂断网保留输入，原来的到期计时器仍生效。
    if(e.stale || epoch!==state.epoch) return;
    clearTimeout(state.recheck);
    state.recheck=setTimeout(checkSession,30000);
  }
}
window.addEventListener('focus',checkSession);
window.addEventListener('pageshow',e=>{if(e.persisted) checkSession();});

async function start() {
  state.nextPage=pageFromHash();
  const test=location.protocol==='http:';
  $('#test-mode').hidden=!test; $('#mode-label').textContent=test?'HTTP 测试环境':'';
  loginButton.disabled=true;
  try {await enter(await api('auth/session'));}
  catch (e) {
    if(e.stale) return;
    showLogin();
    if(e.status!==401 && e.code!=='session_invalid') report(e,'无法验证登录状态');
  }
  finally {loginButton.disabled=false;}
}

// 通用表单和列表控件。必填标记与浏览器校验由同一属性决定。
function localizeValidation(form) {
  // 原生校验文案可能跟随操作系统语言。仅为当前错误设置消息，编辑后立即重验。
  form.addEventListener('invalid',event=>{
    const node=event.target, validity=node.validity;
    if(node.name==='alumniSince' && node.validationMessage && validity.customError) return;
    const text=validity.valueMissing?'请填写此必填项':validity.tooShort?'输入内容太短':
      validity.rangeOverflow||validity.rangeUnderflow?'请填写指定范围内的值':
      node.type==='email'?'请输入有效的邮箱地址':node.type==='url'?'请输入完整的网址':
      node.name==='takenAt'?'请填写有效的拍摄年月（YYYY-MM）':
      node.name==='pdfName'?'文件名只能使用英文字母、数字、下划线、连字符或点':'请检查输入格式';
    node.setCustomValidity(text);
  },true);
  for(const type of ['input','change']) form.addEventListener(type,event=>{if(event.target?.name!=='alumniSince') event.target?.setCustomValidity?.('');});
}
function input(name, value='', type='text', attrs={}) {
  const node=el('input','',{name,type,...attrs}); node.value=value??''; return node;
}
function monthInput(name,value,attrs,refresh) {
  const month=input(name,value,'month',{...monthRule,min:'0001-01',...attrs});
  // 原生月份控件可能把无效粘贴静默清空。保留原文，让管理员修正后再提交。
  month.addEventListener('paste',event=>{
    const text=event.clipboardData?.getData('text/plain');
    if(!text || month.type!=='month') return;
    event.preventDefault();
    if(!validMonth.test(text)) month.type='text';
    month.value=text;
    month.setCustomValidity('');
    dirty();refresh?.();
  });
  return month;
}
function select(name, values, value='', label='') {
  const node=el('select','',{name,'aria-label':label||null});
  for (const [key,text] of Object.entries(values)) node.append(el('option',text,{value:key}));
  node.value=value; return node;
}
function field(label, node, required=false, help='') {
  const secret=node.getAttribute('type')==='password';
  const title=el(secret?'label':'span',label,{class:'label'});
  title.append(required?el('b',' *',{class:'required'}):el('small',' 选填'));
  node.required=required;
  const box=el(secret?'div':'label','',{class:'field'});
  if (secret) {
    // 眼睛和输入框分别接收焦点，避免把按钮嵌在输入框的 label 中。
    const id='account-'+node.getAttribute('name'), control=el('button','',{type:'button'});
    node.setAttribute('id',id); title.setAttribute('for',id);
    holdToReveal(node,control,label);
    box.append(title,group('secret',node,control));
  } else box.append(title,node);
  if(help) box.append(el('small',help)); return box;
}
function table(labels,rows,cls='') {
  if (!rows.length) return group('empty',muted('没有符合条件的记录'));
  const grid=el('table','',{class:cls}), head=el('thead'), line=el('tr'), body=el('tbody');
  for (const title of labels) line.append(el('th',title,{scope:'col'}));
  head.append(line);
  for (const row of rows) {
    const tr=el('tr');
    row.forEach((value,i)=>{
      const cell=el('td','',{'data-label':labels[i]});
      if (typeof value==='object' && value) cell.append(value); else cell.textContent=value??'—';
      tr.append(cell);
    });
    body.append(tr);
  }
  grid.append(head,body); return group('table-wrap',grid);
}
function pager(count, page, change) {
  const pages=Math.max(1,Math.ceil(count/25));
  const prev=button('上一页',()=>change(page-1)), next=button('下一页',()=>change(page+1));
  prev.disabled=page<=1; next.disabled=page>=pages;
  return group('pager',muted(`共 ${count} 条 · 第 ${page} / ${pages} 页`),prev,next);
}
function logLabels(resources) {
  // 旧日志只有 ID，新内容日志还会保留操作时的简短名称。
  const labels=new Map();
  for(const [key,items] of Object.entries(resources)) {
    for(const {id,label} of items) labels.set(key+'/'+id,label===id?'未命名资源':label);
  }
  return labels;
}
const logWarnings = data => (data.warnings||[]).map(text=>el('p',text,{class:'warning'}));
function logRows(rows, accounts=[], labels=new Map()) {
  const names=new Map(accounts.map(a=>[a.id,a.displayName]));
  return table(['时间','管理员','操作','对象'],rows.map(r=>{
    const [target,...summary]=(r.target||'').split('|'), [key,ident]=target.split('/');
    const resource=ident && ['people','assets','publications'].includes(key);
    const name=r.targetLabel||summary.join('|')||names.get(target)||labels.get(target)||(resource?pages[key]:'—');
    const operation=({'content.deleted':'删除','content.restored':'恢复'})[r.action];
    const action=resource&&operation?operation+({people:'成员',assets:'资产',publications:'论文'})[key]:actions[r.action];
    return [localDate(r.at),r.actorLabel||names.get(r.actor)||'系统维护',action||'系统操作',name];
  }));
}
async function dashboard() {
  // 数量和最近五条操作由服务器聚合，进入工作台只需这一次请求。
  const logs=await api('admin/dashboard'), counts=logs.counts;
  // 成员与校友共用外框，保留两个独立按钮，方便直接进入对应的筛选列表。
  const peopleStats=group('people-stats'), stats=group('stats',peopleStats);
  peopleStats.setAttribute('role','group');
  peopleStats.setAttribute('aria-label','成员与校友');
  for(const [name,value,key,filter] of [
    ['在组成员',counts.members,'people','current'],['校友',counts.alumni,'people','alumni'],
    ['论文',counts.publications,'publications'],['图片',counts.images,'assets']]) {
    const node=button('',()=>{
      state.filters[key]={status:filter||'',page:1}; state.assetTab='images'; return navigate(key);
    },'stat');
    node.append(group('symbol',icon(key)),group('stat-text',el('span',name),el('strong',value)));
    (key==='people'?peopleStats:stats).append(node);
  }
  return group('stack',heading('工作台',
    button('新增成员',()=>openEditor('people'),'','plus'),
    button('新增论文',()=>openEditor('publications'),'primary','plus')),stats,
    group('card',group('heading',el('h2','最近操作'),button('全部记录',()=>navigate('audit'),'plain')),
      ...logWarnings(logs),logRows(logs.recentActions)),muted('内容保存后即在官网公开。'));
}
function statusText(role, active) {
  return ['phd_student','masters_student','undergraduate'].includes(role) ?
    (active?'在读学生':'已毕业') : (active?'在组':'已离组');
}
function roleName(role) {return role==='faculty'?roles.professor:Object.hasOwn(roles,role)?roles[role]:'历史身份';}
function shortTitle(title) {return el('strong',title,{title,class:'ellipsis'});}
async function removeRow(key,row) {
  const view=state.view, data=row.data;
  const details=key==='people'?
    '\n关联论文：'+(data.publicationIds?.length||0)+' 篇，当前照片：'+(data.portrait?1:0)+' 张。历史照片将随成员一起移入回收站。\n论文和作者署名顺序不变，自动解除成员关联。':
    key==='publications'?'\n论文将从关联成员的个人页面移除。':'';
  if(state.saving || !confirm('确认将“'+nameOf(key,data)+'”移至回收站？'+details+
      '\n记录将立即从官网移除，30 天内可恢复资料和受管附件。')) return;
  state.saving=true;
  try {
    await api(`${contentPath(key)}/${data.id}?version=${row.version}`,'DELETE');
    if(current(view)) await finish('已移至回收站，30 天内可恢复');
  } catch(e) {if(current(view)) report(e,'删除失败');}
  finally {if(current(view)) state.saving=false;}
}
function rowActions(key,row,extra) {
  return group('buttons nowrap',extra,button('编辑',()=>openEditor(key,row)),button('删除',()=>removeRow(key,row),'danger'));
}
async function listing(key) {
  const rows=await records(key), people=key==='people', output=group('results');
  const filters=state.filters[key]??={page:1};
  const search=input('search',filters.q,'search',{placeholder:people?'搜索姓名、英文名或身份':'搜索论文、作者、会议或标签','aria-label':'搜索'});
  const bar=group('toolbar',search);
  function filter(name,label,values) {
    const node=select(name,{'':label,...values},filters[name]||'',label);
    node.addEventListener('change',()=>{filters[name]=node.value; render(1);}); bar.append(node);
  }
  search.addEventListener('input',()=>{filters.q=search.value; render(1);});
  if(people) {
    filter('role','全部身份',roles); filter('status','全部状态',{current:'在组成员',alumni:'校友'});
  } else {
    const years=[...new Set(rows.map(r=>r.data.year))].sort((a,b)=>b-a);
    filter('year','全部年份',Object.fromEntries(years.map(y=>[y,y]))); filter('type','全部类型',types);
    const tags=tagOptions(rows.flatMap(row=>row.data.tags||[]));
    if(!Object.hasOwn(tags,filters.tag)) filters.tag='';
    filter('tag','全部标签',tags);
    filter('pdf','全部文件',{yes:'有 PDF',no:'无 PDF'});
  }
  function render(page) {
    const q=(filters.q||'').trim().toLowerCase();
    const matched=rows.filter(({data:d})=>{
      const status=d.alumniSince?'alumni':'current';
      const text=people?[websiteName(d),d.givenName,d.familyName,d.englishName,roleName(d.role)]:
        [d.title,d.venueName,d.venueShortName,...(d.tags||[]),...d.authors.map(a=>a.name)];
      return text.join(' ').toLowerCase().includes(q) && (!filters.status||status===filters.status) &&
        (!filters.role||d.role===filters.role) && (!filters.tag||d.tags?.some(t=>t.toLowerCase()===filters.tag)) && (!filters.year||String(d.year)===filters.year) &&
        (!filters.type||d.type===filters.type) && (!filters.pdf||!!d.pdfPath===(filters.pdf==='yes'));
    });
    filters.page=Math.min(page,Math.max(1,Math.ceil(matched.length/25)));
    const start=(filters.page-1)*25;
    const values=matched.slice(start,start+25).map(row=>{
      const d=row.data;
      if (!people) return [d.year,group('name',shortTitle(d.title),el('small',[types[d.type],...(d.tags||[])].join(' · '))),
        d.venueShortName||d.venueName||'—',
        d.pdfPath?download(key,d.id):'—',rowActions(key,row)];
      const active=!d.alumniSince;
      return [group('person',d.portrait&&!external(d.portrait)&&row.fileSize!==null?picture(key,d.id):group('avatar',icon('account')),
        group('name',el('strong',memberName(d)),el('small',d.englishName||''))),
        roleName(d.role),badge(statusText(d.role,active),active?'':'dim'),
        d.publicationIds?.length||0,rowActions(key,row)];
    });
    output.replaceChildren(table(people?['姓名','身份','状态','论文','操作']:['年份','标题','会议 / 期刊','PDF','操作'],values,key),
      pager(matched.length,filters.page,render));
  }
  render(filters.page||1);
  return group('stack',heading(pages[key],button(people?'新增成员':'新增论文',()=>openEditor(key),'primary','plus')),
    group('card',bar,output));
}

// 表单只在保存请求期间锁定；无效响应、冲突和网络错误不会销毁输入。
async function finish(text,page=state.page) {
  state.dirty=state.saving=false;
  const epoch=state.epoch;
  await navigate(page,true);
  if (state.user && state.epoch===epoch && state.page===page) notice.textContent=text;
}
function editor(title,back,saveLabel,submit,row=null) {
  const form=el('form','',{method:'post',class:'editor'}), fields=el('fieldset'), error=el('p','',{class:'error',role:'alert'});
  localizeValidation(form);
  const view=state.view;
  const save=el('button',saveLabel,{type:'submit',class:'primary'});
  let confirmDuplicate=false;
  const cancel=()=>navigate(back,true);
  const dates=row?.updated ? group('editor-dates muted',
    el('span','创建于 '+localDate(row.created.at)),el('span','上次更新 '+localDate(row.updated.at))) : null;
  const footer=group('sticky',dates,error,group('buttons',button('取消',cancel),save));
  const sections=group('stack'); fields.append(sections,footer); form.append(fields);
  form.addEventListener('input',()=>state.dirty=true);
  form.addEventListener('change',()=>state.dirty=true);
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    if(!current(view)||state.saving||save.disabled) return;
    state.cancelAuthorDrag?.();
    concealSecret(); dismissToast();
    for (const item of form.querySelectorAll('small')) if (item.getAttribute('class')==='error field-error') item.remove();
    for (const item of form.querySelectorAll('[name]')) item.removeAttribute('aria-invalid');
    error.textContent='';
    // fieldset 只锁定表单控件，富文本区需单独锁定，避免保存期间继续输入而丢失修改。
    const editable=form.querySelector('[contenteditable=true]');
    try {
      state.saving=true; fields.disabled=true;
      editable?.setAttribute('contenteditable','false');
      // 只有全部成功才返回提示并离开。取消确认或批量上传部分失败时保留表单供用户继续操作。
      const result=await submit(confirmDuplicate);
      if(current(view)&&result) await finish(result,back);
    } catch(e) {
      if(!current(view)) return;
      fields.disabled=false;
      // 新建账号和修改密码也只用表单红字，密码校验失败不展示诊断信息。
      const key=e.fields?.[0]?.at(-1);
      if(['password','currentPassword','newPassword','confirmPassword'].includes(key)||
          e.code==='wrong_password'||e.code==='password_matches_login') {
        error.textContent=e.message;
        const input=Array.from(form.querySelectorAll('input')).find(n=>n.getAttribute('name')===key);
        if(input) {
          input.setAttribute('aria-invalid','true'); input.focus();
          input.addEventListener('input',()=>{error.textContent='';input.removeAttribute('aria-invalid');},{once:true});
        }
      } else if(e.code==='pdf_duplicate') {
        confirmAction('可能重复上传',e.message,'确认继续保存',()=>{
          if(!current(view)) return;
          // 只确认弹窗触发的这一次提交。取消、校验失败或稍后换文件时仍须核对。
          confirmDuplicate=true;
          try {form.requestSubmit();} finally {confirmDuplicate=false;}
        });
      } else if(e.code==='pdf_name_taken'&&e.suggestion) {
        confirmAction('文件名称已存在',e.message+'。建议改为 '+e.suggestion,'使用建议名称',()=>{
          const input=form.querySelector('[name=pdfName]');
          input.value=e.suggestion.replace(/\.pdf$/i,'');
          input.dispatchEvent(new Event('input',{bubbles:true})); form.requestSubmit();
        });
      } else if(e.review) {
        reviewChanges(e.review,form,view);
      } else if(e.code==='paper_link_conflict' && e.locate) {
        error.textContent='已取消冲突项，尚未保存。请核对后再次保存。';
        e.locate();
      } else {
        if(e.status===429||e.status>=500||e.status===0||e.uncertain)
          error.textContent=e.message;
        report(e,'保存失败',form);
      }
    } finally {
      if(current(view)) {
        fields.disabled=false; state.saving=false;
        editable?.setAttribute('contenteditable','true');
      }
    }
  });
  return {sections,save,box:group('stack',heading(title,button('返回',cancel)),form)};
}
async function homepage() {
  const {version,data,preview}=await api('admin/homepage');
  const response=await fetch('/preview/lab.html',{signal:state.controller.signal,cache:'no-store'});
  if(!response.ok) throw issue('无法读取官网预览');
  const template=await response.text();
  const {box,sections}=editor('页面文字','homepage','保存并公开',async()=>{
    frame.inert=true;
    try {
      await api('admin/homepage','PUT',{version,data});
      return '网站文字已保存并公开';
    } finally {
      frame.inert=false;
    }
  });
  const frame=el('iframe','',{title:'官网预览',class:'site-preview'});
  const pages={home:'首页',member:'成员',publications:'论文',news:'新闻',contact:'联系'};
  const tabs=group('tabs');
  function select(path) {
    state.copyPage=path;
    tabs.replaceChildren();
    for(const [key,name] of Object.entries(pages)) {
      const active=key===path.split('/')[0];
      const tab=button(name,()=>frame.labPreview.navigate?.(key),active?'selected':'plain');
      tab.setAttribute('aria-pressed',String(active));
      tabs.append(tab);
    }
  }
  // 只给同源预览传递公开数据和文字草稿，保存仍经过后台原有表单。
  frame.labPreview={preview,data,path:state.copyPage,select,change:dirty};
  frame.srcdoc=template.replaceAll('="./','="/preview/');
  select(state.copyPage);
  sections.append(tabs,frame);
  return box;
}

function dirty(){state.dirty=true;}

// 只有把手接管指针，让署名输入、成员选择和触屏滚动保持原来的操作方式。
function authorHandle(list,index,count,move) {
  const hint='拖动调整署名顺序，也可用上下方向键移动';
  const handle=el('button','',{type:'button',class:'author-handle',title:hint,
    'aria-label':'第 '+(index+1)+' 位作者，共 '+count+' 位。'+hint,'aria-keyshortcuts':'ArrowUp ArrowDown Home End'});
  handle.append(icon('grip'),el('span',index+1));
  handle.disabled=count<2;
  handle.addEventListener('keydown',event=>{
    if(state.saving||state.cancelAuthorDrag||event.isComposing) return;
    const target={ArrowUp:index-1,ArrowDown:index+1,Home:0,End:count-1}[event.key];
    if(!Number.isInteger(target)) return;
    event.preventDefault();
    move(index,target,true);
  });
  handle.addEventListener('pointerdown',event=>{
    if(handle.disabled||state.saving||state.cancelAuthorDrag||event.button!==0||!event.isPrimary) return;
    event.preventDefault();
    state.memberPicker?.close();
    handle.focus({preventScroll:true});
    handle.setPointerCapture(event.pointerId);
    const rows=Array.from(list.children), rects=rows.map(row=>row.getBoundingClientRect());
    const row=rows[index], origin=rects[index], gap=rects[1].top-rects[0].bottom;
    const start=event.clientY+window.scrollY, last=rects[count-1];
    const listeners=new AbortController(), options={signal:listeners.signal};
    let y=event.clientY, target=index, frame=0, dragging=false;

    // 只预览位移，不交换表单控件。按实际行高跨过相邻行的中点，兼容展开候选和长姓名。
    function preview() {
      const dy=Math.max(rects[0].top-origin.top,Math.min(last.bottom-origin.bottom,y+window.scrollY-start));
      if(!dragging) {
        if(Math.abs(dy)<5) return;
        dragging=true;
        row.setAttribute('data-dragging','true');
        list.setAttribute('data-sorting','true');
      }
      row.style.transform='translateY('+dy+'px)';
      let next=index;
      while(next<count-1&&origin.bottom+dy>rects[next+1].top+rects[next+1].height/2) next++;
      while(next>0&&origin.top+dy<rects[next-1].bottom-rects[next-1].height/2) next--;
      if(next===target) return;
      target=next;
      rows.forEach((other,i)=>{
        if(i===index) return;
        const shift=i>index&&i<=target?-1:i<index&&i>=target?1:0;
        other.style.transform=shift?'translateY('+shift*(origin.height+gap)+'px)':'';
      });
    }
    // 靠近视口边缘时滚动长列表，底部预留保存栏的空间。
    function scroll() {
      const speed=y<64?y-64:Math.max(0,y-window.innerHeight+100);
      const before=window.scrollY;
      if((speed<0&&target>0)||(speed>0&&target<count-1)) window.scrollBy(0,Math.max(-16,Math.min(16,speed/4)));
      frame=0;
      if(before!==window.scrollY) {
        preview();
        frame=requestAnimationFrame(scroll);
      }
    }
    function finish(commit) {
      listeners.abort();
      state.cancelAuthorDrag=null;
      if(frame) cancelAnimationFrame(frame);
      if(handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId);
      list.removeAttribute('data-sorting');
      row.removeAttribute('data-dragging');
      for(const item of rows) item.style.transform='';
      if(commit&&dragging) move(index,target);
    }
    const cancel=()=>finish(false);
    state.cancelAuthorDrag=cancel;
    handle.addEventListener('pointermove',e=>{
      if(e.pointerId!==event.pointerId) return;
      y=e.clientY;preview();
      if(dragging&&!frame) frame=requestAnimationFrame(scroll);
    },options);
    handle.addEventListener('pointerup',e=>{
      if(e.pointerId!==event.pointerId) return;
      y=e.clientY;preview();finish(true);
    },options);
    for(const type of ['pointercancel','lostpointercapture']) handle.addEventListener(type,e=>{
      if(e.pointerId===event.pointerId) cancel();
    },options);
    handle.addEventListener('keydown',e=>{if(e.key==='Escape') cancel();},options);
    handle.addEventListener('blur',cancel,options);
    window.addEventListener('blur',cancel,options);
    window.addEventListener('resize',cancel,options);
  });
  return handle;
}

// 排序只移动整条作者记录，保留署名、成员关联和未确认的候选。保存按此数组的顺序提交。
function repeated(items, make, label, sortable=false, changed=()=>{}) {
  const list=group(sortable?'stack compact author-list':'stack compact');
  let entries=[];
  function move(from,to,keyboard=false) {
    if(state.saving||from===to||!entries[to]) return;
    const [entry]=entries.splice(from,1);
    entries.splice(to,0,entry);
    render();dirty();changed('order');
    const row=list.children[to];
    row.querySelector('[class=author-handle]').focus({preventScroll:true});
    if(keyboard) row.scrollIntoView?.({block:'nearest'});
  }
  function render() {
    if(sortable) state.cancelAuthorDrag?.();
    list.replaceChildren(...entries.map((entry,i)=>{
      const controls=group('buttons nowrap');
      controls.append(button('移除',()=>{entries.splice(i,1);render();dirty();changed();},'mini danger'));
      return group('repeat-row',sortable&&authorHandle(list,i,entries.length,move),entry.box,controls);
    }));
  }
  // 批量插入只重排一次，保留已填写行的控件、关联和搜索条件。
  function add(values,keep) {
    const added=values.map(make);
    if(keep) entries=entries.filter(entry=>keep(entry.read()));
    entries.push(...added);
    render();dirty();changed();
    return added;
  }
  // 整组替换仅用于初始值和文件预填，不把程序写入当成用户对行的增删。
  function replace(values) {
    entries.splice(0,entries.length,...values.map(make));
    render();
  }
  replace(items);
  return {box:group('stack compact',list,group('buttons',button(label,()=>add([{}]),'','plus'))),
    read:()=>entries.map(e=>e.read()),add,replace};
}
// 同一标签只建议第一种拼写，保留原有输入次序。
function tagOptions(values) {
  const entries=new Map();
  for(const value of values) if(value.trim()&&!entries.has(value.trim().toLowerCase()))
    entries.set(value.trim().toLowerCase(),value.trim());
  return Object.fromEntries(entries);
}
function tagEditor(initial, suggestions=null) {
  const tags=[...initial], chips=group('chips'), paper=suggestions!==null;
  const tag=input(paper?'tag':'interest','','text',{placeholder:paper?'输入标签后按回车':'输入研究方向后按回车',
    maxlength:500,'aria-label':paper?'论文标签':'研究方向'});
  const list=paper?el('datalist','',{id:'known-paper-tags'}):null;
  if(list) {
    tag.setAttribute('list','known-paper-tags');
    for(const value of Object.values(tagOptions(suggestions))) list.append(el('option','',{value}));
  }
  function refresh(){chips.replaceChildren(...tags.map((text,i)=>button(text+'  ×',()=>{tags.splice(i,1);refresh();dirty();},'tag')));}
  function add(){
    const value=tag.value.trim();
    if(value&&!tags.some(t=>paper?t.toLowerCase()===value.toLowerCase():t===value)) tags.push(value);
    tag.value='';refresh();dirty();
  }
  tag.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault(); add();}});
  refresh();
  return {box:group('stack compact',group('inline',tag,button('添加',add)),list,chips),read:()=>{if(tag.value.trim()) add();return tags;}};
}

// 文件只在浏览器中排队，点击保存后才创建 multipart 请求。清理预览时一并释放内存。
const maxFile=10*1024*1024;
function dropzone(pdf,onPick,multiple=false) {
  const accept=pdf?'.pdf':'.jpg,.jpeg,.png,.webp,.svg';
  const picker=el('input','',{type:'file',name:'file',accept,'aria-label':pdf?'选择 PDF':'选择图片'});
  picker.multiple=multiple;
  const title=pdf?'拖放 PDF 到这里，或点击选择文件':'拖放图片到这里，或点击选择图片';
  const hint=(pdf?'支持 PDF':'支持 JPG、JPEG、PNG、WebP、SVG')+' · 每个文件不超过 10 MiB'+
    (multiple?' · 最多选择 10 张':' · 单个文件');
  const zone=el('label','',{class:'dropzone'});
  zone.append(icon('upload'),el('strong',title),el('small',hint),picker);
  function pick(files) {
    if(state.saving||!files.length) return;
    const selection=Array.from(files);
    if(selection.length>(multiple?10:1)) return showToast('选择数量超限',multiple?'每次最多选择 10 张图片':'请只选择一个文件');
    for(const file of selection) {
      const ext=file.name.slice(file.name.lastIndexOf('.')).toLowerCase();
      if(!accept.split(',').includes(ext)) return showToast('格式不支持',file.name+'。'+hint);
      if(!file.size||file.size>maxFile) return showToast('文件大小不符合要求',file.name+' 为空或超过 10 MiB，请重新选择。');
    }
    onPick(selection);
  }
  picker.addEventListener('change',()=>{pick(picker.files);picker.value='';});
  for(const name of ['dragover','dragleave','drop']) zone.addEventListener(name,e=>{
    e.preventDefault();zone.setAttribute('data-drag',String(name==='dragover'));
    if(name==='drop') pick(e.dataTransfer.files);
  });
  return zone;
}
function previewFile(file) {
  const url=URL.createObjectURL(file); state.urls.add(url);
  return el('img','',{src:url,class:'thumb'});
}
function attachPicker(key,row,restore,pdf,onChange=()=>{}) {
  const data=row?.data||{};
  const old=key==='publications'?data.pdfPath:data.url;
  // 取消本次选择会回到旧文件。只有明确点击“移除文件”才用 clear 表示保存时解除关联。
  const item=group('selection'), selection={file:null,restore,clear:false};
  let preview;
  function redraw() {
    if(preview) {URL.revokeObjectURL(preview.src);state.urls.delete(preview.src);preview=null;}
    const file=selection.file, saved=selection.restore;
    item.replaceChildren();
    if(selection.clear) {
      item.append(muted('保存后移除原文件'),button('撤销',()=>{selection.clear=false;dirty();redraw();}));
    } else if(file||saved||old) {
      const name=file?.name||saved?.name||(pdf?filename(old):'当前图片');
      if(file&&!pdf) preview=previewFile(file);
      const missing=!file&&!saved&&row?.fileSize===null&&!external(old);
      const image=pdf?icon('publications'):preview||(saved?picture('trash',saved.id):
        missing||external(old)?icon('assets'):picture(key,data.id));
      const status=file?'已选择，等待保存':saved?'已选择，等待恢复':missing?'未找到原文件，请重新选择':external(old)?'外部图片':'已保存';
      item.append(image,group('file-info',el('strong',name),el('small',status+' · '+sizeText(file?.size??saved?.size??row?.fileSize))));
      if(!file&&!saved&&!missing&&pdf) item.append(download(key,data.id));
      if(file||saved||key!=='assets') item.append(button(file||saved?'取消选择':'移除文件',()=>{
        selection.clear=!(file||saved);selection.file=selection.restore=null;dirty();redraw();
      },'danger'));
    }
    onChange(selection);
  }
  const zone=dropzone(pdf,([file])=>{Object.assign(selection,{file,restore:null,clear:false});dirty();redraw();});
  redraw();
  return {box:group('stack compact',zone,item),selection};
}
function bodyFor(data,row,selection={},pdfName='',paperLinks=[]) {
  // 普通编辑沿用 JSON。上传、恢复和改名把同一份数据连同版本放进表单，一次提交。
  const payload={data,version:row?.version??null};
  if(paperLinks.length) payload.paperLinks=paperLinks;
  if(!selection.file&&!selection.restore&&!pdfName) return payload;
  const form=new FormData();
  form.set('payload',JSON.stringify(payload));
  if(selection.file) form.set('file',selection.file);
  if(selection.file&&selection.confirmDuplicate) form.set('confirmDuplicate','true');
  if(selection.restore) form.set('restoreId',selection.restore.id);
  if(pdfName) form.set('pdfName',pdfName);
  return form;
}
const editLabels={familyName:'姓氏',givenName:'名字',englishName:'英文名',role:'身份',alumniSince:'毕业／离组年月',
  bioMarkdown:'个人简介',interests:'研究方向',links:'个人链接',publicEmail:'公开邮箱',portrait:'个人照片',
  title:'标题',year:'年份',authors:'作者和关联',tags:'标签',type:'论文类型',venueName:'会议 / 期刊名称',
  venueShortName:'简称',sourceUrl:'来源网址',pdfPath:'论文 PDF',metadata:'资源信息',url:'资源地址'};
const sameValue=(a,b)=>JSON.stringify(a??null)===JSON.stringify(b??null);
function reviewChanges({row,latest,draft,mediaKey,fileLabel},form,view) {
  // 仅在明确核对后借用最新版本提交一次。取消或再次冲突都保留原表单和已选文件。
  const choices=[], list=group('stack compact');
  const display=value=>typeof value==='object'&&value ? JSON.stringify(value,null,2) : String(value??'（空）');
  for(const key of Object.keys(draft)) {
    const before=row.data[key], remote=latest.data[key], local=draft[key], file=mediaKey===key&&fileLabel;
    if (sameValue(before,remote) || (!file&&sameValue(local,remote))) continue;
    const both=file||!sameValue(before,local);
    const control=select('resolution',{'':'请选择要保留的内容',remote:'保留最新内容',local:'使用我的输入'},
      both?'':'remote',editLabels[key]||key);
    list.append(group('review-field',el('strong',editLabels[key]||key),
      el('p','我的输入'),el('pre',file||display(local)),el('p','最新内容'),el('pre',display(remote)),control));
    choices.push({key,control});
  }
  const submit=button('核对后保存',()=>{
    if(!current(view)) return;
    const empty=choices.find(c=>!c.control.value);
    if(empty) {empty.control.setAttribute('aria-invalid','true');empty.control.focus();return;}
    const keep=choices.filter(c=>c.control.value==='remote').map(c=>c.key);
    row.resolution={latest,keep,mediaKey};
    message.close();
    try {form.requestSubmit();} finally {delete row.resolution;}
  },'primary');
  message.replaceChildren(el('h2','其他管理员已修改这条记录',{id:'message-title'}),
    muted('仅列出服务器已变更且与当前输入不同的字段。未修改的字段默认保留最新内容。'),
    list,group('buttons end',button('返回修改',()=>message.close()),submit));
  message.showModal();
}
async function submitContent(key,data,row,selection,pdfName,paperLinks) {
  const view=state.view, path=contentPath(key), ident=key+'/'+data.id;
  const getLatest=async()=>{
    const items=await records(key,'?id='+encodeURIComponent(data.id));
    if(!current(view)) throw {stale:true};
    return items.find(item=>item.data.id===data.id);
  };
  const resolution=row?.resolution;
  const mediaKey={people:'portrait',publications:'pdfPath',assets:'url'}[key];
  const fileLabel=selection?.file?.name||selection?.restore?.name||(selection?.restore?'已选历史照片':pdfName);
  // 再次冲突时仍对照屏幕上的原输入。上次选择保留的远端值不能掩盖下一轮差异。
  const draft=data;
  let base=row;
  if(resolution) {
    data={...data};
    base=resolution.latest;
    for(const field of resolution.keep) data[field]=base.data[field];
    if(resolution.keep.includes(resolution.mediaKey)) {selection={};pdfName='';}
  }
  async function reconcile(error) {
    let latest;
    try {latest=await getLatest();}
    catch(e) {
      if(e.stale) throw e;
      error.message='暂时无法核对保存结果。输入已保留，重试时会先查询记录。';
      throw error;
    }
    if(!row && latest) {
      error.message='该编号已保存，请返回列表核对。已停止重复新增。';
      throw error;
    }
    if(row && (!latest||row.created?.at!==latest.created?.at)) {
      error.message+='。原记录已删除或更换，请保留输入并返回列表核对。';
      throw error;
    }
    if(row && latest.version!==base.version) {
      error.review={row,latest,draft,mediaKey,fileLabel};
      throw error;
    }
    state.uncertain.delete(ident);
  }
  if(state.uncertain.has(ident)) await reconcile(Object.assign(issue('请核对上次保存结果'),{uncertain:true}));
  let result;
  try {
    result=await api(path+(row?'/'+data.id:''),row?'PUT':'POST',bodyFor(data,base,selection,pdfName,paperLinks));
  } catch(e) {
    if(!current(view)||e.stale) throw e;
    if(e.code==='version_conflict' && row) await reconcile(e);
    else if(!e.status||e.status>=500||e.status<300||e.code==='record_exists') {
      state.uncertain.add(ident);
      e.uncertain=true;
      await reconcile(e);
      e.message='未发现本次写入，输入已保留。请检查网络后再次保存。';
    }
    throw e;
  }
  const file=selection?.file;
  if(file&&result.fileSize!=null) {
    const reduction=Math.max(0,100*(1-result.fileSize/file.size)).toFixed(1);
    const name=key==='publications'?filename(result.data.pdfPath):file.name;
    return `${name} 上传成功 · ${sizeText(file.size)} → ${sizeText(result.fileSize)}${file.name.toLowerCase().endsWith('.pdf')?' · 节省 '+reduction+'%':''}`;
  }
  return selection?.restore?(key==='people'?'已选用历史照片':'文件已恢复并关联'):'已保存';
}

// 两个方向共用全名规则。单独的姓氏、缩写不参与自动勾选。
function authorNames({givenName='',englishName='',familyName=''},initials=false) {
  const result=new Set(), parts=[givenName,englishName,englishName&&englishName+' '+givenName];
  for(let part of parts) {
    if(!authorKey(part)||!authorKey(familyName)) continue;
    if(initials) part=part.trim().split(/\s+/).map(word=>Array.from(word)[0]).join('');
    result.add(authorKey(part+familyName)); result.add(authorKey(familyName+part));
  }
  return result;
}
async function matchReferences(allowLegacy=false) {
  let references;
  try {references=await api('admin/references?for=person-match');}
  catch(e) {
    // 网关先切换的短窗口里，旧 API 还不认识此用途。原新增流程仍可单独保存成员。
    if(allowLegacy && e.status===422) return null;
    throw e;
  }
  const {publications}=references;
  if(publications.some(p=>!Number.isSafeInteger(p.version)||!Array.isArray(p.slots)))
    throw issue('论文参考资料不完整，请重新读取');
  return publications;
}
function paperMatches(fields,papers,save) {
  const view=state.view, list=group('stack compact'), summary=el('p','',{role:'status',class:'muted'});
  const box=card('关联已有论文',summary,list);
  const choices=new Map(), conflicts=new Map();
  let rows=[], reviewed=false;
  const selected=()=>rows.filter(r=>r.check.checked&&!r.check.disabled);
  function count() {
    const n=selected().length;
    summary.textContent=reviewed?'已取消冲突项的勾选，本次尚未保存。请核对后再次保存。':
      rows.length?'已选 '+n+' 篇。仅预选唯一匹配的完整姓名，保存时保留论文原署名和顺序。':'未找到可关联的署名。';
    save.textContent=n?'保存成员并关联 '+n+' 篇':reviewed?'仅保存成员':'保存';
  }
  function render() {
    const person=Object.fromEntries(fields.map(node=>[node.getAttribute('name'),node.value.trim()]));
    const full=authorNames(person), short=authorNames(person,true);
    const ready=!!(authorKey(person.familyName)&&authorKey(person.givenName));
    box.hidden=!ready&&!reviewed;
    rows=[]; list.replaceChildren();
    // 以论文 ID 而非行号保留人工选择。发生冲突后，新增候选必须显式勾选。
    const seen=new Set();
    function candidate(paper,slot,manual) {
      const {id,version}=paper, {index,proof,name}=slot;
      const check=input('paperLink',id,'checkbox');
      check.checked=choices.has(id)?choices.get(id)===proof:!reviewed&&!manual;
      const detail='第 '+(index+1)+' 位 · '+name;
      const label=el('label','',{class:'paper-match'});
      label.append(check,group('stack compact',el('strong',paper.year+' · '+paper.label),
        el('span',detail),manual&&el('small','请核对署名后手动选择')));
      check.addEventListener('change',()=>{
        choices.set(id,check.checked?proof:null);
        for(const r of rows) if(r.link.id===id&&r.check!==check) r.check.checked=false;
        dirty();count();
      });
      rows.push({check,link:{id,version,index,proof},paper,detail});
      list.append(label);
    }
    for(const paper of papers) {
      const problem=conflicts.get(paper.id);
      if(problem) {list.append(problem);seen.add(paper.id);}
      if(!ready) continue;
      const matches=paper.slots.filter(s=>full.has(authorKey(s.name))||short.has(authorKey(s.name)));
      for(const slot of matches) candidate(paper,slot,slot.ambiguous||matches.length>1||!full.has(authorKey(slot.name)));
    }
    for(const [id,problem] of conflicts) if(!seen.has(id)) list.append(problem);
    count();
  }
  for(const node of fields) for(const event of ['input','change']) node.addEventListener(event,render);
  render();
  async function submit(data,selection) {
    const batch=selected();
    try {return await submitContent('people',data,null,selection,'',batch.map(r=>r.link));}
    catch(e) {
      if(e.code!=='paper_link_conflict'||!current(view)) throw e;
      reviewed=true;
      const rejected=new Map((e.fields||[]).filter(p=>p[0]==='paperLinks').map(p=>[p[1],p[2]]));
      const failed=new Set();
      for(const [i,r] of batch.entries()) {
        if(!rejected.has(i)) {choices.set(r.link.id,r.link.proof);continue;}
        failed.add(r.link.id);
        choices.set(r.link.id,null);
        const reason={missing:'论文已删除',occupied:'原位置已关联其他成员',changed:'署名、位置或候选已变化'}[rejected.get(i)];
        const check=input('excludedPaper',r.link.id,'checkbox'); check.disabled=true;
        const note=group('paper-match conflict',check,group('stack compact',el('strong',r.paper.label),
          el('span','原署名 · '+r.detail),el('small',reason||'请重新核对')));
        note.setAttribute('tabindex','-1');
        conflicts.set(r.link.id,note);
      }
      if(!failed.size) throw e;
      // 只刷新被拒的论文，避免静默替换其他勾选的校验摘要。断网仍能保留原表单。
      let fresh=[];
      try {fresh=await matchReferences();}
      catch(refresh) {
        if(!current(view)||refresh.stale) throw refresh;
        showToast('未能刷新冲突项','冲突项已排除。其他勾选和已选照片仍保留。');
      }
      if(!current(view)) throw {stale:true};
      const latest=new Map(fresh.map(p=>[p.id,p]));
      for(const r of batch) {
        if(!failed.has(r.link.id)) continue;
        const now=latest.get(r.link.id)?.slots.find(s=>s.index===r.link.index);
        const before=r.paper.slots.find(s=>s.index===r.link.index);
        if(now && now.name!==before.name)
          conflicts.get(r.link.id).querySelector('div').append(el('span','现第 '+(now.index+1)+' 位 · '+now.name));
      }
      papers=papers.map(p=>failed.has(p.id)?latest.get(p.id)||{...p,slots:[]}:p);
      render();
      const first=conflicts.get(failed.values().next().value);
      e.locate=()=>{first.focus();first.scrollIntoView?.({block:'center'});};
      throw e;
    }
  }
  return {box,submit};
}

// 身份独立于在组状态，清空毕业或离组年月即可恢复在组。
function personEditor({sections:section,save},row,refs) {
  const d=row?.data||{};
  const family=input('familyName',d.familyName), given=input('givenName',d.givenName);
  const english=input('englishName',d.englishName,'text',{placeholder:'可留空'});
  family.addEventListener('blur',()=>{family.value=family.value.trim().toUpperCase();});
  const email=input('publicEmail',d.publicEmail,'email');
  const month=monthInput('alumniSince',d.alumniSince,{max:labMonth(),
    id:'alumni-since','aria-describedby':'alumni-since-error'},showDate);
  const role=select('role',{'':'请选择身份',...roles},d.role==='faculty'?'professor':d.role||'');
  const status=el('span','',{role:'status',class:'member-status'});
  const monthLabel=el('label','毕业／离组年月',{for:'alumni-since',class:'label'});
  monthLabel.append(el('small',' 选填'));
  const monthError=el('small','',{id:'alumni-since-error',class:'error','aria-live':'polite'});
  const clearMonth=button('清空',()=>{month.value='';dirty();showDate();month.focus();},'plain');
  clearMonth.setAttribute('aria-label','清空毕业／离组年月');
  // 月份输入在部分浏览器退化成文本。跨月或标签页休眠后也按服务器时钟重新检查。
  function dateError(){
    month.max=labMonth();
    if(month.validity?.badInput || (month.value && !validMonth.test(month.value)))
      return '请填写有效的毕业或离组年月';
    return month.value>month.max?'毕业／离组年月不能晚于当前月份':'';
  }
  function showDate(){
    const error=dateError();
    month.setCustomValidity(error);
    month.setAttribute('aria-invalid',String(!!error));
    // 状态只在身份和年月有效时显示。错误留在月份字段下方，避免误示为已毕业。
    const text=role.value&&!error?statusText(role.value,!month.value):'';
    if(status.textContent!==text) status.textContent=text;
    status.setAttribute('class',month.value?'member-status former':'member-status');
    if(monthError.textContent!==error) monthError.textContent=error;
    clearMonth.hidden=!month.value&&!month.validity?.badInput;
    return error;
  }
  function refreshMonth(){
    showDate();
    const now=Date.now()+serverOffset+8*3600000, date=new Date(now);
    const next=Date.UTC(date.getUTCFullYear(),date.getUTCMonth()+1,1);
    state.monthTimer=setTimeout(refreshMonth,Math.min(next-now+1,86400000));
  }
  for(const event of ['input','change','focus']) month.addEventListener(event,showDate);
  const form=section.closest?.('form')||section;
  for(const event of ['click','keydown']) form.addEventListener(event,showDate,true);
  role.addEventListener('change',showDate);
  refreshMonth();
  const profile=memberProfile(row,refs?.portraitHistory||[]), interests=tagEditor(d.interests||[]);
  const links=repeated(d.links||[],item=>{
    const text=input('label',item.label), url=input('url',item.url,'text',
      {inputmode:'url',maxlength:2048,placeholder:'https:// 或 /assets/…'});
    return {box:group('grid two',field('链接名称',text,true),field('网址',url,true)),
      read:()=>({label:text.value.trim(),url:url.value.trim()})};
  },'添加链接');
  const matches=row||!refs?null:paperMatches([family,given,english],refs,save);
  section.append(card('基本信息',group('grid two',field('姓氏',family,true),field('名字',given,true),
    field('英文名',english),field('公开邮箱',email))));
  if(matches) section.append(matches.box);
  else if(!row) section.append(muted('当前接口暂不支持匹配旧论文。本次仅保存成员，更新后可在论文中关联。'));
  section.append(group('card',group('identity-heading',el('h2','成员身份'),status),
      group('grid two identity-fields',field('身份',role,true),
        group('field',group('month-heading',monthLabel,clearMonth),month,monthError))),profile.box,
    card('研究方向 · 选填',interests.box),card('个人链接 · 选填',links.box));
  if(row) {
    const lookup=new Map(refs.publications.map(p=>[p.id,p.label]));
    section.append(card('关联论文',muted('由论文中的作者关联自动生成。'),
      ...(d.publicationIds||[]).map(id=>el('p',lookup.get(id)||'未找到论文'))));
  }
  return id=>{
    if(!Object.hasOwn(roles,role.value)) throw issue('请选择一个身份','role');
    const error=showDate();
    if(error) throw issue(error,'alumniSince');
    const {bioMarkdown,portrait,selection}=profile.read();
    const data={id,familyName:family.value.trim().toUpperCase(),givenName:given.value.trim(),
      englishName:english.value.trim()||null,role:role.value,
      alumniSince:month.value||null,publicEmail:email.value.trim()||null,
      portrait,bioMarkdown:bioMarkdown.trim()?bioMarkdown:null,links:links.read(),interests:interests.read()};
    return matches?matches.submit(data,selection):submitContent('people',data,row,selection);
  };
}

// 成员简介和官网的 inlineMarkdown 使用同一组链接规则。展示时只构建文本和已知标签。
function safeProfileLink(value) {
  const raw = String(value || '').trim();
  if (!raw || /[\u0000-\u0020\u007f]/.test(raw)) return '';
  try {
    const url = new URL(raw);
    if (!['http:', 'https:', 'mailto:'].includes(url.protocol) || url.username || url.password) return '';
    if (url.protocol === 'mailto:' && (!url.pathname || url.pathname.startsWith('//'))) return '';
    return url.href;
  } catch { return ''; }
}

function renderProfileMarkdown(markdown, target) {
  const doc = target.ownerDocument;
  const punctuation = /[!"#$%&'()*+,\-./:;<=>?@[\\\]^_`{|}~]/;
  function closing(text, token, start) {
    for (let i = start; i < text.length; i++) {
      if (text[i] === '\\' && punctuation.test(text[i + 1] || '')) { i++; continue; }
      if (text.startsWith(token, i)) return i;
    }
    return -1;
  }
  function inline(text, parent, allowLinks = true) {
    let buffer = '';
    const flush = () => { if (buffer) { parent.append(doc.createTextNode(buffer)); buffer = ''; } };
    for (let i = 0; i < text.length;) {
      if (text[i] === '\\' && punctuation.test(text[i + 1] || '')) {
        buffer += text[i + 1]; i += 2; continue;
      }
      if (text[i] === '\n') { flush(); parent.append(doc.createElement('br')); i++; continue; }
      if (text.startsWith('**', i)) {
        const end = closing(text, '**', i + 2);
        if (end > i + 2) {
          flush(); const strong = doc.createElement('strong');
          inline(text.slice(i + 2, end), strong, allowLinks); parent.append(strong);
          i = end + 2; continue;
        }
      }
      if (allowLinks && text[i] === '[') {
        const end = closing(text, ']', i + 1);
        if (end > i + 1 && text[end + 1] === '(') {
          let cursor = end + 2, depth = 1, destination = '';
          while (cursor < text.length && depth) {
            const char = text[cursor++];
            if (char === '\\' && punctuation.test(text[cursor] || '')) { destination += text[cursor++]; continue; }
            if (char === '(') depth++;
            if (char === ')' && --depth === 0) break;
            if (char !== ')' || depth) destination += char;
          }
          if (!depth) {
            flush(); const href = safeProfileLink(destination);
            if (href) {
              const anchor = doc.createElement('a');
              anchor.setAttribute('href', href); anchor.setAttribute('rel', 'noopener noreferrer');
              inline(text.slice(i + 1, end), anchor, false); parent.append(anchor);
            } else inline(text.slice(i + 1, end), parent, false);
            i = cursor; continue;
          }
        }
      }
      buffer += text[i++];
    }
    flush();
  }
  const paragraphs = String(markdown || '').replace(/\r\n?/g, '\n').split(/\n[\t ]*\n/).filter(part => part.trim());
  target.replaceChildren();
  for (const text of paragraphs) {
    const lines = text.split('\n');
    if (lines.every(line=>line.startsWith('- '))) {
      const list = doc.createElement('ul');
      for (const line of lines) {
        const item = doc.createElement('li');
        inline(line.slice(2),item);
        list.append(item);
      }
      target.append(list);
      continue;
    }
    const paragraph = doc.createElement('p'); inline(text, paragraph); target.append(paragraph);
  }
  if (!paragraphs.length) {
    const paragraph = doc.createElement('p'); paragraph.append(doc.createElement('br')); target.append(paragraph);
  }
}

// 浏览器生成的可编辑 DOM 结构并不固定。只序列化允许的格式，绝不把 innerHTML 存入简介。
function profileMarkdownFromEditor(root) {
  const escape = text => String(text).replace(/\u00a0/g, ' ').replace(/[\\*_[\]`<>~#]/g, '\\$&');
  function children(node) {
    let output = '';
    for (const child of node.childNodes) {
      const block = child.nodeType === 1 && ['p', 'div', 'ul'].includes(child.tagName.toLowerCase());
      if (block && output && !output.endsWith('\n\n')) output += output.endsWith('\n') ? '\n' : '\n\n';
      output += read(child);
    }
    return output;
  }
  function read(node) {
    if (node.nodeType === 3) return escape(node.nodeValue || '');
    if (node.nodeType !== 1) return '';
    const tag = node.tagName.toLowerCase();
    if (['script', 'style', 'img', 'iframe', 'object', 'embed', 'svg'].includes(tag)) return '';
    if (tag === 'br') return '\n';
    if (tag === 'ul') return Array.from(node.children, item=>'- '+children(item).trim()).join('\n')+'\n\n';
    const content = children(node);
    if (tag === 'strong' || tag === 'b') {
      const match = content.match(/^(\s*)([\s\S]*?)(\s*)$/);
      return match[2] ? `${match[1]}**${match[2]}**${match[3]}` : content;
    }
    if (tag === 'a') {
      const href = safeProfileLink(node.getAttribute('href'));
      return href && content ? `[${content}](${href.replace(/[\\()]/g, '\\$&')})` : content;
    }
    if (tag === 'p' || tag === 'div') return content.replace(/\n+$/, '') + '\n\n';
    return content;
  }
  return children(root).replace(/\n{3,}/g, '\n\n').trim();
}

// 图片预览只读同一个公开 assets 目录，不把管理凭证传给外站。
function profilePhotoURL(value) {
  try {
    const url = new URL(value, location.href);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return '';
    return url.hostname === location.hostname && /^\/assets\/.+\.(svg|png|jpe?g|webp)$/i.test(url.pathname) ? url.pathname : '';
  } catch { return ''; }
}

// 弹窗会改变焦点，先把选区限制在简介内部并复制。不能把弹窗输入写入别的表单或预览区域。
function editProfileLink(editor,onChange) {
  const selection=window.getSelection();
  const selected=selection?.rangeCount?selection.getRangeAt(0):null;
  const range=selected&&editor.contains(selected.startContainer)&&editor.contains(selected.endContainer)?
    selected.cloneRange():null;
  const node=range?.commonAncestorContainer;
  const anchor=(node?.nodeType===1?node:node?.parentElement)?.closest('a');
  const dialog=el('dialog','',{class:'profile-dialog','aria-label':'编辑链接'});
  const form=el('form','',{method:'post',class:'stack compact'});
  localizeValidation(form);
  const text=input('linkText',anchor?.textContent||(range?selection.toString():''),'text',{'aria-label':'链接文字'});
  const url=input('linkUrl',anchor?.getAttribute('href'),'url',{'aria-label':'链接地址',placeholder:'https://example.com/'});
  const error=el('p','',{class:'error',role:'alert'});
  form.append(el('h2','编辑链接'),field('链接文字',text,true),field('链接地址',url,true),error,
    group('buttons',button('取消',()=>dialog.close()),el('button','应用链接',{type:'submit',class:'primary'})));
  form.addEventListener('submit',event=>{
    event.preventDefault();
    const href=safeProfileLink(url.value);
    if (!text.value.trim()) {error.textContent='请填写链接文字。';return;}
    if (!href) {error.textContent='请输入有效的 HTTP、HTTPS 或邮件链接。';return;}
    if (anchor&&editor.contains(anchor)) {
      anchor.textContent=text.value;
      anchor.setAttribute('href',href);
    } else {
      const target=range||document.createRange();
      if (!range) {target.selectNodeContents(editor);target.collapse(false);}
      target.deleteContents();
      target.insertNode(el('a',text.value,{href,rel:'noopener noreferrer'}));
    }
    onChange();
    dialog.close();
    editor.focus();
  });
  dialog.append(form);
  dialog.addEventListener('close',()=>dialog.remove());
  // 放在成员表单外，点击“应用链接”不能触发整份成员资料的保存。
  work.append(dialog);
  dialog.showModal();
  text.focus();
}

// 简介和照片只维护编辑状态。与身份、毕业年月等字段一起交给成员表单保存。
function memberProfile(row,history) {
  const view=state.view, person=row?.data||{};
  const editor=el('div','',{class:'profile-richtext',contenteditable:'true',role:'textbox',
    'aria-label':'个人简介','aria-multiline':'true',spellcheck:'true'});
  const raw=el('textarea','',{name:'bioMarkdown',rows:9,'aria-label':'个人简介原文',
    placeholder:'使用空行分段，使用 “- ” 开始列表'});
  raw.hidden=true;
  const previewText=el('div'), previewImage=el('img');
  const preview=group('profile-preview',previewImage,previewText);
  let source,revision=0;
  function changed() {revision++;dirty();notice.textContent='';}
  function refreshPreview() {
    if(source.trim()) renderProfileMarkdown(source,previewText);
    else previewText.replaceChildren(muted('输入个人介绍后，可在这里查看排版。'));
  }
  // 只更换照片时原样保留旧简介中的空行、转义和特殊格式。
  function loadText(markdown) {
    source=markdown;
    raw.value=source;
    renderProfileMarkdown(source,editor);
    refreshPreview();
  }
  function textChanged() {
    changed();
    source=profileMarkdownFromEditor(editor);
    raw.value=source;
    refreshPreview();
  }
  loadText(person.bioMarkdown??'');
  function format(command) { editor.focus();document.execCommand(command);textChanged(); }
  const bold=button('加粗',()=>format('bold'));
  const list=button('列表',()=>format('insertUnorderedList'));
  const link=button('插入或修改链接',()=>editProfileLink(editor,textChanged));
  for (const control of [bold,list,link]) control.addEventListener('mousedown',event=>event.preventDefault());
  const toolbar=group('buttons',bold,list,link);
  toolbar.setAttribute('role','toolbar');
  toolbar.setAttribute('aria-label','简介格式');
  const mode=button('编辑原文',()=>{
    raw.hidden=!raw.hidden;
    editor.hidden=toolbar.hidden=!raw.hidden;
    mode.textContent=raw.hidden?'编辑原文':'可视化编辑';
    if(raw.hidden) renderProfileMarkdown(source,editor);
    (raw.hidden?editor:raw).focus();
  },'plain');
  raw.addEventListener('input',()=>{
    source=raw.value;changed();refreshPreview();
  });
  editor.addEventListener('input',textChanged);
  editor.addEventListener('paste',event=>{
    event.preventDefault();
    document.execCommand('insertText',false,event.clipboardData.getData('text/plain'));
    textChanged();
  });
  editor.addEventListener('drop',event=>event.preventDefault());
  editor.addEventListener('click',event=>{if(event.target.closest('a')) event.preventDefault();});

  const status=muted(''), remove=button('移除照片',()=>{setPhoto(null);changed();},'danger');
  status.setAttribute('role','status');
  const undo=button('恢复原照片',()=>{setPhoto(person.portrait);changed();});
  let photo, file, blob, restored;
  const choices=history.map(item=>{
    const date=localDate(item.at);
    const pick=button('',()=>{setPhoto(null,{previous:item});changed();},'portrait-choice');
    pick.setAttribute('aria-label','选用历史照片 · '+date);
    pick.append(historyImage(person.id,item),el('small',date),el('span','选用'));
    return pick;
  });
  const gallery=row&&group('stack compact',el('strong','历史照片'),
    choices.length?group('portrait-grid',...choices):muted('暂无历史照片。更换或移除个人照片并保存后，可在这里重新选用。'));
  function showPhoto() {
    const missing=photo && row?.fileSize===null && !external(photo) && photo===person.portrait;
    const url=blob||(restored?portraitURL(person.id,restored.id):!missing&&profilePhotoURL(photo));
    previewImage.hidden=!url;
    if (url) previewImage.setAttribute('src',url);
    else previewImage.removeAttribute('src');
    status.textContent=file?file.name+' · '+sizeText(file.size)+' · 已选择，等待保存':
      restored?'已选历史照片 · 保存后生效':
      missing?'未找到原照片，请重新选择':
      !photo?(person.portrait?'保存后移除当前照片':'暂无照片'):url?'正在使用这张照片':'外部照片不在后台预览';
    choices.forEach((pick,i)=>{
      const active=restored===history[i];
      pick.setAttribute('aria-pressed',String(active));
      pick.children[2].textContent=active?'已选择':'选用';
    });
    remove.disabled=!file&&!photo&&!restored;
    undo.hidden=!file&&!restored&&(!person.portrait||!!photo);
    undo.textContent=file||restored?'取消选择':'恢复原照片';
  }
  // 当前照片、待上传文件和本人历史互斥。切换时释放旧预览，保存前不上传。
  function setPhoto(value,{selectedFile=null,previous=null}={}) {
    if (blob) {URL.revokeObjectURL(blob);state.urls.delete(blob);}
    file=selectedFile;
    restored=previous;
    blob=file?URL.createObjectURL(file):null;
    if (blob) state.urls.add(blob);
    photo=value||null;
    showPhoto();
  }
  setPhoto(person.portrait);
  const upload=dropzone(false,([image])=>{setPhoto(null,{selectedFile:image});changed();});

  // 单人资料只导入简介，旧文件中的照片路径不能绕过本人历史的限制。
  const load=input('profileFile','','file',{accept:'.json,application/json','aria-label':'导入单人资料'});
  load.addEventListener('change',async()=>{
    const local=load.files?.[0];
    if (!local) return;
    load.value='';
    const tick=++revision;
    const applicable=()=>current(view)&&!state.saving&&tick===revision;
    try {
      if (local.size>252*1024) throw issue('个人资料超过 252 KiB。');
      const data=JSON.parse(await local.text());
      // 文件读取期间切换了成员、离开页面或继续输入时，旧结果不得覆盖当前编辑区。
      if (!applicable()) return;
      if (typeof data?.bioMarkdown!=='string'||data.bioMarkdown.length>50000)
        throw issue('请提供有效的个人简介，最多 50000 个字符。');
      loadText(data.bioMarkdown);
      changed();
      notice.textContent='已载入个人简介，照片保持不变。点击保存后才会更新官网。';
    } catch (e) {
      if (applicable()) showToast('无法导入个人资料',e.fields?e.message:'请选择有效的单人资料 JSON 文件。');
    }
  });
  const imports=el('details');
  imports.append(el('summary','导入单人资料'),field('选择 JSON 文件',load,false,
    '最大 252 KiB。仅在本机读取个人简介，不导入照片。'));
  const panel=group('stack',
    card('个人介绍 · 选填',group('heading',toolbar,mode),editor,raw,imports),
    card('个人照片 · 选填',upload,status,group('buttons',remove,undo),gallery));
  const box=group('profile-grid',panel,group('profile-preview-panel',card('即时预览',preview)));
  function read() {
    revision++; // 保存即令仍在读取的本地导入失效，包括发生版本冲突的情况。
    // 新文件或历史照片由服务器填入地址和元数据。
    return {bioMarkdown:source,portrait:file||restored?null:photo,selection:{file,restore:restored}};
  }
  return {box,read};
}

// 选中论文才从管理站加载 PDF.js。只取文件属性和第一页文字，不渲染、不点击链接、不上传文件。
async function loadPdfReader() {
  const reader=await import('/pdfjs/pdf.js');
  reader.GlobalWorkerOptions.workerSrc='/pdfjs/pdf.worker.js';
  return reader;
}
async function readPaperPdf(file,signal) {
  const [reader,bytes]=await Promise.all([loadPdfReader(),file.arrayBuffer()]);
  signal.throwIfAborted();
  const task=reader.getDocument({data:new Uint8Array(bytes),cMapUrl:'/pdfjs/cmaps/',cMapPacked:true,
    useWasm:false,disableFontFace:true,disableWorkerRendering:true,enableXfa:false,verbosity:0});
  const close=()=>task.destroy().catch(()=>{});
  signal.addEventListener('abort',close,{once:true});
  try {
    const doc=await task.promise;
    const properties=await doc.getMetadata().catch(()=>({}));
    const items=[];
    try {
      // 压缩文件的实际文本可能远大于文件大小。流式限制处理量，解析不了正文仍可使用文档属性。
      const page=await doc.getPage(1), stream=page.streamTextContent().getReader();
      let remaining=64000;
      while(remaining>0&&items.length<4000) {
        const {value,done}=await stream.read();
        if(done) break;
        for(const item of value.items) {
          if(!item.str?.trim()) continue;
          if((remaining-=item.str.length)<0||items.length>=4000) break;
          items.push(item);
        }
      }
    } catch { signal.throwIfAborted(); }
    signal.throwIfAborted();
    return paperHints(properties,pdfLines(items));
  } finally {
    signal.removeEventListener('abort',close);
    if(!signal.aborted) close();
  }
}

// 同一行可能被字体切换拆散，或包含横向并排的多名作者。按基线合并，列间大间距单独标记。
function pdfLines(items) {
  const lines=[];
  for(const item of items.filter(i=>i.height>0&&i.transform[0]>0)
    .sort((a,b)=>b.transform[5]-a.transform[5])) {
    const y=item.transform[5], last=lines.at(-1);
    if(!last||last.y-y>Math.max(2,item.height*.3)) lines.push({y,parts:[item]});
    else last.parts.push(item);
  }
  return lines.slice(0,160).map(({y,parts})=>{
    let text='',end=0,size=0;
    for(const part of parts.sort((a,b)=>a.transform[4]-b.transform[4])) {
      const x=part.transform[4], gap=(x-end)/part.height;
      if(text) text+=gap>1.4?'\t':gap>.12?' ':'';
      text+=part.str; end=x+part.width; size=Math.max(size,part.height);
    }
    return {y,size,text:text.trim().slice(0,1000)};
  });
}

// 作者只预填署名，不根据姓名推断成员 ID。排除机构、邮箱、排版工具和匿名审稿占位符。
function paperNames(value,explicit=false) {
  const names=[];
  const institution=/\b(?:university|institute|college|school|dept|department|laboratory|lab|research|faculty|academy|center|centre|corporation|inc|ltd)\b|大学|学院|研究所|实验室/i;
  for(const entry of (Array.isArray(value)?value:[value]).slice(0,101)) {
    if(typeof entry!=='string') continue;
    const text=entry.slice(0,3000).replace(/^(?:authors?\b|by\b|作者)\s*[:：]?\s*/i,'')
      .replace(/[\d¹²³⁰⁴-⁹*†‡§✉∗]+(?:,\d+)*/g,'').trim();
    // 文档属性的单个 “姓, 名” 保留原写法。多名作者按原顺序拆开。
    for(const column of text.split(/[;；\t\n]+/)) {
      if(/,\s*(?:USA|UK|China|Japan|Germany|Canada|France|Australia|Singapore|India)\s*$/i.test(column)&&!institution.test(column)) continue;
      const tokens=/^[\p{Script=Latin}'-]+,\s*[\p{Script=Latin}'-]+$/u.test(column.trim())?[column]:
        column.split(/\s+(?:and|&)\s+|[,，、]+/i);
      for(const token of tokens) {
        // “姓名, 机构, 所在地” 中的地址应当与机构一并跳过。下一个分栏仍可能是作者。
        if(institution.test(token)) break;
        const name=token.trim().replace(/\s+/g,' ');
        if(!name||name.length>100||!/\p{L}/u.test(name)||/[^\p{L}\p{M} .,'’·-]/u.test(name)) continue;
        if(/\b(?:anonymous|authors?|unknown|admin|user|latex|microsoft|abstract|keywords|introduction|proceedings|ieee|acm|conference|workshop|journal|symposium|computer science|hong kong|usa|china|uk)\b|摘要|关键词|会议/i.test(name)) continue;
        if(!explicit&&!name.includes(' ')&&!/^\p{Script=Han}{2,5}$/u.test(name)) continue;
        if(name.split(' ').length<=7) names.push(name);
      }
    }
  }
  return names.length<=100?names:[];
}

// 从首页版式和 PDF Info / XMP 提取候选值。缺少明确出版信息时不把文件创建日期当发表年份。
function paperHints({info={},metadata}={},lines=[]) {
  const xmp=key=>metadata?.get(key);
  const clean=value=>typeof value==='string'?value.replace(/[\u0000-\u001f\u202a-\u202e\u2066-\u2069]/g,' ')
    .replace(/\s+/g,' ').trim().slice(0,500):'';
  const pub=/\b(?:conference|symposium|congress|workshop|proceedings|journal|transactions|letters|magazine|summit)\b|会议|研讨会|期刊|学报/i;
  const acronym=/\b([A-Z][A-Za-z&-]{1,14})\s*['’]\s*(\d{2})\b/;
  const compact=/^([A-Z][A-Z&-]{1,14})\s+((?:19|20)\d{2})(?:$|,)/;
  const yearPattern=/\b(?:18|19|20|21)\d{2}\b/;
  const stop=lines.findIndex(l=>/^(?:abstract\b|keywords?\b|(?:1\.?|I\.)?\s*introduction\b|摘要|关键词)/i.test(l.text));
  const header=lines.slice(0,stop<0?18:Math.min(stop,24));
  const candidates=header.slice(0,10).filter(l=>l.text.length>2&&!pub.test(l.text)&&
    !/^(?:arxiv|doi\b|https?:|©|copyright|authors?\b|published|received|year\b|venue\b|作者|年份|发表)|@|university/i.test(l.text)&&
    !acronym.test(l.text)&&!compact.test(l.text));
  const first=candidates.reduce((best,line)=>!best||line.size>best.size?line:best,null);
  let end=header.indexOf(first), heading=first?.text||'';
  // 跨行标题应当字号接近且上下相邻；相同字号的作者行不能并入标题。
  for(let i=0;first&&i<3;i++) {
    const next=header[end+1];
    if(!next||!candidates.includes(next)||Math.abs(next.size-first.size)>first.size*.1||
      header[end].y-next.y>first.size*1.8||paperNames(next.text).length>1) break;
    heading+=(heading.endsWith('-')?'':' ')+next.text; end++;
  }
  const title=[xmp('dc:title'),info.Title,heading].map(clean).find(t=>t.length>=3&&
    !/^(?:untitled|anonymous|unspecified|microsoft word|title$|paper title$|无标题)|\.(?:docx?|tex|pdf)$/i.test(t))
    ?.replace(/^(?:title|标题|题目)\s*[:：]\s*/i,'');
  const byline=header.slice(end+1,end+10);
  const printed=byline.filter(l=>!pub.test(l.text)&&!/\b\d{4}\b/.test(l.text)).flatMap(line=>paperNames(line.text));
  const authors=[xmp('dc:creator'),info.Author].map(t=>paperNames(t,true)).find(names=>names.length)||[];
  const names=printed.length>authors.length&&printed.length<=100?printed:authors;

  // 出版信息常在页眉、版权页脚或 ACM 引用栏。显式属性优先于版面猜测。
  const custom=info.Custom||{};
  const references=lines.filter((_,i)=>i<header.length||i>=lines.length-12).map(l=>clean(l.text));
  // 引用格式常把会议、简称和地点拆成多行。只拼接明确的出版行，不拿摘要中提到的其他会议作依据。
  const venues=[clean(info.Subject),...references.map((text,i)=>{
    let line=text.replace(/^(?:(?:.*[.。] )?in |this paper is included in (?:the )?)?proceedings of\b\s*(?:the\b\s*)?/i,'');
    let j=i+1;
    if(!line.trim()&&text) line=references[j++]||'';
    if(/\b(?:on|of|and|in)$/i.test(line)) line+=' '+(references[j++]||'');
    if(/^\([A-Z]/.test(references[j]||'')) line+=' '+references[j];
    return line.trim();
  })];
  const label=/^(?:published in|venue|conference|journal|workshop|会议(?:名称)?|期刊(?:名称)?)\s*[:：]\s*/i;
  const publication=[custom.Conference,custom.Journal,custom.PublicationName,xmp('prism:publicationname')]
    .map(clean).find(Boolean)||venues.find(t=>label.test(t))||
    venues.find(t=>pub.test(t)&&t.length<=250&&!/@|\b(?:we|this|is|are|was|were|please)\b/i.test(t))||
    venues.find(t=>acronym.test(t)||compact.test(t))||'';
  const abbreviation=publication.match(acronym);
  const shortName=clean(custom.ShortName)||abbreviation?.[1]||publication.match(compact)?.[1]||
    publication.match(/\(([A-Z][A-Za-z&-]{1,14})(?:\s+\d{4})?\)/)?.[1]||'';
  const venueName=publication.replace(label,'').replace(/^(?:in\s+)?proceedings of (?:the )?/i,'')
    .replace(/^(?:19|20)\d{2}\s+/,'').replace(/,\s*(?:vol\.?|volume|no\.?)\s*\d.*$/i,'')
    .replace(/\s*\([A-Z][A-Za-z&-]{1,14}(?:\s*['’]?\d{2,4})?\).*$/,'')
    .replace(/\s*['’]\d{2}\b.*$/,'').replace(/\s+(?:19|20)\d{2}(?:$|,.*)/,'').replace(/\.$/,'').trim();
  const type=custom.Journal||/\b(?:journal|transactions|letters|magazine)\b|期刊|学报/i.test(publication)?'journal':
    /workshop|研讨会/i.test(publication)?'workshop':publication?'conference':'';
  const year=[clean(String(custom.Year||'')),clean(xmp('prism:publicationdate')),publication,
    ...references.filter(t=>/©|copyright|published|publication date|^year\b|年份|出版|发表/i.test(t)),
    ...header.map(l=>l.text).filter(t=>/^(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d/i.test(t))]
    .map(t=>t.match(yearPattern)?.[0]).find(Boolean)||(abbreviation?(+abbreviation[2]>=80?'19':'20')+abbreviation[2]:'');
  const doi=[clean(custom.DOI),clean(xmp('prism:doi')),clean(info.Subject),...references]
    .join(' ').match(/\b10\.\d{4,9}\/[-._;()/:a-z0-9]+/i)?.[0].replace(/[.;]+$/,'');
  const preprint=references.join(' ').match(/\barXiv:\s*(\d{4}\.\d{4,5}(?:v\d+)?)/i)?.[1];
  const sourceUrl=doi?'https://doi.org/'+doi:preprint?'https://arxiv.org/abs/'+preprint:'';
  return {title,authors:names,year,type,venueName:clean(venueName),shortName,sourceUrl};
}

// 对应后端 content.auto_name 的预览。并发保存可能发生重名，最终可用名称由服务端在锁内确定。
function suggestedName(year,venue,type,title) {
  const short=venue.replace(/[^A-Za-z0-9_-]/g,'').slice(0,40)||type;
  return [year,short,...(title.match(/[A-Za-z0-9]+/g)||['Paper']).slice(0,4)].join('_').slice(0,180);
}

// 只把完整姓名、英文名配姓及已确认的历史署名用作候选。忽略大小写、空格和标点，不按姓氏猜人。
const authorKey=text=>(text||'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
// 作者按原顺序拆分。同名可能是不同作者，不能去重。含逗号的单个署名可写成 "Doe, Jane"。
function parseAuthorNames(text,existing) {
  const names=[];
  for(const line of text.split(/\r\n?|\n/)) {
    let rest=line.trim();
    while(rest) {
      const quoted=rest.startsWith('"');
      const part=quoted ? /^"((?:[^"]|"")*)"\s*(?:[,，]|$)/.exec(rest) : /^([^,，]*)(?:[,，]|$)/.exec(rest);
      if(!part) return {error:'请用成对的英文双引号包住含逗号的署名，作者之间用逗号或换行分隔。'};
      const name=(quoted?part[1].replace(/""/g,'"'):part[1]).trim();
      if(name) {
        if(existing+names.length>=100) return {error:'每篇论文最多 100 位作者，请核对已有作者和分隔符。'};
        if([...name].length>500) return {error:'每个署名最多 500 个字符，请检查作者之间是否有逗号。'};
        names.push(name);
      }
      rest=rest.slice(part[0].length).trimStart();
    }
  }
  return names.length?{names}:{error:'请输入作者署名，用逗号或换行分隔。'};
}
const paperTitleKey=text=>(text||'').normalize('NFKC').toLowerCase().replace(/\s+/g,'');
function paperSourceKey(url) {
  const value=(url||'').trim().toLowerCase().split(/[?#]/)[0];
  return value.match(/^https?:\/\/(?:dx\.)?doi\.org\/(10\.\d{4,9}\/\S+)$/)?.[1]||
    value.match(/^https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?$/)?.[1]||'';
}
async function paperReferences() {
  // 只读取查重信息和已确认的历史署名，不下载成员简介或每篇论文的完整作者列表。
  const refs=await api('admin/references?for=publication');
  const people=refs.people.map(p=>{
    // 名册中的姓名可用于自动关联。历史署名可能只是缩写，只用于搜索、提示及排除同名。
    const fullNames=authorNames(p);
    const aliases=new Set([...fullNames,authorKey(p.label),...(p.aliases||[]).map(authorKey)]);
    return {id:p.id,label:p.label,display:websiteName(p)||p.label,detail:roleName(p.role),aliases,fullNames};
  });
  const publications=refs.publications.map(p=>({
    id:p.id,label:p.label,year:p.year,title:paperTitleKey(p.label),source:paperSourceKey(p.sourceUrl),pdf:p.hasPdf
  }));
  return {people,publications,tags:refs.publications.flatMap(p=>p.tags||[])};
}

// 同时只展开一行。点击外部、Tab 离开或切换页面时，只丢弃临时筛选词。
for(const type of ['pointerdown','focusin']) document.addEventListener(type,event=>{
  const picker=state.memberPicker;
  if(picker&&!picker.box.contains(event.target)) picker.close();
});
function authorMemberPicker(people,initial,onPick) {
  const id=uniqueId(), label=el('label','关联成员',{class:'label',for:id});
  const status=el('small');
  label.append(status);
  const trigger=el('button','',{id,type:'button',name:'personId',class:'member-toggle',
    'aria-expanded':'false','aria-controls':id+'-panel'});
  const panel=el('div','',{id:id+'-panel',class:'member-panel',role:'group','aria-label':'选择关联成员'});
  const box=group('field',label,group('member-picker',trigger,panel));
  panel.hidden=true;
  function set(personId,automatic=false) {
    const member=people.find(p=>p.id===personId);
    trigger.value=personId||'';
    const text=member?.display||(personId?'原关联成员不可用':'外部作者');
    status.textContent=member?(automatic?'自动关联':'已关联'):'选填';
    trigger.setAttribute('data-linked',String(!!member));
    trigger.setAttribute('aria-label','关联成员，'+(member?status.textContent+'，':'')+text+'，'+(member?.detail||'选择成员'));
    trigger.replaceChildren(icon(member?'check':'account'),el('span',text),el('small',member?.detail||'选择成员'),icon('down'));
  }
  function close() {
    panel.hidden=true;panel.replaceChildren();
    trigger.setAttribute('aria-expanded','false');
    state.memberPicker=null;
  }
  // 只在展开时构建结果，批量添加作者不会为每行复制整个成员列表。
  function open() {
    state.memberPicker?.close();
    state.memberPicker={box,close};
    const search=input('memberSearch','','search',{'aria-label':'搜索关联成员',autocomplete:'off',
      placeholder:'搜索姓名',title:'按姓名、英文名或历史署名搜索'});
    const results=group('member-results');
    function option(member) {
      const selected=trigger.value===(member?.id||'');
      const item=button('',()=>{
        close();
        if(!selected) onPick(member);
        trigger.focus();
      },'member-option');
      item.setAttribute('aria-pressed',String(selected));
      item.append(el('span',member?.display||'外部作者'),el('small',member?.detail||'不关联成员'));
      if(selected) item.append(icon('check'));
      return item;
    }
    function filter() {
      const q=authorKey(search.value);
      const found=q?people.filter(p=>Array.from(p.aliases).some(alias=>alias.includes(q))):people;
      results.replaceChildren(...(q?[]:[option(null)]),...found.map(option));
      if(!found.length) results.append(el('p',q?'未找到匹配的成员':'暂无可关联的成员',{class:'muted',role:'status'}));
      results.scrollTop=0;
    }
    // 搜索属于选择器内部操作，不改署名、选择、批次或表单的未保存状态。
    search.addEventListener('input',event=>{event.stopPropagation();filter();});
    search.addEventListener('change',event=>event.stopPropagation());
    search.addEventListener('keydown',event=>{
      if(event.key==='Enter'&&!event.isComposing) {
        event.preventDefault();
        results.querySelector('button')?.focus();
      }
    });
    panel.replaceChildren(group('member-search',icon('search'),search),results);
    const rect=trigger.getBoundingClientRect?.();
    const above=rect&&window.innerHeight-rect.bottom<365&&rect.top>window.innerHeight-rect.bottom;
    panel.setAttribute('class',above?'member-panel above':'member-panel');
    trigger.setAttribute('aria-expanded','true');
    panel.hidden=false;filter();search.focus();
    panel.scrollIntoView?.({block:'nearest'});
  }
  trigger.addEventListener('click',()=>panel.hidden?open():close());
  box.addEventListener('keydown',event=>{
    if(event.isComposing) return;
    if(event.key==='Escape'&&!panel.hidden) {
      event.preventDefault();close();trigger.focus();
    } else if(event.key==='ArrowDown'||event.key==='ArrowUp') {
      event.preventDefault();
      if(panel.hidden) {open();return;}
      const controls=[...panel.querySelectorAll('input'),...panel.querySelectorAll('button')];
      const next=controls.indexOf(event.target)+(event.key==='ArrowDown'?1:-1);
      controls[(next+controls.length)%controls.length].focus();
    }
  });
  set(initial);
  return {box,set,trigger};
}

function paperEditor({sections:section,save},row,refs,restore) {
  const d=row?.data||{}, title=input('title',d.title), year=input('year',d.year||new Date().getFullYear(),'number',{min:1800,max:2200});
  const tags=tagEditor(d.tags||[],refs.tags||[]);
  const type=select('type',types,d.type||'conference'), venue=input('venueName',d.venueName);
  const short=input('shortName',d.venueShortName), source=input('sourceUrl',d.sourceUrl,'url',{placeholder:'https://'});
  // 有过署名、次序或关联调整后，不再用另一份 PDF 的作者覆盖整组。
  let editedAuthors=!!d.authors?.length;
  const batch=new Set(), batchResult=group('buttons author-batch');
  batchResult.setAttribute('aria-live','polite');
  // 只调整顺序时保留整批提示和候选，避免松手后列表因提示消失而跳动。
  function protectAuthors(reason) {
    editedAuthors=true;
    authorHint.hidden=true;
    if(reason!=='order') showBatch();
  }
  // 署名与成员关联独立保存，只有空白署名会在选定成员时补全。
  function author(a) {
    const name=input('name',a.name), suggestions=group('buttons author-suggestions');
    let autoKey='';
    const picker=authorMemberPicker(refs.people,a.personId,member=>{
      if(!name.value.trim()&&member) name.value=member.label;
      batch.delete(entry);link(member?.id);protectAuthors();
    });
    const entry={box:group('grid author',field('论文署名',name,true),picker.box,suggestions),
      link,read:()=>({name:name.value.trim(),personId:picker.trigger.value||null})};
    function link(id,automatic=false) {
      autoKey=automatic?authorKey(name.value):'';
      dirty();picker.set(id,automatic);suggest();
    }
    function suggest() {
      const key=authorKey(name.value);
      const matches=key&&!picker.trigger.value?refs.people.filter(p=>p.aliases.has(key)):[];
      entry.matches=matches;
      entry.direct=matches.length===1&&matches[0].fullNames.has(key);
      suggestions.replaceChildren();
      if(!matches.length) return;
      suggestions.append(el('small',matches.length===1?'可能是实验室成员，请确认':'有多位同名候选人，请核对身份后选择'));
      for(const match of matches) suggestions.append(button('关联 '+match.display+' · '+match.detail,()=>{
        batch.delete(entry);link(match.id);protectAuthors();
      },'mini'));
    }
    suggest();
    name.addEventListener('input',()=>{
      batch.delete(entry);
      // 改成另一位作者时撤销本次自动关联，保留人工选择和已保存的关联。
      if(autoKey&&autoKey!==authorKey(name.value)) link(null);
      else suggest();
      protectAuthors();
    });
    return entry;
  }
  const authors=repeated(d.authors||[{}],author,'添加作者',true,protectAuthors);
  const paste=el('textarea','',{rows:2,'aria-label':'批量输入作者署名',
    placeholder:'按署名顺序输入作者，用逗号或换行分隔。例如 Jane Doe, Li Yu, Alex Chen'});
  const pasteError=el('small','',{class:'error',id:'author-paste-error',role:'alert'});
  paste.setAttribute('aria-describedby','author-paste-error');
  paste.addEventListener('input',()=>{pasteError.textContent='';paste.removeAttribute('aria-invalid');});
  const pasteButton=button('批量添加',()=>{
    const filled=a=>a.name||a.personId;
    const existing=authors.read().filter(filled);
    const {names,error}=parseAuthorNames(paste.value,existing.length);
    pasteError.textContent=error||'';
    if(error) {paste.setAttribute('aria-invalid','true');paste.focus();return;}
    batch.clear();
    for(const entry of authors.add(names.map(name=>({name})),filled)) batch.add(entry);
    paste.value='';paste.removeAttribute('aria-invalid');
    showBatch(names.length);
    batchResult.scrollIntoView?.({block:'nearest'});
  });
  function showBatch(added=0) {
    batchResult.replaceChildren();
    if(!batch.size) return;
    // 先核对整批，再填入关联。已被其他行占用、出现在多行或有同名候选时不可抢先选中。
    const used=new Set(authors.read().map(a=>a.personId)), unique=new Map();
    let matched=0;
    for(const entry of batch) {
      if(!authors.box.contains(entry.box)) {batch.delete(entry);continue;}
      if(!entry.matches.length) continue;
      matched++;
      for(const {id} of entry.matches) {
        if(entry.matches.length===1&&!used.has(id)) unique.set(id,entry);
        else unique.delete(id);
        used.add(id);
      }
    }
    const ambiguous=matched-unique.size;
    if(added) {
      // 只在点击“批量添加”时自动填一次，后续调整、解除关联或移除其他行都不会再次触发。
      let linked=0;
      for(const [id,entry] of unique) {
        if(!entry.direct) continue;
        entry.link(id,true);
        unique.delete(id);batch.delete(entry);linked++;
      }
      batchResult.append(el('small','已添加 '+added+' 位作者，自动关联 '+linked+' 位成员。'+
        (ambiguous?ambiguous+' 位同名或重复匹配，请逐一核对。':'')+
        (linked<added?'未关联的署名按外部作者保存。':'')));
    }
    if(unique.size) batchResult.append(button('确认关联 '+unique.size+' 位成员',()=>{
      for(const [id,entry] of unique) entry.link(id);
      batch.clear();
      batchResult.replaceChildren(el('small','已选中 '+unique.size+' 位成员，请核对后保存。'));
    },'mini'));
  }
  const stem=input('pdfName','','text',{maxlength:190,pattern:'[A-Za-z0-9_\\-][A-Za-z0-9_.\\-]*'});
  const oldName=filename(d.pdfPath).replace(/\.pdf$/i,'');
  let manual=false, regenerate=false, pending=false, chosen;
  // 表单打开时的快照仅作即时提醒。保存时服务器用最新记录和文件内容再核对。
  const duplicate=el('div','',{class:'paper-duplicate',role:'alert'});
  function checkPaper() {
    duplicate.replaceChildren();
    if(!chosen?.file) return;
    const key=paperTitleKey(title.value),identifier=paperSourceKey(source.value);
    const matches=refs.publications.filter(p=>p.id!==d.id&&((key&&key===p.title)||(identifier&&identifier===p.source)));
    if(!matches.length) return;
    duplicate.append(el('strong','发现 '+matches.length+' 篇可能重复的论文，请先核对'));
    for(const p of matches.slice(0,3)) {
      const reason=identifier&&identifier===p.source?'来源编号相同':'标题相同';
      duplicate.append(group('inline',el('span',reason+' · '+p.year+' · '+p.label),p.pdf&&download('publications',p.id)));
    }
  }
  function auto(){return suggestedName(year.value,short.value,type.value,title.value);}
  function updateName() {
    if (manual) return;
    stem.value=chosen?.file||chosen?.restore||regenerate?auto():oldName;
  }
  const reset=button('使用自动生成名称',()=>{manual=false;regenerate=true;updateName();dirty();});
  const nameBox=group('stack compact',group('inline',field('保存名称',stem,true),el('strong','.pdf'),reset),
    el('small','使用英文字母、数字、下划线、连字符或点。改名后原下载链接可能失效。'));
  stem.addEventListener('input',()=>{manual=true;});
  // 仅自动填写空字段以及新增表单的初始年份、类型。换文件时只撤销尚未人工改过的预填。
  const targets={title,year,type,venueName:venue,shortName:short,sourceUrl:source};
  const labels={title:'标题',year:'年份',type:'类型',venueName:'会议 / 期刊名称',shortName:'简称',sourceUrl:'来源网址'};
  const defaults=new Map(), filled=new Set(), markers=new Map();
  const authorHint=el('small','PDF 识别 · 请核对',{class:'pdf-hint'});
  authorHint.hidden=true;
  for(const node of Object.values(targets)) {
    const hint=el('small','',{class:'pdf-hint'}); hint.hidden=true;
    markers.set(node,hint);
    if(!node.value||(!row&&(node===year||node===type))) defaults.set(node,node.value);
    for(const event of ['input','change']) node.addEventListener(event,()=>{
      defaults.delete(node); filled.delete(node); hint.hidden=true;updateName();
      if(node===title||node===source) checkPaper();
    });
  }
  const intro=group('paper-read',el('p','选择 PDF 后，系统会自动填写标题、作者、年份和会议或期刊信息。识别结果可能有误，请逐项核对，尤其是作者顺序和成员关联。所有字段均可修改，点击“保存”才会上传文件。'));
  const status=el('p','',{role:'status','aria-live':'polite'});
  const skip=button('跳过识别',()=>{state.pdfRead?.abort();status.textContent='已跳过识别，请手动填写论文信息。';},'mini');
  const progress=group('paper-read',status,skip);
  let autoAuthors=false;
  function fillPaper(hints) {
    const found=[];
    for(const [key,node] of Object.entries(targets)) {
      if(!hints[key]||!defaults.has(node)||node.value!==defaults.get(node)) continue;
      node.value=hints[key]; node.setCustomValidity?.('');
      markers.get(node).textContent='PDF 识别 · 请核对';
      markers.get(node).hidden=false;
      filled.add(node); found.push(labels[key]);
    }
    if(!hints.year&&defaults.has(year)) {
      markers.get(year).textContent='未识别年份 · 请核对';
      markers.get(year).hidden=false;
    }
    autoAuthors=!editedAuthors&&!paste.value.trim()&&hints.authors?.length>0;
    if(autoAuthors) {
      authors.replace(hints.authors.map(name=>({name})));
      authorHint.hidden=false;
      found.push(hints.authors.length+' 位作者');
    }
    updateName();checkPaper();
    status.textContent=found.length?'已预填'+found.join('、')+'。请核对后再保存。'+
      (!hints.year&&defaults.has(year)?'未识别发表年份，请确认默认年份。':'')+
      (autoAuthors?'请在作者栏确认候选成员，未关联的署名按外部作者保存。':''):
      '没有可自动补充的信息。请检查已有内容，扫描件请手动填写。';
  }
  function readSelection(file) {
    state.pdfRead?.abort();
    for(const node of filled) node.value=defaults.get(node);
    for(const marker of markers.values()) marker.hidden=true;
    authorHint.hidden=true;
    filled.clear();
    if(autoAuthors&&!editedAuthors) authors.replace([{}]);
    autoAuthors=false; status.textContent=''; skip.hidden=true; progress.hidden=!file;
    checkPaper();
    if(!file) return;
    if(!file.arrayBuffer) {status.textContent='浏览器无法读取 PDF，请手动填写。';return;}
    // 读取过程中仍允许输入。取消、换文件、退出或超时都会使旧结果失效，不能落到新表单。
    const job=new AbortController();
    state.pdfRead=job; skip.hidden=false; save.disabled=true;
    status.textContent='正在读取 PDF 首页和文档属性，您也可以继续填写…';
    const timer=setTimeout(()=>{
      job.abort();status.textContent='读取超时，请手动填写或重新选择文件。';
    },15000);
    const finish=()=>{
      clearTimeout(timer);
      if(state.pdfRead===job) {state.pdfRead=null;skip.hidden=true;save.disabled=false;}
    };
    job.signal.addEventListener('abort',finish,{once:true});
    readPaperPdf(file,job.signal).then(hints=>{
      if(!job.signal.aborted) fillPaper(hints);
    }).catch(error=>{
      if(!job.signal.aborted) status.textContent=error?.name==='PasswordException'?
        'PDF 已加密，请选择未加密的文件。':'无法自动读取，请检查 PDF 或手动填写。保存时会再次验证文件。';
    }).finally(finish);
  }
  const pdf=attachPicker('publications',row,restore,true,selection=>{
    // 取消替换也要撤销本次为新文件所作的改名，避免意外修改旧下载链接。
    if(pending&&!selection.file&&!selection.restore) manual=regenerate=false;
    pending=!!(selection.file||selection.restore);
    chosen=selection; nameBox.hidden=!((d.pdfPath&&!selection.clear)||selection.file||selection.restore);
    stem.disabled=nameBox.hidden;
    if (nameBox.hidden) manual=regenerate=false;
    readSelection(selection.file);
    updateName();
  });
  const authorCard=card('作者 *',batchResult,authors.box,group('inline',paste,pasteButton),pasteError);
  authorCard.querySelector('h2').append(authorHint,el('small','拖动左侧手柄调整顺序',{class:'sort-hint'}));
  section.append(card('论文 PDF · 选填',intro,pdf.box,progress,duplicate,nameBox),
    card('论文信息',field('论文标题',title,true),group('grid two',field('发表年份',year,true),
    field('类型',type,true),field('会议 / 期刊名称',venue),field('会议 / 期刊简称',short)),field('来源网址',source),el('strong','论文标签 · 选填'),tags.box),
    authorCard);
  for(const [node,marker] of markers) node.after(marker);
  return (id,confirmDuplicate)=>{
    const values=authors.read();
    if(!values.length) throw issue('至少需要一位作者','name');
    if(paste.value.trim()) throw issue('请先点击批量添加，或清空尚未添加的作者');
    const linked=values.map(a=>a.personId).filter(Boolean);
    if(new Set(linked).size!==linked.length&&!confirm('有成员被重复关联，仍然保存？')) return;
    const current=stem.value.trim().replace(/\.pdf$/i,'');
    const rename=!chosen.file&&!chosen.restore&&!chosen.clear&&oldName&&current!==oldName;
    if(rename&&!confirm('修改文件名会改变下载链接，原链接可能失效。确认修改？')) return;
    // 自动命名时省略 pdfName，让服务端自动追加序号。显式传值表示管理员指定了名称，重名需确认。
    const pdfName=rename || (manual&&(chosen.file||chosen.restore)) ? current : '';
    if(!nameBox.hidden&&!current) throw issue('请填写文件名','pdfName');
    const data={id,title:title.value.trim(),year:Number(year.value),type:type.value,authors:values,
      venueName:venue.value.trim()||null,venueShortName:short.value.trim()||null,tags:tags.read(),sourceUrl:source.value.trim()||null,
      pdfPath:chosen.clear?null:d.pdfPath??null};
    return submitContent('publications',data,row,{...chosen,confirmDuplicate},pdfName);
  };
}

// 资产页汇总三个来源，对头像和论文直接打开所属记录，不额外创建资产副本。
const external = url=>/^https?:\/\//i.test(url||'');
const isImage = a=>a.metadata?.mimeType?.startsWith('image/') && !/\.pdf$/i.test(a.url) &&
  (!external(a.url)||a.metadata.purpose==='group_photo');
function metadataFields(meta={},image=true,purpose=null) {
  const name=image?null:input('displayName',meta.displayName,'text',{maxlength:500});
  const credit=image?null:input('credit',meta.credit,'text',{maxlength:500}), caption=input('caption',meta.caption);
  // 单张编辑和批量上传共用同一个年月控件。切换版本期间也能显示旧接口的完整日期。
  const takenAt=monthInput('takenAt',meta.takenAt?.slice(0,7),{max:'9999-12',placeholder:'YYYY-MM'});
  const dateField=field('拍摄年月',takenAt);
  function showDate() {
    dateField.hidden=(purpose?.value||purpose||meta.purpose)!=='group_photo';
    takenAt.disabled=dateField.hidden;
  }
  if(purpose?.addEventListener) purpose.addEventListener('change',showDate);
  showDate();
  function read() {
    if(!dateField.hidden && (takenAt.validity?.badInput || (takenAt.value && !validMonth.test(takenAt.value))))
      throw issue('请填写有效的拍摄年月（YYYY-MM）','takenAt');
    // 切换为一般图片时不提交隐藏的拍摄年月，文件类型由服务端复核。
    return {...(meta.mimeType?{mimeType:meta.mimeType}:{}),caption:caption.value.trim()||null,
      ...(!dateField.hidden?{takenAt:takenAt.value||null}:{}),
      ...(name?{displayName:name.value.trim()||null,credit:credit.value.trim()||null}:{})};
  }
  return {box:group('grid two',name&&field('显示名称',name),credit&&field('来源 / 作者',credit),field('说明',caption),dateField),read};
}
function assetEditor(section,row,restore,mode) {
  const d=row?.data||{}, link=mode==='link'||external(d.url);
  const pdf=mode==='document'||d.metadata?.mimeType==='application/pdf'||/\.pdf$/i.test(d.url)||restore?.name.endsWith('.pdf');
  const purpose=select('purpose',{group_photo:'首页合照',other:'一般图片'},
    d.metadata?.purpose||(restore?.kind==='groups'?'group_photo':'other'));
  const metadata=metadataFields(d.metadata,!pdf&&(!link||isImage(d)),pdf?'other':purpose);
  const url=input('url',d.url,'url',{placeholder:'https://'});
  const picker=link?null:attachPicker('assets',row,restore,pdf);
  section.append(card(link?'外部链接':pdf?'文件':'图片',link?field('网址',url,true):picker.box),
    card('资源信息',...(!pdf&&!link?[field('用途',purpose,true)]:[]),metadata.box));
  return id=>{
    const selection=picker?.selection;
    if(!link&&!selection.file&&!selection.restore&&!d.url) throw issue('请先选择文件','file');
    const data={id,metadata:{...metadata.read(),...(pdf?{mimeType:'application/pdf'}:{}),purpose:link?d.metadata?.purpose||'other':pdf?'other':purpose.value}};
    if (link) {
      if(!external(url.value)) throw issue('请输入完整的网址','url');
      data.url=url.value.trim();
    } else if(d.url) data.url=d.url;
    return submitContent('assets',data,row,selection);
  };
}
async function openEditor(key,row=null,restore=null,mode='') {
  if (state.saving) return;
  const view=beginView(), back=restore?'trash':state.page==='dashboard'?key:state.page;
  work.replaceChildren(muted('正在读取…'));
  try {
    // 按编辑页读取所需的参考数据。资产编辑不需要其他列表。
    const refs=key==='publications'?await paperReferences():
      key==='people'?(row?await personReferences(row.data.id):await matchReferences(true)):null;
    if (!current(view)) return;
    const id=row?.data.id||uniqueId();
    const title=(restore?'恢复文件 · ':row?'编辑':'新增')+({people:'成员',publications:'论文',assets:'资产'})[key];
    let save;
    const editorView=editor(title,back,'保存',confirmDuplicate=>save(id,confirmDuplicate),row);
    save=key==='people'?personEditor(editorView,row,refs):
      key==='publications'?paperEditor(editorView,row,refs,restore):assetEditor(editorView.sections,row,restore,mode);
    work.replaceChildren(editorView.box); state.dirty=!!restore; work.focus();
  } catch(e) {
    if(current(view)) {work.replaceChildren(button('返回',()=>navigate(back,true)));report(e,'无法打开编辑页');}
  }
}

// 每张图片使用独立且稳定的记录 ID，逐一提交。重试跳过已成功的条目，避免重复新增。
function batchImages(purpose) {
  if (state.saving) return;
  const view=beginView(), items=[], queue=group('stack'), progress=el('p','',{role:'status'});
  const bar=el('progress','',{'aria-label':'图片保存进度'});
  const panel=editor(purpose==='group_photo'?'新增首页合照':'新增一般图片','assets','保存所选图片',async()=>{
    if(!items.length) throw issue('请先选择图片');
    await send(items.filter(i=>!i.done));
    if(current(view)&&items.every(i=>i.done)) return items.length+' 张图片已上传成功';
  });
  function draw() {
    queue.replaceChildren(...items.map(item=>{
      const remove=button('移除',()=>{
        URL.revokeObjectURL(item.preview.src);state.urls.delete(item.preview.src);
        items.splice(items.indexOf(item),1);dirty();draw();
      },'danger');
      const tools=item.done?null:group('buttons',item.error?button('重试',async()=>{
        if(state.saving) return;
        const fields=panel.box.querySelector('fieldset');
        state.saving=fields.disabled=true;
        try { await send([item]); }
        finally {if(current(view)) state.saving=fields.disabled=false;}
      }):null,remove);
      const status=el('small',item.done?'上传成功':item.error?.message||'已选择，等待保存',{class:item.error?'error':'status'});
      return group('card',group('selection',item.preview,group('file-info',el('strong',item.file.name),
        el('small',sizeText(item.file.size)),status),tools),item.done?null:item.metadata.box);
    }));
    const success=items.filter(i=>i.done).length;
    bar.hidden=!items.length;bar.max=items.length||1;bar.value=success;
    progress.textContent=`已选择 ${items.length} / 10 张 · 已保存 ${success} 张`;
    state.dirty=items.some(i=>!i.done);
  }
  async function send(list) {
    dismissToast();
    let failure;
    for(const item of list) {
      if(!current(view)) return;
      progress.textContent='正在保存 '+item.file.name;
      try {
        await submitContent('assets',{id:item.id,metadata:{...item.metadata.read(),purpose}},null,{file:item.file});
        item.done=true;item.error=null;
      } catch(e) {if(!current(view)) return;item.error=e;failure??=e;}
      if(current(view)) draw();
    }
    if(failure&&current(view)) report(failure,'部分图片未保存，已成功的图片无需重传');
  }
  const zone=dropzone(false,files=>{
    if(items.length+files.length>10) return showToast('选择数量超限','本次最多选择 10 张图片，请移除多余项目。');
    for(const file of files) items.push({id:uniqueId(),file,preview:previewFile(file),metadata:metadataFields({},true,purpose)});
    draw();
  },true);
  panel.sections.append(card('选择图片',zone,progress,bar),queue);
  draw();work.replaceChildren(panel.box);work.focus();
}

// 预览列表不包含编辑表单数据。只在选中时读取最新记录，并丢弃过期的异步结果。
async function editOwner(key,id,restore=null) {
  const view=state.view;
  try {
    const [row]=await records(key,'?id='+encodeURIComponent(id));
    if(!current(view)) return;
    if(!row) throw issue('所选记录已移除，请重新选择。');
    return openEditor(key,row,restore);
  } catch(e){if(current(view)) report(e,'读取目标失败');}
}

// 资产页只管理已有历史，不允许把照片分配给其他成员。单张删除始终走成员版本检查。
async function managePortraits(id) {
  if(state.saving) return;
  const view=beginView(), back=()=>navigate('assets',true);
  work.replaceChildren(muted('正在读取历史照片…'));
  try {
    const [[row],refs]=await Promise.all([records('people','?id='+encodeURIComponent(id)),personReferences(id)]);
    if(!current(view)) return;
    if(!row) throw issue('成员已移除，请返回资产管理。');
    const title=memberName(row.data), grid=group('portrait-grid');
    const images=refs.portraitHistory||[];
    for(const item of images) {
      const remove=button('删除照片',async()=>{
        if(state.saving||!current(view)||!confirm('确认删除“'+title+'”的这张历史照片？当前照片不变，30 天内可从回收站恢复。')) return;
        state.saving=true;
        try {
          await api(contentPath('people')+'/'+encodeURIComponent(id),'PUT',
            {version:row.version,data:{removePortraitId:item.id}});
          if(current(view)) await finish('历史照片已移至回收站，30 天内可恢复','assets');
        } catch(e) {if(current(view)) report(e,'删除照片失败');}
        finally {if(current(view)) state.saving=false;}
      },'danger');
      grid.append(group('portrait-item',historyImage(id,item),el('small',localDate(item.at)),remove));
    }
    work.replaceChildren(group('stack',heading(title+' · 历史照片',button('返回资产管理',back),
      button('编辑成员',()=>openEditor('people',row),'primary')),card('历史照片 · '+images.length,
      muted('按换下时间排列。删除后保留 30 天，恢复后会回到这里。要更换当前照片，请编辑成员。'),
      images.length?grid:muted('暂无历史照片。'))));
    work.focus();
  } catch(e) {
    if(current(view)) {work.replaceChildren(button('返回资产管理',back));report(e,'读取历史照片失败');}
  }
}
async function assets() {
  const view=state.view;
  let serial=0;
  const tabs=group('tabs'), area=group('stack');
  function section(label,rows,groupPhoto) {
    const cards=group('gallery');
    for(const row of rows) {
      const d=row.data, key=groupPhoto==null?'people':'assets';
      const name=nameOf(key,d);
      const photo=key==='people'&&!d.portrait?muted('暂无当前照片'):
        external(d.url||d.portrait)?muted('外部图片'):row.fileSize===null?muted('找不到图片'):picture(key,d.id,'tile-image');
      const edit=()=>key==='assets'?openEditor(key,row):editOwner(key,d.id);
      const show=button('',edit,'tile-open');
      show.append(photo,shortTitle(name));
      cards.append(group('tile',show,group('tile-tools',el('small',sizeText(row.fileSize)),key==='assets'?
        rowActions(key,row):group('buttons',button('历史照片 · '+(d.historyCount||0),()=>managePortraits(d.id),'mini'),
          button('编辑成员',edit,'mini')))));
    }
    return group('stack compact',group('heading',el('h2',label+' · '+rows.length),
      groupPhoto==null?null:button('添加图片',()=>batchImages(groupPhoto?'group_photo':'other'),'','plus')),
      rows.length?cards:muted('暂无图片'));
  }
  async function draw(tab) {
    const tick=++serial;
    state.assetTab=tab; tabs.replaceChildren();
    for(const [id,label] of Object.entries({images:'图片',papers:'论文 PDF',other:'其他'})) {
      tabs.append(button(label,()=>draw(id),id===tab?'selected':'plain'));
    }
    // 只加载所选分类；慢请求不能覆盖后一次切换。
    area.replaceChildren(muted('正在读取…'));
    try {
      const [items,people]=await Promise.all([
        records(tab==='papers'?'publications':'assets','?view='+tab),
        tab==='images'?records('people','?view=images'):null
      ]);
      if (!current(view)||tick!==serial) return;
      show(tab,items,people);
    } catch(e) {
      if(!current(view)||tick!==serial) return;
      area.replaceChildren(button('重新读取',()=>draw(tab))); report(e,'读取资产失败');
    }
  }
  function show(tab,items,people) {
    if(tab==='images') {
      const images=items.filter(r=>isImage(r.data));
      area.replaceChildren(section('成员照片',people.filter(r=>r.data.portrait||r.data.historyCount),null),
        section('首页合照',images.filter(r=>r.data.metadata.purpose==='group_photo'),true),
        section('一般图片',images.filter(r=>r.data.metadata.purpose!=='group_photo'),false));
    } else if(tab==='papers') {
      const rows=items.filter(r=>r.data.pdfPath);
      area.replaceChildren(card('论文 PDF · '+rows.length,muted('可在论文编辑页替换、移除或重命名文件。'),
        table(['关联论文','文件名','大小','操作'],rows.map(r=>[shortTitle(r.data.title),filename(r.data.pdfPath),sizeText(r.fileSize),
          group('buttons nowrap',download('publications',r.data.id),button('编辑论文',()=>editOwner('publications',r.data.id)))]),'files')));
    } else {
      area.replaceChildren(group('buttons',button('添加文件',()=>openEditor('assets',null,null,'document'),'primary','plus'),
        button('添加外部链接',()=>openEditor('assets',null,null,'link'),'','plus')),
        group('card',table(['名称','类型','大小','操作'],items.filter(r=>!isImage(r.data)).map(r=>{
          const link=external(r.data.url);
          return [assetName(r.data),link?'外部链接':'PDF',sizeText(r.fileSize),rowActions('assets',r,
            link?el('a','打开',{href:r.data.url,target:'_blank',rel:'noopener noreferrer'}):download('assets',r.data.id))];
        }))));
    }
  }
  await draw(state.assetTab); return group('stack',heading('资产管理'),tabs,area);
}

// 整条记录保留原 ID 和附件；单独替换下来的文件仍需管理员指定去向。
function trashType(item) {
  if(item.kind==='assets') return item.groupPhoto?'首页合照':({images:'一般图片',pdf:'其他 PDF',other:'外部链接'})[item.category];
  return kinds[item.kind]||({people:'成员与校友',publications:'论文'})[item.kind];
}
function trashDetails(item) {
  // 使用纯文本展示原值，不执行个人简介中的 HTML 或外部链接。
  const d=item.data, lines=[];
  function add(label,value) {if(value) lines.push(label+'：'+value);}
  function photo(meta) {
    if(!meta) return;
    add('显示名称',meta.displayName); add('说明',meta.caption); add('拍摄年月',meta.takenAt?.slice(0,7)); add('来源',meta.credit); add('类型',meta.mimeType);
  }
  if(item.kind==='people') {
    add('姓名',memberName(d)); add('英文名',d.englishName);
    add('身份',roleName(d.role)+' · '+statusText(d.role,!d.alumniSince));
    add('毕业／离组年月',d.alumniSince); add('公开邮箱',d.publicEmail); add('研究方向',d.interests.join('、'));
    add('个人介绍',d.bioMarkdown); add('照片',filename(d.portrait));
    for(const link of d.links) add(link.label,link.url);
    add('原关联论文',item.relatedPapers.join('\n'));
  } else if(item.kind==='publications') {
    add('标题',d.title); add('作者',d.authors.map(a=>a.name+(a.personId?'（原关联成员）':'')).join('、'));
    add('年份',d.year); add('类型',types[d.type]); add('会议或期刊',d.venueName); add('简称',d.venueShortName); add('标签',d.tags?.join('、'));
    add('来源',d.sourceUrl); add('论文文件',filename(d.pdfPath));
  } else {
    add('地址',d.url); photo(d.metadata);
  }
  return el('div',lines.join('\n'),{class:'trash-details'});
}
async function trashPage(view) {
  const panel=group('stack'), tabs=group('tabs');
  const search=input('q','','search',{placeholder:'搜索名称',maxlength:200,'aria-label':'搜索回收站'});
  const order=select('order',{desc:'最近删除优先',asc:'最早删除优先'},'desc','删除时间排序');
  let serial=0, category='', page=1;
  async function restoreFile(item) {
    const pdf=item.category==='pdf';
    const refs=await api('admin/references?for=restore&file='+(pdf?'pdf':'image'));
    if(!current(view)) return;
    const rows=(pdf?['publications','assets']:['assets']).flatMap(key=>refs[key].map(ref=>[key,ref]));
    const target=select('target',{'new':pdf?'新增其他 PDF':'新增图片资产'},'new','恢复到');
    rows.forEach(([key,ref],i)=>target.append(el('option',pages[key]+' · '+ref.label,{value:'r'+i})));
    confirmAction('恢复文件','选择关联目标，核对后保存。目标已有的文件将被替换。','继续',async()=>{
      if(!current(view)) return;
      if(target.value==='new') return openEditor('assets',null,item);
      const [key,ref]=rows[Number(target.value.slice(1))];
      return editOwner(key,ref.id,item);
    });
    message.querySelector('p').after(field('恢复到',target,true));
  }
  async function restore(item,options={}) {
    if(state.saving||!current(view)) return;
    state.saving=true;
    try {
      await api('admin/trash/'+item.id+'/restore','POST',options);
      if(!current(view)) return;
      notice.textContent=item.kind==='portraits'?'已恢复到原成员的历史照片，当前照片不变。':'已恢复“'+item.name+'”及可用关联。';
      await load(page);
    } catch(e) {
      if(!current(view)) return;
      if(e.code==='restore_authors_changed') {
        confirmAction('部分作者关系已变化',e.message,'跳过冲突并恢复',()=>restore(item,{...options,confirm:true}));
      } else if(e.code==='pdf_name_taken'&&e.suggestion) {
        confirmAction('PDF 名称已被占用','建议改为 '+e.suggestion+'，保留现有文件。','使用建议名称',
          ()=>restore(item,{...options,pdfName:e.suggestion}));
      } else report(e,'恢复失败');
    } finally {if(current(view)) state.saving=false;}
  }
  async function inspect(item) {
    const result=await api('admin/trash?id='+encodeURIComponent(item.id));
    if(!current(view)) return;
    confirmAction('删除前的资料',trashType(item)+' · '+item.name,'恢复',()=>restore(item));
    const detail=result.items[0], info=trashDetails(detail);
    if(detail.attachment==='image') info.prepend(picture('trash',item.id,'trash-image'));
    if(detail.attachment==='pdf') info.prepend(download('trash',item.id));
    message.querySelector('p').after(info);
  }
  function row(item) {
    const record=['assets','people','publications'].includes(item.kind);
    const days=Math.max(0,Math.ceil((Date.parse(item.expiresAt)-Date.now())/86400000));
    const remaining=el('span',days?'剩 '+days+' 天':'已到期',{class:days<=3?'badge urgent':'badge',title:localDate(item.expiresAt)});
    const handle=fn=>()=>fn(item).catch(e=>{if(current(view)) report(e);});
    const preview=record?button('查看',handle(inspect)):item.category==='pdf'?download('trash',item.id):picture('trash',item.id);
    const recover=item.recoverable===false?muted('缺少原成员信息'):button(item.kind==='portraits'?'恢复到本人历史':'恢复',
      record||item.kind==='portraits'?()=>restore(item):handle(restoreFile));
    return [shortTitle(item.name),trashType(item),item.deletedBy||'未知',localDate(item.deletedAt),remaining,
      group('buttons nowrap',preview,recover)];
  }
  async function load(next) {
    const tick=++serial;
    const params=new URLSearchParams({limit:25,offset:(next-1)*25,order:order.value});
    if(category) params.set('category',category);
    if(search.value.trim()) params.set('q',search.value.trim());
    try {
      const data=await api('admin/trash?'+params);
      if(!current(view)||tick!==serial) return;
      if(!data.items.length&&next>1) return load(Math.max(1,Math.ceil(data.total/25)));
      page=next;
      panel.replaceChildren(data.total?table(['名称','类型','删除人员','删除时间','剩余时间','操作'],data.items.map(row)):
        muted('暂无符合条件的记录'),pager(data.total,page,load));
    } catch(e) {
      if(!current(view)||tick!==serial) return;
      panel.replaceChildren(button('重试',()=>load(next))); report(e,'读取回收站失败');
    }
  }
  function drawTabs() {
    tabs.replaceChildren();
    for(const [key,label] of Object.entries({'':'全部',people:'成员与校友',publications:'论文',images:'图片',pdf:'PDF',other:'其他'})) {
      tabs.append(button(label,()=>{category=key;drawTabs();return load(1);},key===category?'selected':'plain'));
    }
  }
  order.addEventListener('change',()=>load(1));
  search.addEventListener('keydown',e=>{if(e.key==='Enter') return load(1);});
  search.addEventListener('search',()=>load(1));
  drawTabs(); await load(1);
  return group('stack',heading('回收站'),group('card',muted('移除后保留 30 天。恢复记录会同时恢复附件和仍有效的关联，缺失的成员只保留作者署名。'),
    tabs,group('toolbar',search,order,button('查询',()=>load(1),'primary')),panel));
}

// 客户端即时说明规则，服务端独立校验。只把新密码发送给对应的账号接口。
function passwordChecks(value) {
  const groups=[/\p{Lu}/u,/\p{Ll}/u,/\p{Nd}/u,/[\p{P}\p{S}]/u].map(re=>re.test(value));
  return {groups,length:[...value].length>=8&&[...value].length<=128, enough:groups.filter(Boolean).length>=3};
}
function accountForm(create) {
  const view=state.view, login=input('login','','text',{autocomplete:'off',minlength:3,maxlength:80,pattern:'[a-z0-9][a-z0-9._\\-]{2,79}'}),
    name=input('displayName'), old=input('currentPassword','','password',{autocomplete:'current-password',maxlength:128}),
    password=input(create?'password':'newPassword','','password',{autocomplete:'new-password',minlength:8,maxlength:128}),
    confirmPassword=input('confirmPassword','','password',{autocomplete:'new-password',maxlength:128});
  const hints=group('chips');
  function rules(){
    const {groups,length}=passwordChecks(password.value);
    hints.replaceChildren(...['8–128 位','大写字母','小写字母','数字','符号'].map((label,i)=>{
      const ok=i===0?length:groups[i-1];return badge((ok?'✓ ':'')+label,ok?'':'dim');
    }));
  }
  password.addEventListener('input',rules);rules();
  const panel=editor(create?'新增管理员':'账号与密码',create?'users':'dashboard',create?'创建账号':'修改密码',async()=>{
    if(password.value!==confirmPassword.value) throw issue('两次密码不一致','confirmPassword');
    const checks=passwordChecks(password.value);
    if(!checks.length||!checks.enough) throw issue('请按提示设置符合要求的密码',create?'password':'newPassword');
    const account=create?login.value.trim():state.user.login;
    if(account&&account.toLowerCase()===password.value.toLowerCase())
      throw issue('密码不能与账号相同',create?'password':'newPassword');
    if(create) {
      await api('admin/users','POST',{displayName:name.value.trim(),login:login.value.trim(),password:password.value});
      return '管理员已创建';
    }
    await api('auth/password','POST',{currentPassword:old.value,newPassword:password.value});
    if(current(view)) showLogin('密码已修改，请重新登录');
  });
  panel.sections.append(card(create?'账号信息':'修改密码',
    create?group('grid two',field('显示名称',name,true),field('账号',login,true,'3–80 位小写字母、数字、点、下划线或连字符')) :
      group('stack',muted(state.user.displayName+' · '+state.user.login),field('当前密码',old,true)),
    field('新密码',password,true,'至少包含下面四类字符中的三类，避免常见密码和账号名。'),hints,
    field('确认新密码',confirmPassword,true)));
  return panel.box;
}
async function users() {
  const view=state.view, {items}=await api('admin/users'), enabled=items.filter(u=>u.active).length;
  async function toggle(user) {
    const label=user.active?'停用':'启用';
    if(state.saving||!confirm('确定'+label+'账号“'+user.login+'”？')) return;
    state.saving=true;
    try {
      await api('admin/users/'+user.id,'PATCH',{active:!user.active,version:user.version});
      if(current(view)) {
        if(user.id===state.user.id) showLogin('当前账号已停用');
        else await finish('账号已'+label);
      }
    }catch(e){if(current(view)) report(e);}
    finally{if(current(view)) state.saving=false;}
  }
  return group('stack',heading('管理员账号',button('新增管理员',()=>{
    if(!state.saving){beginView();work.replaceChildren(accountForm(true));}
  },'primary','plus')),group('card',table(['管理员','状态','创建时间','操作'],items.map(user=>{
    const action=button(user.active?'停用':'启用',()=>toggle(user),user.active?'danger':'');
    action.disabled=user.active&&enabled===1;
    if(action.disabled) action.title='必须保留至少一位启用的管理员';
    return [group('buttons',el('strong',user.displayName+' · '+user.login),user.id===state.user.id?badge('当前账号'):null),
      badge(user.active?'已启用':'已停用',user.active?'':'dim'),localDate(user.createdAt),action];
  }))));
}
async function auditPage(view) {
  const [accounts,refs]=await Promise.all([api('admin/users'),api('admin/references?for=audit')]);
  const labels=logLabels(refs);
  const actor=select('actor',{'':'全部人员',...Object.fromEntries(accounts.items.map(u=>[u.id,u.displayName+' · '+u.login]))},'','操作人');
  const action=select('action',{'':'全部操作',...actions},'','操作类型');
  const from=input('start','','date',{'aria-label':'开始日期'}),to=input('end','','date',{'aria-label':'结束日期'});
  const result=group('results');
  let serial=0;
  async function load(page) {
    // 同一页面可能连续切换筛选条件，只有最后一次查询可以更新列表或弹出错误。
    const tick=++serial;
    try {
      const params=new URLSearchParams({offset:(page-1)*25,limit:25});
      if(actor.value) params.set('actor',actor.value);
      if(action.value) params.set('action',action.value);
      // 按用户本地日历选取整天，结束边界取次日零点（不含），再转换为 API 接受的 UTC。
      if(from.value) params.set('start',new Date(from.value+'T00:00:00').toISOString());
      if(to.value) {
        const date=new Date(to.value+'T00:00:00');date.setDate(date.getDate()+1);params.set('end',date.toISOString());
      }
      const data=await api('admin/audit?'+params);
      if(!current(view)||tick!==serial) return;
      result.replaceChildren(...logWarnings(data),logRows(data.items,accounts.items,labels),pager(data.total,page,load));
    }catch(e){if(current(view)&&tick===serial) report(e,'读取记录失败');}
  }
  const bar=group('toolbar',actor,action,from,el('span','至'),to,button('查询',()=>load(1),'primary'));
  await load(1);
  return group('stack',heading('操作记录'),group('card',bar,result));
}
start();
