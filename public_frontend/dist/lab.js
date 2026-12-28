import { readPage, pageData, readSettings, pdfPath } from './api.js';

// 仅同源管理页创建的预览框提供草稿，普通官网仍使用四个只读接口。
const editor = window.frameElement?.labPreview;
const content = document.querySelector('#content');
const dialog = document.querySelector('#detail-dialog');
let baseData, data, previousFocus, galleryIndex=0, routeVersion=0;
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const label = value => ({conference:'Conference',journal:'Journal',workshop:'Workshop'}[value] || value);
function safeUrl(value, asset=false) {
  if (!value) return '';
  try {
    const decoded=decodeURIComponent(value);
    if (asset && /^(?:\.\/|\/)assets\//.test(value) && !/[\\?#%\s\x00-\x1f\x7f]/.test(decoded) && !decoded.split('/').includes('..')) return value;
    const url=new URL(value);
    return ['http:','https:'].includes(url.protocol) && !url.username && !url.password ? url.href : '';
  } catch { return ''; }
}
function copy(key, value, markdown=false) {
  const html=markdown?prose(value):esc(value);
  if(!editor||!key) return html;
  const tag=markdown?'div':'span';
  return `<${tag} data-copy="${key}" tabindex="0">${html}</${tag}>`;
}
const link = (url, title, cls='text-link', key) => {
  // 成员和固定设置的 links 也允许站内 /assets/ 链接。
  const href=safeUrl(url,true);
  return href ? `<a class="${cls}" href="${esc(href)}" target="_blank" rel="noopener">${copy(key,title)} ↗</a>` : '';
};
const asset = id => data.assets.find(a => a.id === id);
function image(id, cls='', priority=false) {
  return imageUrl(asset(id)?.url,cls,priority);
}
function imageUrl(value, cls='', priority=false) {
  const url=safeUrl(value,true);
  return url ? `<img class="${cls}" src="${esc(url)}" ${priority?'fetchpriority="high"':'loading="lazy"'}>` : '';
}
// 只解析正文需要的粗体与链接；文本和属性分别跳脱，不接受原始 HTML。
function inlineMarkdown(value, allowLinks = true) {
  const text = String(value || '');
  const punctuation = /[!"#$%&'()*+,\-./:;<=>?@[\\\]^_`{|}~]/;
  function closing(token, start) {
    for (let i = start; i < text.length; i++) {
      if (text[i] === '\\' && punctuation.test(text[i + 1] || '')) { i++; continue; }
      if (text.startsWith(token, i)) return i;
    }
    return -1;
  }
  function safeLink(value) {
    const raw = value.trim();
    if (!raw || /[\u0000-\u0020\u007f]/.test(raw)) return '';
    try {
      const url = new URL(raw);
      if (!['http:', 'https:', 'mailto:'].includes(url.protocol) || url.username || url.password) return '';
      if (url.protocol === 'mailto:' && (!url.pathname || url.pathname.startsWith('//'))) return '';
      return url.href;
    } catch { return ''; }
  }
  let html = '', buffer = '';
  const flush = () => { html += esc(buffer); buffer = ''; };
  for (let i = 0; i < text.length;) {
    if (text[i] === '\\' && punctuation.test(text[i + 1] || '')) {
      buffer += text[i + 1]; i += 2; continue;
    }
    if (text.startsWith('**', i)) {
      const end = closing('**', i + 2);
      if (end > i + 2) {
        flush(); html += `<strong>${inlineMarkdown(text.slice(i + 2, end), allowLinks)}</strong>`;
        i = end + 2; continue;
      }
    }
    if (allowLinks && text[i] === '[') {
      const end = closing(']', i + 1);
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
          flush(); const href = safeLink(destination), label = inlineMarkdown(text.slice(i + 1, end), false);
          html += href ? `<a href="${esc(href)}" rel="noopener noreferrer">${label}</a>` : label;
          i = cursor; continue;
        }
      }
    }
    buffer += text[i++];
  }
  flush();
  return html;
}

// 只顯示段落、換行及清單；原始 HTML 一律跳脫，避免內容執行腳本。
function prose(value) {
  return String(value || '').split(/\n\s*\n/).filter(Boolean).map(block => block.split('\n').every(line=>line.startsWith('- ')) ? `<ul>${block.split('\n').map(line=>`<li>${inlineMarkdown(line.slice(2))}</li>`).join('')}</ul>` : `<p>${inlineMarkdown(block).replaceAll('\n','<br>')}</p>`).join('');
}
const pageKicker=()=>data?.siteSettings?.pageText?.pageKicker||data?.siteSettings?.name?.replace(/\s+Lab$/i,'')||'CASINO';
const heading = (title,description='',kicker=pageKicker(),titleKey,descriptionKey,kickerKey='pageKicker') => `<header class="page-heading">${kicker?`<p class="eyebrow">${copy(kickerKey,kicker)}</p>`:''}<h1>${copy(titleKey,title)}</h1>${description?`<p>${copy(descriptionKey,description)}</p>`:''}</header>`;
// 固定品牌名稱來自後端設定；文字仍先跳脫。
const fullName = value => copy('fullName',value);
function paperPage(p) {
  return /^#publications\/[a-zA-Z0-9_-]+$/.test(p.pageUrl) ? p.pageUrl : safeUrl(p.pageUrl);
}
function paperLink(p,title=p.title) {
  const url=paperPage(p);
  return url?`<a href="${esc(url)}" ${url.startsWith('#')?'':'target="_blank" rel="noopener"'}>${esc(title)}</a>`:esc(title);
}
function alumniDate(value) {
  const monthOnly=value.length===7;
  const date=new Date(monthOnly?`${value}-01`:value);
  return new Intl.DateTimeFormat('en', {year:'numeric',month:'long',...(monthOnly?{}:{day:'numeric'}),timeZone:'UTC'}).format(date);
}
// 旧版 site.json 没有 homeText，沿用原来的页面文案。
const homeLabel = (key, fallback) => data.siteSettings.homeText?.[key] ?? fallback;
const pageLabel = (key, fallback) => data.siteSettings.pageText?.[key] ?? fallback;

function photoStack() {
  const ids=data.siteSettings.heroPhotoAssetIds.filter(id=>asset(id));
  if(!ids.length)return '';
  galleryIndex=((galleryIndex%ids.length)+ids.length)%ids.length;
  return `<div class="photo-stack" aria-label="Lab photo album">${ids.map((id,i)=>{const depth=(i-galleryIndex+ids.length)%ids.length;return `<div class="stack-sheet" ${editor?'':`style="--depth:${depth}"`} ${depth?'aria-hidden="true"':''}><button class="stack-photo" data-photo="${esc(id)}" aria-label="View group photo ${i+1}" ${depth?'tabindex="-1"':''}>${image(id,'group-photo',depth===0)}</button></div>`;}).join('')}${ids.length>1?'<button class="gallery-arrow gallery-prev" data-gallery-step="-1" aria-label="Previous photo"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m14 6-6 6 6 6"/></svg></button><button class="gallery-arrow gallery-next" data-gallery-step="1" aria-label="Next photo"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m10 6 6 6-6 6"/></svg></button>':''}</div><div class="gallery-controls"><span class="gallery-count" role="status" aria-live="polite">${galleryIndex+1} / ${ids.length}</span><button class="gallery-expand" data-photo="${esc(ids[galleryIndex])}">${copy('photoLink',homeLabel('photoLink', 'View full photo'))} ↗</button></div>`;
}
function photo(id=data.siteSettings.heroPhotoAssetIds[0]) {
  if (!asset(id)) return '';
  return `<figure><button class="photo-button" data-photo="${esc(id)}" aria-label="View full group photo">${image(id,'group-photo',true)}</button><figcaption class="photo-caption"><span>${asset(id).caption?esc(asset(id).caption):copy('photoTitle',homeLabel('photoTitle', 'Our group'))}</span><button data-photo="${esc(id)}">${copy('photoLink',homeLabel('photoLink', 'View full photo'))} ↗</button></figcaption></figure>`;
}
function memberLink(person, name=person.name, cls='') {
  const url=`#member/${encodeURIComponent(person.id)}`;
  return url?`<a class="${cls}" href="${esc(url)}" ${url.startsWith('#')?'':'target="_blank" rel="noopener"'}>${esc(name)}</a>`:esc(name);
}
const authors = paper => paper.authors.map(a => {const person=data.people.find(p=>p.id===a.personId);return person?memberLink(person,a.name,'author-link'):a.personId?memberLink({id:a.personId,links:[]},a.name,'author-link'):esc(a.name);}).join(', ');
// 下載只接受後端契約允許的同源 PDF；來源頁保留原始 sourceUrl。
function paperActions(p) {
  const pdf=pdfPath(p.pdfPath);
  return [pdf?`<a href="${esc(pdf)}" download>${copy('downloadPdf',pageLabel('downloadPdf','Download PDF'))}</a>`:'',link(p.sourceUrl,pageLabel('sourceLink','Source'),'text-link','sourceLink')].join('');
}
const paperTags = p => p.tags?.length ? `<div class="tag-row">${p.tags.map(tag=>`<span class="tag">${esc(tag)}</span>`).join('')}</div>` : '';
const paperRow = p => `<article class="paper"><span class="paper-year">${p.year}</span><div><div class="paper-meta">${esc(label(p.type))} ${p.venueShortName?'· '+esc(p.venueShortName):''}</div><h3>${paperLink(p)}</h3><p>${authors(p)}</p><p>${esc(p.venueName)}</p><div class="paper-actions">${paperActions(p)}</div></div></article>`;
function home() {
  const s=data.siteSettings;
  const about=copy('aboutMarkdown',s.aboutMarkdown || s.introduction,true);
  const recruitmentLink=homeLabel('recruitmentLink', 'Our latest recruitment information');
  content.innerHTML=`<section class="hm-hero"><div class="hm-copy"><p class="eyebrow">${copy('institution',s.institution)} · ${copy('groupLabel',homeLabel('groupLabel', 'Research group'))}</p><h1 class="hero-wordmark">${image(s.wordmarkAssetId,'wordmark',true)}<span class="sr-only">${esc(s.name)}</span></h1><h2 class="lab-full-name">${fullName(s.fullName)}</h2><p class="hm-summary">${copy('introduction',s.introduction)}</p><div class="hm-actions"><a href="#publications">${copy('papersLink',homeLabel('papersLink', 'Our publications'))}</a><a href="#member">${copy('membersLink',homeLabel('membersLink', 'Meet the group'))} ↗</a></div></div><div id="home-gallery" class="hm-gallery">${photoStack()}</div></section>
    <section class="hm-about"><div><p class="eyebrow">${copy('aboutLabel',homeLabel('aboutLabel', 'ABOUT THE LAB'))}</p><h2>${copy('contact',homeLabel('contact', 'Contact'))}</h2><p class="recruiting-call">${copy('recruitment',homeLabel('recruitment', 'Are you looking for a PhD/RA position?'))} ${s.recruitmentUrl?link(s.recruitmentUrl,recruitmentLink,'text-link','recruitmentLink'):`<a class="text-link" href="#contact">${copy('recruitmentLink',recruitmentLink)} ↗</a>`}</p></div><div class="about-text">${about}</div></section>`;
}

// 官網與後台預覽共用這個標籤。只為在讀學生加上後綴，保留 API 的原始學位和個人簡介。
function memberTitle({title, status}) {
  return status==='member' && ['BSC','MSC','PHD'].includes(title) ? `${title} STUDENT` : title;
}

function people(id) {
  if(id){
    const p=data.people.find(p=>p.id===id);if(!p)return notFound();
    const related=data.publications;
    const portrait=imageUrl(p.portrait,'profile-portrait');
    content.innerHTML=`<a class="breadcrumb" href="#member">← ${copy('membersBack',pageLabel('membersBack','Members'))}</a>${heading(p.name,memberTitle(p),p.status==='alumni'?pageLabel('alumniLabel','ALUMNI'):pageLabel('memberLabel','MEMBER'),null,null,p.status==='alumni'?'alumniLabel':'memberLabel')}<div class="profile-layout">${portrait?`<aside>${portrait}</aside>`:''}<section><div class="prose">${prose(p.bioMarkdown||'')}</div>${p.interests.length?`<h2>${copy('interestsTitle',pageLabel('interestsTitle','Research interests'))}</h2><div class="tag-row">${p.interests.map(i=>`<span class="tag">${esc(i)}</span>`).join('')}</div>`:''}${emailLink(p.publicEmail)}<div class="profile-links">${p.links.map(l=>link(l.url,l.label)).join('')}</div>${p.alumniSince?`<p class="alumni-date"><time datetime="${esc(p.alumniSince)}">${esc(alumniDate(p.alumniSince))}</time></p>`:''}</section></div><section class="member-papers bottom-space"><div class="section-heading"><h2>${copy('memberPapers',pageLabel('memberPapers','Publications'))}</h2><span>${related.length} ${copy('papersCount',pageLabel('papersCount','papers'))}</span></div>${related.length?related.map(paperRow).join(''):`<p>${copy('emptyPapers',pageLabel('emptyPapers','No publications listed yet.'))}</p>`}</section>`;return;
  }
  const cards=status=>data.people.filter(p=>p.status===status)
    .map(p=>`<article class="person"><div class="avatar">${imageUrl(p.portrait)}</div>${p.title?`<span class="news-type">${esc(memberTitle(p))}</span>`:''}<h3>${memberLink(p)}</h3>${status==='alumni'&&p.alumniSince?`<p class="alumni-date"><time datetime="${esc(p.alumniSince)}">${esc(alumniDate(p.alumniSince))}</time></p>`:''}</article>`).join('');
  content.innerHTML=`<section aria-label="${esc(pageLabel('membersTitle','Members'))}">${heading(pageLabel('membersTitle','Members'),'',pageKicker(),'membersTitle')}<div class="people-grid" id="current-members">${cards('member')}</div></section><section aria-labelledby="alumni-heading"><h2 id="alumni-heading">${copy('alumniTitle',pageLabel('alumniTitle','Alumni'))}</h2><div class="people-grid" id="alumni-members">${cards('alumni')}</div></section>`;
}

function publications(id) {
  if(id){
    const p=data.publications.find(p=>p.id===id);if(!p)return notFound();
    content.innerHTML=`<a class="breadcrumb" href="#publications">← ${copy('allPapers',pageLabel('allPapers','All publications'))}</a>${heading(p.title,`${p.year}${p.venueName?' · '+p.venueName:''}`,label(p.type),null,null,null)}<article class="prose"><p>${authors(p)}</p>${paperTags(p)}<div class="paper-actions">${paperActions(p)}</div></article>`;return;
  }
  const count=data.publications.length;
  // 官网按接口顺序列出全部论文，搜索和标签筛选只在后台提供。
  content.innerHTML=heading(pageLabel('publicationsTitle','Publications'),'',pageKicker(),'publicationsTitle')+`<div class="results-line"><span id="paper-count" aria-live="polite">${count} ${count===1?copy('publicationUnit',pageLabel('publicationUnit','publication')):copy('publicationsUnit',pageLabel('publicationsUnit','publications'))}</span></div><div id="paper-results">${count?data.publications.map(paperRow).join(''):`<div class="empty"><h3>${copy('emptyPapers',pageLabel('emptyPapers','No publications listed yet.'))}</h3></div>`}</div>${data.siteSettings.publicationArchiveUrl?`<p class="source-note">${copy('archivePrefix',pageLabel('archivePrefix','Before 2023'))}: ${link(data.siteSettings.publicationArchiveUrl,pageLabel('archiveLink','Earlier publication archive'),'text-link','archiveLink')}</p>`:''}`;
}

// News 保留相簿展示；本系統沒有新聞管理或新聞 API。
function newsPage(id) {
  if(id)return notFound();
  content.innerHTML=heading(pageLabel('newsTitle','News & lab life'),pageLabel('newsDescription','Moments from the group.'),pageKicker(),'newsTitle','newsDescription')+`<div class="bottom-space">${data.siteSettings.heroPhotoAssetIds.map(id=>photo(id)).join('')}</div>`;
}
function emailLink(value) {
  const valid=value&&/^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$/.test(value);
  return valid?`<a class="contact-email" href="mailto:${esc(value)}">${esc(value)}</a>`:'';
}
function join() {
  const s=data.siteSettings,opportunities=data.opportunities.filter(o=>o.availability==='open'&&(!o.deadlineAt||Date.parse(o.deadlineAt)>=Date.now()));
  content.innerHTML=heading(pageLabel('contactTitle','Contact'),pageLabel('contactDescription','Research enquiries, collaboration, and PhD opportunities.'),pageKicker(),'contactTitle','contactDescription')+`<div class="join-grid"><section><h2>${copy('applicationTitle',pageLabel('applicationTitle','Application information'))}</h2>${opportunities.map((o,i)=>`<details ${i===0?'open':''}><summary>${esc(o.title)}</summary>${prose(o.bodyMarkdown)}${o.requirements.length?`<ul class="requirements">${o.requirements.map(r=>`<li>${esc(r)}</li>`).join('')}</ul>`:''}${o.applicationChecklist.length?`<p>${copy('materialsTitle',pageLabel('materialsTitle','Application materials'))}</p><ul class="application-materials">${o.applicationChecklist.map(c=>`<li>${esc(c)}</li>`).join('')}</ul>`:''}${link(o.applicationUrl,pageLabel('applyLink','Apply'),'text-link','applyLink')}${link(o.guidanceUrl,pageLabel('guidanceLink','Original guidance'),'text-link','guidanceLink')}</details>`).join('')}${s.recruitmentMarkdown?`<details><summary>${copy('timelineTitle',pageLabel('timelineTitle','Timeline, program & funding'))}</summary>${copy('recruitmentMarkdown',s.recruitmentMarkdown,true)}</details>`:''}</section><aside><p class="eyebrow">${copy('contactLabel',pageLabel('contactLabel','GET IN TOUCH'))}</p><h2>${copy('contactName',s.contactName || s.name)}</h2><p>${copy('institution',s.institution)}</p>${emailLink(s.publicEmail)}${s.publicEmail?`<div class="join-actions"><button class="button secondary" id="copy-email">${copy('copyEmailLabel',pageLabel('copyEmailLabel','Copy email'))}</button></div>`:''}<p id="email-status" class="dialog-status" role="status"></p><div class="profile-links">${s.links.map(l=>link(l.url,l.label)).join('')}</div></aside></div>`;
  document.querySelector('#copy-email')?.addEventListener('click',async()=>{try{await navigator.clipboard.writeText(s.publicEmail);document.querySelector('#email-status').textContent='Email address copied.';}catch{document.querySelector('#email-status').textContent='Select the email address above to copy it.';}});
}

function openDialog(html) {
  previousFocus=document.activeElement;document.querySelector('#dialog-body').innerHTML=`<div class="dialog-content">${html}</div>`;dialog.showModal();document.body.style.overflow='hidden';dialog.querySelector('.dialog-close').focus();
}
dialog.querySelector('.dialog-close').addEventListener('click',()=>dialog.close());
dialog.addEventListener('click',e=>{if(e.target===dialog){const r=dialog.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();}});
dialog.addEventListener('close',()=>{document.body.style.overflow='';if(previousFocus?.isConnected)previousFocus.focus();});
// 官网按浏览历史记录阅读点。管理预览在同一个 srcdoc 内切页，不改写后台的历史项。
if (!editor && 'scrollRestoration' in history) history.scrollRestoration='manual';
let nextReading;
function rememberPaper(event) {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const link=event.target.closest('a[href]');
  if (!link) return;
  if (link.matches('.breadcrumb[href="#publications"]')) {
    nextReading=history.state?.fromList;
    return;
  }
  const article=link.closest('#paper-results .paper');
  if (!article || !/^#(publications|member)\//.test(link.hash)) return;
  const title=article.querySelector('h3 a');
  const reading={hash:title.hash,top:title.getBoundingClientRect().top,y:window.scrollY};
  history.replaceState({...history.state,reading},'');
  nextReading=reading;
}
function restoreReading(reading) {
  // 接口返回后才有实际高度。优先按论文定位，原文已删除时退回原滚动距离。
  const link=reading && Array.from(content.querySelectorAll('#paper-results h3 a')).find(a=>a.hash===reading.hash);
  const top=link ? window.scrollY+link.getBoundingClientRect().top-reading.top : reading?.y || 0;
  window.scrollTo({top,behavior:'instant'});
  if (link) link.focus({preventScroll:true});
}
content.addEventListener('click',e=>{
  if(!editor) rememberPaper(e);
  const galleryControl=e.target.closest('[data-gallery-step]');
  if(galleryControl){
    const gallery=document.querySelector('#home-gallery'),sheets=[...gallery.querySelectorAll('.stack-sheet')];
    const step=Number(galleryControl.dataset.galleryStep);
    galleryIndex=(galleryIndex+step+sheets.length)%sheets.length;
    sheets.forEach((sheet,i)=>{
      sheet.getAnimations().filter(a=>a.id==='photo-switch').forEach(a=>a.cancel());
      const depth=(i-galleryIndex+sheets.length)%sheets.length;
      sheet.style.setProperty('--depth',depth);
      if(depth)sheet.setAttribute('aria-hidden','true');else sheet.removeAttribute('aria-hidden');
      sheet.querySelector('.stack-photo').tabIndex=depth?-1:0;
    });
    const front=sheets[galleryIndex];
    if(!matchMedia('(prefers-reduced-motion: reduce)').matches){
      const animation=front.animate([{opacity:.2,translate:`${step*20}px 0`},{opacity:1,translate:'0 0'}],{duration:360,easing:'ease-out'});
      animation.id='photo-switch';
    }
    gallery.querySelector('.gallery-count').textContent=`${galleryIndex+1} / ${sheets.length}`;
    gallery.querySelector('.gallery-expand').dataset.photo=front.querySelector('.stack-photo').dataset.photo;
    galleryControl.focus({preventScroll:true});return;
  }
  const photoButton=e.target.closest('[data-photo]');if(photoButton){openDialog(`<h2 id="dialog-title">${esc(asset(photoButton.dataset.photo)?.caption||homeLabel('photoTitle', 'Our group'))}</h2>${image(photoButton.dataset.photo)}`);return;}

});
function notFound(){content.innerHTML=heading('Page not found','The requested page is not available.')+'<div class="bottom-space"><a class="button secondary" href="#home">Return home</a></div>';}
function previewPage(page,id) {
  const {photos,people,publications}=editor.preview;
  if(page==='home'||page==='news') return photos;
  if(page==='publications') return publications;
  if(page==='member'&&!id) return people;
  if(page==='member') {
    const person=people.find(row=>row.id===id);
    return person?{person,publications:publications.filter(p=>p.authors.some(a=>a.personId===id))}:null;
  }
}

function bindCopy() {
  const settings=baseData.siteSettings;
  const fields={'.footer-name':'fullName','.footer-institution':'institution','#menu-label':'menu'};
  for(const [selector,key] of Object.entries(fields)) document.querySelector(selector).dataset.copy=key;
  const navKeys={'#home':'home','#member':'members','#publications':'publications','#news':'news'};
  document.querySelectorAll('#navigation a').forEach(a=>a.dataset.copy=navKeys[a.hash]);
  document.querySelectorAll('[data-copy]').forEach(node=>{
    const key=node.dataset.copy;
    const markdown=key==='aboutMarkdown'||key==='recruitmentMarkdown';
    const multiline=markdown||key==='introduction';
    node.tabIndex=0;
    let navigation;
    function edit(event) {
      clearTimeout(navigation);
      event.preventDefault();
      event.stopPropagation();
      if(node.hidden)return;
      const input=document.createElement(multiline?'textarea':'input');
      input.className='copy-editor';
      input.maxLength=multiline?50000:500;
      input.value=editor.data[key]||node.textContent;
      if(key==='aboutMarkdown'&&!editor.data[key]) input.value=settings.introduction;
      if(multiline)input.rows=markdown?7:3;
      node.hidden=true;
      node.after(input);
      input.focus();
      input.addEventListener('input',()=>{
        const value=input.value;
        editor.data[key]=value;
        const target=[settings.homeText,settings.pageText].find(group=>Object.hasOwn(group,key))||settings;
        target[key]=value;
        editor.change();
        document.querySelectorAll('[data-copy="'+key+'"]').forEach(item=>{
          if(markdown)item.innerHTML=prose(value|| (key==='aboutMarkdown'?settings.introduction:''));
          else item.textContent=value;
        });
      });
      input.addEventListener('blur',()=>{
        input.remove();
        node.hidden=false;
      });
      input.addEventListener('keydown',event=>{
        if(!event.isComposing&&(event.key==='Escape'||event.key==='Enter'&&!multiline)) {
          event.preventDefault();
          input.blur();
          node.focus();
        }
      });
    }
    node.ondblclick=edit;
    node.onkeydown=event=>{if(event.key==='Enter')edit(event);};
    node.onclick=event=>{
      event.preventDefault();
      event.stopPropagation();
      if(event.pointerType==='touch') return edit(event);
      // 单击沿用官网链接，双击时取消跳转并编辑链接文字。
      const href=node.closest('a')?.getAttribute('href');
      if(href?.startsWith('#')&&event.detail===1) {
        navigation=setTimeout(()=>editor.navigate(href.slice(1)),350);
      }
    };
  });
  document.querySelectorAll('.stack-sheet').forEach((sheet,index,all)=>{
    sheet.style.setProperty('--depth',(index-galleryIndex+all.length)%all.length);
  });
}

async function route(){
  if(!baseData)return;
  const version=++routeVersion;
  if(dialog.open)dialog.close();
  const [path]=(editor?editor.path:location.hash.slice(1)).split('?');
  const [rawPage='home',rawId]=(path||'home').split('/');
  const page=({people:'member',join:'contact'})[rawPage]||rawPage;
  let id;try{id=rawId?decodeURIComponent(rawId):undefined;}catch{return notFound();}
  if (nextReading && page==='publications') {
    history.replaceState({...history.state,[id?'fromList':'reading']:nextReading},'');
  }
  nextReading=undefined;
  const reading=!editor && page==='publications' && !id && history.state?.reading;
  content.className=page==='home'?'home-main':'wrap';
  document.querySelectorAll('#navigation a').forEach(a=>{if(a.hash===`#${page}`)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
  document.querySelector('#navigation').classList.remove('open');document.querySelector('#menu-toggle').setAttribute('aria-expanded','false');
  try {
    const pending=editor?previewPage(page,id):readPage(page,id);
    if(pending)content.innerHTML='<p class="loading" role="status">Loading the lab…</p>';
    const payload=await pending;
    if(version!==routeVersion)return;
    data=pageData(baseData,page,id,payload);
    if(page==='home')home();else if(page==='member')people(id);else if(page==='contact')join();else if(page==='publications')publications(id);else if(page==='news')newsPage(id);else notFound();
  }catch(error){if(version===routeVersion)showError(error,route);return;}
  document.title=`${content.querySelector('h1')?.textContent||data.siteSettings.name} · ${data.siteSettings.name}`;
  if(editor) {
    bindCopy();
    window.scrollTo(0,0);
  } else restoreReading(reading);
}
document.querySelector('#menu-toggle').addEventListener('click',()=>{const open=document.querySelector('#navigation').classList.toggle('open');document.querySelector('#menu-toggle').setAttribute('aria-expanded',String(open));});
document.querySelector('.skip').addEventListener('click',event=>{event.preventDefault();content.focus();content.scrollIntoView();});
window.addEventListener('hashchange',()=>{route();content.focus({preventScroll:true});});
function showError(error,retry){
  content.innerHTML=heading('The content could not be loaded','Please try again.')+'<button class="button" id="retry">Retry</button>';
  document.querySelector('#retry').onclick=retry;
  console.error('Lab data loading failed:',error);
}
async function start(){
  try{
    // 此檔只提供固定設定；頁面內容每次由四個 API 重新取得。
    const loaded=editor?editor.preview.site:await readSettings();
    if(!loaded.siteSettings || !Array.isArray(loaded.assets) || !Array.isArray(loaded.opportunities))throw new Error('Invalid site settings');
    data=baseData={...loaded,people:[],publications:[]};
    const labels = data.siteSettings.homeText;
    if (labels) {
      const keys = {'#home':'home', '#member':'members', '#publications':'publications', '#news':'news'};
      document.querySelectorAll('#navigation a').forEach(a => {
        if (labels[keys[a.hash]] != null) a.textContent = labels[keys[a.hash]];
      });
      if (labels.menu != null) document.querySelector('#menu-label').textContent = labels.menu;
    }
    document.querySelector('.footer-name').textContent=data.siteSettings.fullName;
    document.querySelector('.footer-institution').textContent=data.siteSettings.institution;
    const logo=safeUrl(asset(data.siteSettings.logoAssetId)?.url,true);
    if(logo){document.querySelector('.brand img').src=logo;document.querySelector('.brand img').hidden=false;document.querySelector('link[rel=icon]').href=logo;}
    const wordmark=safeUrl(asset(data.siteSettings.wordmarkAssetId)?.url,true);
    if(wordmark){document.querySelector('.footer-wordmark').src=wordmark;document.querySelector('.footer-wordmark').hidden=false;}
    if(editor) {
      editor.navigate=path=>{
        editor.path=path;
        editor.select(path);
        route();
      };
      document.addEventListener('click',event=>{
        const anchor=event.target.closest('a');
        if(!anchor||anchor.classList.contains('skip'))return;
        event.preventDefault();
        const href=anchor.getAttribute('href');
        if(href?.startsWith('#')&&!event.target.closest('[data-copy]')) editor.navigate(href.slice(1));
      });
    }
    await route();
  }catch(error){showError(error,start);}
}
start();
