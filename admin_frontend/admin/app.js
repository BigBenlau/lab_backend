// 原生 DOM 表單；不使用 innerHTML、localStorage 或第三方腳本。
// schema 只決定欄位；真正的授權、容量與關聯驗證全部由 API 執行。
const $ = (selector) => document.querySelector(selector);
const state = { user: null, csrf: '', schemas: {}, refs: {}, dirty: false, page: 'dashboard', nextPage: 'dashboard', view: 0, epoch: 0 };
const titles = { people: '成员与校友', publications: '论文', assets: '资产链接' };
const pages = { dashboard: '总览', profile: '个人主页', ...titles, users: '管理员账户', audit: '操作纪录', account: '修改密码' };
const labels = { metadata: '资产描述', purpose: '用途（group_photo＝首页合照，other＝其他）', mimeType: '媒体类型', alt: '替代文字', caption: '说明', credit: '来源／作者', pdfPath: 'PDF 路径（/assets/...pdf，无档案时选择 null）', id: 'ID（稳定识别码）', name: '名称', title: '标题／职衔', authors: '作者（依显示顺序）', personId: '关联成员', year: '年份', venue: '出版会议／期刊', sourceUrl: '来源网址', familyName: '姓氏', givenName: '名字', englishName: '英文名（可留空）', portrait: '个人照片', bioMarkdown: '个人介绍（Markdown）', links: '链接', memberships: '身份／成员类别', alumniSince: '毕业年月（仅校友，YYYY-MM，可留空）', isCurrent: '目前身份', publicEmail: '公开 Email', role: '角色', displayName: '显示名称' };
const relations = { personId: 'people' };

// ── 共用 DOM 與 API 操作 ──
// 建立純文字 DOM 節點，避免內容被當作 HTML 執行。
function element(tag, text, attrs = {}) {
  const el = document.createElement(tag);
  if (text !== undefined && text !== null) el.textContent = text;
  for (const [key, value] of Object.entries(attrs)) el.setAttribute(key, value);
  return el;
}
// 建立不會意外提交表單的按鈕，綁定操作事件。
function button(text, action, attrs = {}) {
  const el = element('button', text, { type: 'button', ...attrs });
  el.addEventListener('click', action);
  return el;
}
// 以純文字顯示操作結果或錯誤。
function notice(message, error = false) {
  $('#notice').textContent = message;
  $('#notice').className = error ? 'error' : '';
}
// 僅允許已知頁面；網址不能決定任意 API 路徑。
function pageFromHash() {
  const page = location.hash.replace(/^#\//, '');
  return Object.hasOwn(pages, page) ? page : 'dashboard';
}
// pushState 不額外觸發 hashchange，避免同一頁重複讀取。
function pageURL(page, replace = false) {
  if (location.hash !== `#/${page}`) history[replace ? 'replaceState' : 'pushState'](null, '', `#/${page}`);
}
// 過期或登出時移除私人表單與憑證；epoch 使尚未完成的舊請求失效。
function showLogin(message = '') {
  if (state.user) state.nextPage = state.page;
  state.epoch += 1; state.view += 1;
  state.user = null; state.csrf = ''; state.schemas = {}; state.refs = {}; state.dirty = false;
  $('#admin-shell').hidden = true; $('#login-page').hidden = false;
  $('#workspace').replaceChildren(); $('#navigation').replaceChildren(); $('#identity').textContent = '';
  $('#login-form').reset(); $('#login-error').textContent = message;
  notice(''); pageURL('login', true); document.title = '管理员登录 · CASINO Lab 内容管理';
  $('#login-form').querySelector('[name=login]').focus();
}
// 頁面切換或登入身份改變後，舊的非同步結果不得覆蓋目前畫面。
function currentView(view) {
  return Boolean(state.user) && view === state.view;
}
// 統一同源 Cookie、CSRF、no-store 及錯誤訊息處理。
async function api(path, options = {}) {
  const epoch = state.epoch;
  const response = await fetch(path, {
    method: options.method || 'GET', credentials: 'same-origin', cache: 'no-store',
    headers: { ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...(state.csrf ? { 'X-CSRF-Token': state.csrf } : {}) },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const data = await response.json().catch(() => ({ detail: '服务回应格式不正确' }));
  if (epoch !== state.epoch) throw new Error('先前工作阶段的请求已取消');
  if (!response.ok) {
    if (response.status === 401 && !path.endsWith('/login') && !path.endsWith('/session')) showLogin('登录已失效，请重新登录；未保存内容已清除。');
    const fields = data.fields ? `：${data.fields.map((p) => p.join('.')).join('、')}` : '';
    const detail = ({ '帳號或密碼無效': '账号或密码无效', '請重新登入': '请重新登录', '資料已被修改；請另開頁面核對，本頁輸入仍保留': '资料已被修改，请重新核对版本；当前输入已保留' })[data.detail] || data.detail || '操作失败';
    throw Object.assign(new Error(`${detail}${fields}`), { status: response.status });
  }
  return data;
}
// ── JSON Schema 表單 ──
// 將 JSON Schema 的 $ref 展開為同一份規格中的定義。
function resolve(schema, root) {
  if (schema.$ref) return root.$defs[schema.$ref.split('/').at(-1)];
  return schema;
}
// 取得可空欄位的非 null 型別，供表單選擇元件。
function nonnull(schema, root) {
  schema = resolve(schema, root);
  return resolve(schema.anyOf?.find((s) => s.type !== 'null') || schema, root);
}
// 依規格建立空表單值；不使用 lab.json 範例內容。
function initial(schema, root, key = '') {
  schema = resolve(schema, root);
  if ('default' in schema) return structuredClone(schema.default);
  if (schema.anyOf?.some((s) => s.type === 'null')) return null;
  if (schema.enum) return schema.enum[0];
  if (schema.type === 'object') return Object.fromEntries(Object.entries(schema.properties).filter(([, s]) => !s.readOnly).map(([k, s]) => [k, initial(s, root, k)]));
  if (schema.type === 'array') return [];
  if (schema.type === 'boolean') return false;
  if (schema.type === 'integer' || schema.type === 'number') return key === 'year' ? new Date().getFullYear() : (schema.minimum || 0);
  return '';
}

// 每個欄位回傳 read()，讓巢狀陣列保持順序，不需框架或隱藏的狀態同步。
function field(key, spec, value, root, context = {}) {
  spec = resolve(spec, root);
  const schema = nonnull(spec, root);
  const nullable = spec.anyOf?.some((s) => s.type === 'null');
  const box = element('div', null, { class: 'field' });
  if (spec.readOnly) {
    return { box: document.createDocumentFragment(), read: () => value };
  }
  if (schema.type === 'object') {
    const group = element('fieldset');
    group.append(element('legend', labels[key] || key));
    const children = Object.entries(schema.properties).map(([k, s]) => [k, field(k, s, value?.[k] ?? initial(s, root, k), root, context)]);
    children.forEach(([, child]) => group.append(child.box));
    box.append(group);
    let absent;
    if (nullable) {
      const option = element('label', '不设置照片');
      absent = element('input', null, { type: 'checkbox' }); absent.checked = value === null;
      group.disabled = absent.checked;
      absent.addEventListener('change', () => { group.disabled = absent.checked; });
      option.prepend(absent); box.prepend(option);
    }
    return { box, read: () => absent?.checked ? null : Object.fromEntries(children.map(([k, child]) => [k, child.read()]).filter(([, v]) => v !== undefined)) };
  }
  if (schema.type === 'array') {
    const group = element('fieldset');
    group.append(element('legend', labels[key] || key));
    const rowsBox = element('div');
    const rows = [];
    // DOM 順序始終跟隨 rows；論文作者順序不可排序丟失。
    function reorder() { rowsBox.replaceChildren(...rows.map((row) => row.el)); }
    // 新增一個可排序的陣列項目，所有變更同步標記未儲存狀態。
    function add(item) {
      const row = { el: element('div', null, { class: 'array-row' }) };
      row.field = field('项目', schema.items, item, root, context);
      row.el.append(row.field.box);
      const controls = element('div', null, { class: 'row-actions' });
      for (const [label, delta] of [['上移', -1], ['下移', 1]]) {
        controls.append(button(label, () => {
          const index = rows.indexOf(row), next = index + delta;
          if (next >= 0 && next < rows.length) {
            [rows[index], rows[next]] = [rows[next], rows[index]];
            state.dirty = true; reorder();
          }
        }));
      }
      controls.append(button('移除', () => { rows.splice(rows.indexOf(row), 1); state.dirty = true; reorder(); }));
      row.el.append(controls); rows.push(row); reorder();
    }
    (value || []).forEach(add);
    group.append(rowsBox, button('新增一项', () => {
      if (rows.length >= (schema.maxItems || 1000)) return notice('已达此字段上限', true);
      add(initial(schema.items, root)); state.dirty = true;
    }));
    box.append(group);
    return { box, read: () => rows.map((row) => row.field.read()) };
  }
  const label = element('label', `${labels[key] || key} (${key})`);
  let input;
  if (relations[key] || schema.enum) {
    input = element('select');
    if (relations[key]) {
      input.append(element('option', '未指定', { value: '' }));
      for (const item of state.refs[relations[key]] || []) input.append(element('option', item.label, { value: item.id }));
      if (value && ![...input.options].some((o) => o.value === value)) input.append(element('option', `${value}（目前不可读）`, { value }));
    } else {
      schema.enum.forEach((v) => input.append(element('option', v, { value: v })));
    }
    input.value = value ?? '';
  } else if (schema.type === 'boolean') {
    input = element('input', null, { type: 'checkbox' }); input.checked = Boolean(value);
  } else if (schema.type === 'integer' || schema.type === 'number') {
    input = element('input', null, { type: 'number', step: schema.type === 'integer' ? '1' : 'any' });
    input.value = value ?? '';
    if (schema.minimum !== undefined) input.min = schema.minimum;
    if (schema.exclusiveMinimum !== undefined) input.min = schema.exclusiveMinimum + 1;
    if (schema.maximum !== undefined) input.max = schema.maximum;
  } else {
    input = element(/Markdown|caption/.test(key) ? 'textarea' : 'input');
    // 年月欄位直接回傳YYYY-MM，不轉成Date或補日期，避免時區造成月份偏移。
    if (key === 'alumniSince') {
      input.setAttribute('type', 'month');
      input.setAttribute('min', '0001-01');
      input.setAttribute('max', '9999-12');
      input.setAttribute('placeholder', 'YYYY-MM');
    }
    input.value = value ?? '';
    input.maxLength = schema.maxLength || 50000;
    if (schema.minLength) input.minLength = schema.minLength;
    if (schema.pattern) input.pattern = schema.pattern;
  }
  input.disabled = key === 'id' && context.existing;
  label.append(input); box.append(label);
  let nullInput;
  if (nullable && !relations[key]) {
    const nullLabel = element('label', '保持 null（未提供）', { class: 'null-option' });
    nullInput = element('input', null, { type: 'checkbox' }); nullInput.checked = value === null;
    input.disabled ||= nullInput.checked;
    nullInput.addEventListener('change', () => { input.disabled = nullInput.checked; });
    nullLabel.prepend(nullInput); box.append(nullLabel);
  }
  return { box, read: () => {
    if (nullInput?.checked || (nullable && relations[key] && !input.value)) return null;
    if (schema.type === 'boolean') return input.checked;
    if (schema.type === 'integer' || schema.type === 'number') {
      if (input.value === '') throw new Error(`${key} 需要数值，或明确选择 null`);
      return Number(input.value);
    }
    return input.value;
  } };
}

// ── 內容管理 ──
// 組合欄位元件與 read()，儲存時才讀取目前輸入。
function formFields(schema, data, existing, autoId) {
  const fields = Object.entries(schema.properties).filter(([key]) => !autoId || key !== 'id').map(([key, spec]) => [key, field(key, spec, data[key], schema, { existing })]);
  return { nodes: fields.map(([, item]) => item.box), read: () => Object.fromEntries(fields.map(([key, item]) => [key, item.read()]).filter(([, v]) => v !== undefined)) };
}
// 新增/編輯完整記錄，帶版本提交；錯誤時保留使用者輸入。
function editContent(resource, record = null) {
  const view = state.view;
  const schema = state.schemas[resource], data = record?.data || initial(schema, schema);
  const workspace = $('#workspace'); workspace.replaceChildren(element('h2', `${record ? '编辑' : '新增'}：${titles[resource]}`));
  workspace.append(element('p', '保存后立即更新公开网站内容。'));
  if (resource === 'people') workspace.append(element('p', '毕业年月仅供校友：至少一项身份，且所有「目前身份」均取消勾选；其他成员请保持 null。转回现任身份时须先清空毕业年月。'));
  // 建立／修改資訊是伺服器維護的整體，只展示、不加入可編輯表單。
  if (record?.created && record?.updated) {
    workspace.append(element('p', `建立：${record.created.at} · ${record.created.by}`),
      element('p', `更新：${record.updated.at} · ${record.updated.by}`));
  }
  // 關聯只讀展示；編輯論文 authors.personId 才會變更來源，不另存反向清單。
  if (resource === 'people' && record) {
    const related = element('section'); related.append(element('h3', '关联论文'));
    for (const id of data.publicationIds || []) {
      const paper = (state.refs.publications || []).find((item) => item.id === id);
      related.append(element('p', paper?.label || '论文名称未载入'));
    }
    if (!data.publicationIds?.length) related.append(element('p', '目前没有关联论文。请在论文作者中选择此成员。'));
    workspace.append(related);
  }
  const autoId = resource === 'people' || resource === 'publications';
  // HTTP 測試也支援 getRandomValues，新增時建立一次，重試沿用同一識別碼。
  const id = autoId ? (record?.data.id || Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('')) : null;
  const form = element('form'), controls = formFields(schema, data, Boolean(record), autoId);
  // 整組鎖定避免等待回應時繼續輸入，被成功回應覆蓋；不改動子欄位原本的disabled狀態。
  const fields = element('fieldset'); fields.append(...controls.nodes); form.append(fields);
  form.addEventListener('input', () => { state.dirty = true; });
  form.addEventListener('change', () => { state.dirty = true; });
  const error = element('p', '', { role: 'alert', class: 'error' });
  const save = element('button', '保存', { type: 'submit' });
  form.append(error, save, button('返回列表', () => navigate(resource)));
  form.addEventListener('submit', async (event) => {
    event.preventDefault(); error.textContent = ''; save.disabled = true; fields.disabled = true;
    try {
      const changed = controls.read();
      if (autoId) changed.id = id;
      // 提早提示跨欄位衝突並保留輸入；真正的限制仍由API及離線資料驗證執行。
      if (resource === 'people' && changed.alumniSince != null &&
          (!changed.memberships?.length || changed.memberships.some(member => member.isCurrent))) {
        throw new Error('只有已填身份且全部非现任的校友可填毕业年月，其他成员请保持 null');
      }
      const path = `/api/v1/admin/content/${resource}` + (record ? `/${encodeURIComponent(data.id)}` : '');
      const result = await api(path, { method: record ? 'PUT' : 'POST', body: { data: changed, version: record?.version ?? null } });
      if (!currentView(view)) return;
      state.dirty = false; notice('已保存'); editContent(resource, result);
    } catch (e) { error.textContent = `${e.message}。目前输入已保留。`; }
    finally { save.disabled = false; fields.disabled = false; }
  });
  workspace.append(form);
}
// 重新讀取關聯與內容清單；刪除同樣帶版本避免覆寫。
async function contentList(resource, view = state.view) {
  const [refs, result] = await Promise.all([api('/api/v1/admin/references'), api(`/api/v1/admin/content/${resource}`)]);
  if (!currentView(view)) return;
  state.refs = refs;
  const workspace = $('#workspace'); workspace.replaceChildren(element('h2', titles[resource]));
  // 30 人／300 篇僅用於性能規劃；畫面顯示實際數量，不當作新增限制。
  workspace.append(element('p', `${result.items.length} 笔记录`), button('新增', () => editContent(resource)));
  if (!result.items.length) {
    workspace.append(element('p', '目前没有记录，点选「新增」建立第一笔内容。', { class: 'empty-state' }));
    return;
  }
  const table = element('table', '', { class: 'content-list' });
  const header = element('tr'); ['名称', '操作'].forEach((s) => header.append(element('th', s))); table.append(header);
  for (const record of result.items) {
    const row = element('tr'), data = record.data, actions = element('td');
    const name = data.name || data.title || data.metadata?.alt || data.id;
    row.append(element('td', name, { title: name }));
    actions.append(button('开启', () => editContent(resource, record)));
    actions.append(button('删除', async () => {
      if (!confirm(`确定删除 ${name}？有关联的记录将拒绝删除。`)) return;
      try {
        await api(`/api/v1/admin/content/${resource}/${encodeURIComponent(data.id)}?version=${record.version}`, { method: 'DELETE' });
        if (currentView(view)) { await contentList(resource, view); if (currentView(view)) notice('已删除'); }
      } catch (e) { if (currentView(view)) notice(e.message, true); }
    }));
    row.append(actions); table.append(row);
  }
  workspace.append(table);
}
// 仅允许完整的网页或邮件链接；原始 HTML 永远不作为标记执行。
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
    const paragraph = doc.createElement('p'); inline(text, paragraph); target.append(paragraph);
  }
  if (!paragraphs.length) {
    const paragraph = doc.createElement('p'); paragraph.append(doc.createElement('br')); target.append(paragraph);
  }
}

function profileMarkdownFromEditor(root) {
  const escape = text => String(text).replace(/\u00a0/g, ' ').replace(/[\\*_[\]`<>~#]/g, '\\$&');
  function children(node) {
    let output = '';
    for (const child of node.childNodes) {
      const block = child.nodeType === 1 && ['p', 'div'].includes(child.tagName.toLowerCase());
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
  return children(root).replace(/\n{3,}/g, '\n\n').trim()
    .replace(/(^|\n)([\t ]*)([-+])(?=\s)/g, '$1$2\\$3')
    .replace(/(^|\n)([\t ]*)(\d+)\.(?=\s)/g, '$1$2$3\\.');
}

// 个人主页只更新简介及照片，保留姓名、身份、作者关联与其他既有资料。
function profileUpdate(record, bioMarkdown, portrait) {
  const data = { ...record.data, bioMarkdown, portrait };
  delete data.name; delete data.publicationIds;
  return { data, version: record.version };
}
// 图片预览只读同一个公开 assets 目录，不把管理凭证传给外站。
function profilePhotoURL(value) {
  try {
    const url = new URL(value, location.href);
    return url.hostname === location.hostname && url.pathname.startsWith('/assets/') ? url.pathname : '';
  } catch { return ''; }
}
// 沿用管理登录、CSRF 与版本更新；没有另建个人主页资料库或登录方式。
async function profilePage(view) {
  const [people, assets] = await Promise.all([api('/api/v1/admin/content/people'), api('/api/v1/admin/content/assets')]);
  if (!currentView(view)) return;
  const workspace = $('#workspace');
  workspace.replaceChildren(element('h2', '个人主页'), element('p', '直接修改文字、链接和照片，右侧即时预览。', { class: 'profile-intro' }));
  const picker = element('label', '选择要编辑的成员资料', { class: 'profile-picker' });
  const select = element('select', null, { 'aria-label': '选择成员资料' });
  select.append(element('option', '请选择成员', { value: '' }));
  people.items.forEach(record => select.append(element('option', record.data.name, { value: record.data.id })));
  picker.append(select); workspace.append(picker);
  workspace.append(element('p', '此处共用所选成员的公开资料；保存后，实验室成员页也会使用同一份简介及照片。', { class: 'muted' }));
  const body = element('div'); workspace.append(body);
  if (!people.items.length) body.append(element('p', '请先在「成员与校友」建立成员资料。'));
  let selected = '';
  select.addEventListener('change', () => {
    if (state.dirty && !confirm('目前有未保存内容，确定切换成员？')) { select.value = selected; return; }
    selected = select.value; state.dirty = false; body.replaceChildren();
    const record = people.items.find(item => item.data.id === selected);
    if (record) profileEditor(body, record, assets.items, select, view);
  });
}
// 表单以可视化文字编辑为主；Markdown 只在读取和保存时转换。
function profileEditor(container, record, assets, picker, view) {
  const form = element('form'), fields = element('fieldset'), grid = element('div', null, { class: 'profile-grid' });
  const panel = element('section', null, { class: 'profile-editor-panel' });
  const editor = element('div', null, { class: 'profile-richtext', contenteditable: 'true', role: 'textbox', 'aria-label': '个人简介', 'aria-multiline': 'true', spellcheck: 'true' });
  renderProfileMarkdown(record.data.bioMarkdown, editor);
  let bioDirty = false;
  const toolbar = element('div', null, { class: 'profile-toolbar', role: 'toolbar', 'aria-label': '简介格式' });
  const bold = button('加粗', () => { editor.focus(); document.execCommand('bold'); changed(true); });
  bold.addEventListener('mousedown', event => event.preventDefault());
  const addLink = button('插入或修改链接', () => {
    const selection = window.getSelection();
    const selectedRange = selection.rangeCount ? selection.getRangeAt(0) : null;
    const range = selectedRange && editor.contains(selectedRange.startContainer) && editor.contains(selectedRange.endContainer) ? selectedRange.cloneRange() : null;
    const node = range?.commonAncestorContainer;
    const anchor = (node?.nodeType === 1 ? node : node?.parentElement)?.closest('a');
    const dialog = element('dialog', null, { class: 'profile-dialog', 'aria-label': '编辑链接' });
    const linkForm = element('form'), textLabel = element('label', '链接文字'), urlLabel = element('label', '链接地址');
    const text = element('input', null, { required: '', 'aria-label': '链接文字' });
    const url = element('input', null, { required: '', type: 'url', 'aria-label': '链接地址', placeholder: 'https://example.com/' });
    text.value = anchor?.textContent || (range ? selection.toString() : ''); url.value = anchor?.getAttribute('href') || '';
    textLabel.append(text); urlLabel.append(url);
    const error = element('p', '', { class: 'error', role: 'alert' });
    linkForm.append(element('h3', '编辑链接'), textLabel, urlLabel, error, element('button', '套用链接', { type: 'submit' }), button('取消', () => dialog.close()));
    linkForm.addEventListener('submit', event => {
      event.preventDefault(); const href = safeProfileLink(url.value);
      if (!href) { error.textContent = '请输入有效的 HTTP、HTTPS 或邮件链接。'; return; }
      if (anchor && editor.contains(anchor)) { anchor.textContent = text.value; anchor.setAttribute('href', href); }
      else {
        const target = range || document.createRange();
        if (!range) { target.selectNodeContents(editor); target.collapse(false); }
        target.deleteContents(); target.insertNode(element('a', text.value, { href }));
      }
      changed(true); dialog.close(); editor.focus();
    });
    dialog.append(linkForm); dialog.addEventListener('close', () => dialog.remove());
    container.append(dialog); dialog.showModal(); text.focus();
  });
  addLink.addEventListener('mousedown', event => event.preventDefault());
  toolbar.append(bold, addLink);
  panel.append(element('h3', '简介与链接'), toolbar, editor);
  let portrait = record.data.portrait ? structuredClone(record.data.portrait) : null;
  const photoLabel = element('label', '照片地址'), photoURL = element('input', null, { 'aria-label': '照片地址', placeholder: '/assets/photo.jpg', maxlength: '2048' });
  photoURL.value = portrait?.url || ''; photoLabel.append(photoURL);
  const altLabel = element('label', '照片说明'), alt = element('input', null, { 'aria-label': '照片说明', maxlength: '500' });
  alt.value = portrait?.metadata.alt || record.data.name; altLabel.append(alt);
  const libraryLabel = element('label', '从资源库选择照片'), library = element('select', null, { 'aria-label': '资源库照片' });
  library.append(element('option', '选择已存在的图片', { value: '' }));
  assets.filter(item => item.data.metadata.mimeType.startsWith('image/')).forEach(item => library.append(element('option', item.data.metadata.alt || item.data.id, { value: item.data.id })));
  libraryLabel.append(library);
  panel.append(element('h3', '照片'), libraryLabel, photoLabel, altLabel, element('p', '可选择资源库中已有的照片。新图片需先由维护人员放入公开资源目录。', { class: 'muted' }));
  const previewPanel = element('section', null, { class: 'profile-preview-panel' }), preview = element('div', null, { class: 'profile-preview' });
  const previewBody = element('div'), previewImage = element('img', null, { alt: '' }), previewText = element('div');
  preview.append(element('h3', 'About Me')); previewBody.append(previewImage, previewText); preview.append(previewBody);
  previewPanel.append(element('h3', '即时预览'), preview);
  function readPortrait() {
    if (!photoURL.value.trim()) return null;
    const extension = photoURL.value.split(/[?#]/)[0].split('.').at(-1).toLowerCase();
    return { url: photoURL.value.trim(), metadata: { mimeType: ({ png: 'image/png', webp: 'image/webp', svg: 'image/svg+xml', jpg: 'image/jpeg', jpeg: 'image/jpeg' })[extension] || portrait?.metadata.mimeType || 'image/jpeg', caption: portrait?.metadata.caption ?? null, credit: portrait?.metadata.credit || '', alt: alt.value } };
  }
  function refresh() {
    renderProfileMarkdown(profileMarkdownFromEditor(editor), previewText);
    const url = profilePhotoURL(photoURL.value); previewImage.hidden = !url;
    if (url) previewImage.src = url; else previewImage.removeAttribute('src');
    previewImage.alt = alt.value;
  }
  function changed(textChanged = false) { if (textChanged === true) bioDirty = true; state.dirty = true; refresh(); }
  editor.addEventListener('input', () => changed(true));
  editor.addEventListener('paste', event => { event.preventDefault(); document.execCommand('insertText', false, event.clipboardData.getData('text/plain')); changed(true); });
  editor.addEventListener('drop', event => event.preventDefault());
  photoURL.addEventListener('input', changed); alt.addEventListener('input', changed);
  library.addEventListener('change', () => {
    const item = assets.find(entry => entry.data.id === library.value);
    if (item) { portrait = { url: item.data.url, metadata: item.data.metadata }; photoURL.value = portrait.url; alt.value = portrait.metadata.alt; changed(); }
  });
  const upload = element('input', null, { type: 'file', accept: '.json,application/json', 'aria-label': '汇入已提取的主页内容' });
  const importLabel = element('label', '汇入已提取的主页内容（选填）'); importLabel.append(upload);
  upload.addEventListener('change', async () => {
    const file = upload.files?.[0]; if (!file) return;
    try {
      if (file.size > 252 * 1024) throw new Error('内容档案过大');
      const data = JSON.parse(await file.text());
      if (!currentView(view) || !container.contains(form) || fields.disabled) return;
      if (typeof data.bioMarkdown !== 'string' || data.bioMarkdown.length > 50000) throw new Error('缺少有效的简介内容');
      if (data.portrait && (typeof data.portrait.url !== 'string' || !data.portrait.metadata)) throw new Error('照片资料格式不正确');
      renderProfileMarkdown(data.bioMarkdown, editor);
      if (Object.hasOwn(data, 'portrait')) { portrait = data.portrait; photoURL.value = portrait?.url || ''; alt.value = portrait?.metadata.alt || ''; }
      changed(true); notice('已载入到编辑区，按「保存修改」后才会更新后台。');
    } catch (error) { notice(error.message, true); }
  });
  panel.append(importLabel); grid.append(panel, previewPanel); fields.append(grid); form.append(fields);
  const error = element('p', '', { class: 'error', role: 'alert' }), save = element('button', '保存修改', { type: 'submit' });
  const actions = element('div', null, { class: 'profile-actions' }); actions.append(save, button('放弃修改', () => { if (!state.dirty || confirm('确定放弃尚未保存的修改？')) { state.dirty = false; container.replaceChildren(); profileEditor(container, record, assets, picker, view); } }));
  form.append(error, actions);
  form.addEventListener('submit', async event => {
    event.preventDefault(); fields.disabled = true; picker.disabled = true; editor.contentEditable = 'false'; error.textContent = '';
    actions.querySelectorAll('button').forEach(control => { control.disabled = true; });
    try {
      const result = await api(`/api/v1/admin/content/people/${encodeURIComponent(record.data.id)}`, { method: 'PUT', body: profileUpdate(record, bioDirty ? profileMarkdownFromEditor(editor) : record.data.bioMarkdown, readPortrait()) });
      if (!currentView(view) || !container.contains(form)) return;
      Object.assign(record, result); state.dirty = false; bioDirty = false; notice('已保存到后台。');
    } catch (e) { if (currentView(view) && container.contains(form)) error.textContent = `${e.status === 409 ? '资料已被修改，请重新核对版本' : e.message}。目前输入已保留。`; }
    finally { fields.disabled = false; picker.disabled = false; editor.contentEditable = 'true'; actions.querySelectorAll('button').forEach(control => { control.disabled = false; }); }
  });
  container.append(form); refresh();
}
// ── 總覽、帳戶與操作紀錄 ──
// 總覽只查管理 API 的關聯摘要；數量每次進入頁面重新取得。
async function dashboard(view) {
  const refs = await api('/api/v1/admin/references');
  if (!currentView(view)) return;
  const workspace = $('#workspace');
  workspace.replaceChildren(element('h2', '管理总览'), element('p', '选择一个功能开始管理内容。保存成功后，公开网站即可读取最新资料。', { class: 'muted' }));
  const stats = element('div', null, { class: 'stats-grid' });
  for (const key of ['people', 'publications', 'assets']) {
    const card = element('div', null, { class: 'stat-card' });
    card.append(element('span', titles[key]), element('strong', refs[key].length), button('前往管理', () => navigate(key)));
    stats.append(card);
  }
  const links = element('div', null, { class: 'quick-links' });
  for (const key of ['profile', 'users', 'audit', 'account']) links.append(button(pages[key], () => navigate(key)));
  workspace.append(stats, element('h3', '其他功能'), links);
}
// 帳戶頁只管理本機帳密，角色固定為 admin。
async function users(view = state.view) {
  const { items } = await api('/api/v1/admin/users');
  if (!currentView(view)) return;
  const workspace = $('#workspace');
  workspace.replaceChildren(element('h2', '管理员账户'), element('p', '新增账户后即可用账号密码登录；可在此启用或停用账户。'), button('新增管理员', () => newUser()));
  for (const user of items) {
    const row = element('div', null, { class: 'user-row' });
    row.append(element('span', `${user.displayName} · ${user.login}`));
    const active = element('input', null, { type: 'checkbox' }); active.checked = user.active;
    const activeLabel = element('label', '启用', { class: 'inline-label' }); activeLabel.prepend(active);
    const save = button('保存状态', async () => {
      save.disabled = true; active.disabled = true;
      try {
        await api(`/api/v1/admin/users/${encodeURIComponent(user.id)}`, { method: 'PATCH', body: { active: active.checked, version: user.version } });
        if (!currentView(view)) return;
        // 修改自己的帳戶會撤銷目前 Session，不能繼續使用舊憑證。
        if (user.id === state.user.id) return showLogin('账户已更新，请重新登录。');
        state.dirty = false; await users(view); if (currentView(view)) notice('账户状态已更新');
      } catch (e) { if (currentView(view)) notice(e.message, true); }
      finally { save.disabled = false; active.disabled = false; }
    });
    active.addEventListener('change', () => { state.dirty = true; });
    row.append(activeLabel, save); workspace.append(row);
  }
}
// 帳戶新增與密碼變更共用原生表單，欄位、確認密碼及送出狀態只實作一次。
function accountForm(title, description, fields, saveLabel, onSave) {
  const view = ++state.view, workspace = $('#workspace');
  workspace.replaceChildren(element('h2', title), element('p', description));
  const form = element('form', null, { method: 'post' });
  const group = element('fieldset'); form.append(group);
  for (const [name, text, attrs] of fields) {
    const label = element('label', text);
    label.append(element('input', null, { name, required: '', ...attrs })); group.append(label);
  }
  const error = element('p', '', { role: 'alert', class: 'error' });
  const submit = element('button', saveLabel, { type: 'submit' });
  form.append(error, submit, button('返回', () => navigate(state.page)));
  form.addEventListener('input', () => { state.dirty = true; });
  form.addEventListener('submit', async (event) => {
    event.preventDefault(); error.textContent = '';
    const data = Object.fromEntries(new FormData(form));
    submit.disabled = true; group.disabled = true;
    try {
      if (data.confirmPassword !== (data.newPassword ?? data.password)) throw new Error('两次密码不一致');
      delete data.confirmPassword;
      await onSave(data, view);
    } catch (e) { if (currentView(view)) error.textContent = e.message; }
    finally { submit.disabled = false; group.disabled = false; }
  });
  workspace.append(form);
}
// 新密碼欄位沿用同一組限制；目前密碼只檢查是否正確，不套新密碼下限。
const newPasswordAttrs = { type: 'password', minlength: '15', maxlength: '128', autocomplete: 'new-password' };
// 帳戶直接提交，不需要 TOTP 設定或暫存註冊狀態。
function newUser() {
  accountForm('新增管理员', '填写账号密码即可建立管理员；所有账户均有内容修改权限。', [
    ['displayName', '显示名称', { maxlength: '500' }],
    ['login', '登录名称（3–80 字符，小写英数、点、底线或连字号；首字为英数）', { pattern: '[a-z0-9][a-z0-9._-]{2,79}', maxlength: '80', autocomplete: 'off' }],
    ['password', '密码（15–128 字符）', newPasswordAttrs],
    ['confirmPassword', '再次输入密码', newPasswordAttrs],
  ], '建立账户', async (data, view) => {
    await api('/api/v1/admin/users', { method: 'POST', body: data });
    if (currentView(view)) { state.dirty = false; await navigate('users'); notice('管理员已建立'); }
  });
}
// 分頁查操作紀錄，不把全部歷史讀入瀏覽器；切頁時仍核對目前畫面版本。
async function audit(offset = 0, view = state.view) {
  const result = await api(`/api/v1/admin/audit?offset=${offset}`);
  if (!currentView(view)) return;
  if (result.warnings?.length) notice(result.warnings.join('；'), true);
  const workspace = $('#workspace'); workspace.replaceChildren(element('h2', '操作纪录'), element('p', `共 ${result.total} 笔纪录`));
  const table = element('table'), header = element('tr');
  ['时间', '操作者', '操作', '对象', '结果'].forEach((title) => header.append(element('th', title)));
  table.append(header);
  for (const row of result.items) {
    const tr = element('tr'); ['at', 'actor', 'action', 'target', 'result'].forEach((key) => tr.append(element('td', row[key]))); table.append(tr);
  }
  workspace.append(result.items.length ? table : element('p', '目前没有操作纪录。', { class: 'empty-state' }));
  const paging = element('div', null, { class: 'row-actions' });
  // 每次翻頁更新 view，避免快速點擊造成較舊的頁面回應蓋過新頁。
  const changePage = (next) => audit(next, ++state.view).catch((e) => notice(e.message, true));
  if (offset) paging.append(button('上一页', () => changePage(Math.max(0, offset - 100))));
  if (offset + 100 < result.total) paging.append(button('下一页', () => changePage(offset + 100)));
  workspace.append(paging);
}
// 密碼變更只要求目前密碼，成功後後端撤銷舊 Session，畫面回到登入頁。
function account() {
  accountForm('修改密码', '输入目前及新密码。变更成功后请重新登录。', [
    ['currentPassword', '目前密码', { type: 'password', maxlength: '128', autocomplete: 'current-password' }],
    ['newPassword', '新密码（15–128 字符）', newPasswordAttrs],
    ['confirmPassword', '再次输入新密码', newPasswordAttrs],
  ], '变更密码', async (data) => {
    await api('/api/v1/auth/password', { method: 'POST', body: data });
    showLogin('密码已变更，请重新登录。');
  });
}
// ── 導覽與登入狀態 ──
// hash 表示功能頁；切頁前確認未儲存變更，非同步回應只可更新原頁面。
async function navigate(page, replace = false) {
  if (!Object.hasOwn(pages, page)) page = 'dashboard';
  if (!state.user) { state.nextPage = page; showLogin(); return; }
  if (state.dirty && !confirm('目前有未保存输入，确定离开？')) { pageURL(state.page, true); return; }
  state.page = page; state.dirty = false;
  const view = ++state.view;
  pageURL(page, replace); notice(''); document.title = `${pages[page]} · CASINO Lab 内容管理`;
  for (const link of $('#navigation').querySelectorAll('a')) {
    if (link.getAttribute('href') === `#/${page}`) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  $('#workspace').replaceChildren(element('p', '正在读取…', { role: 'status' }));
  try {
    if (page === 'dashboard') await dashboard(view);
    else if (page === 'profile') await profilePage(view);
    else if (page === 'users') await users(view);
    else if (page === 'audit') await audit(0, view);
    else if (page === 'account') account();
    else await contentList(page, view);
  } catch (e) {
    if (currentView(view)) $('#workspace').replaceChildren(element('h2', pages[page]), element('p', e.message, { class: 'error', role: 'alert' }), button('重新读取', () => navigate(page, true)));
  }
  if (currentView(view)) $('#workspace').focus();
}
// 先確認身份及取得表單規格，才顯示登入後的側欄與操作頁。
async function signedIn(data) {
  if (data.user.role !== 'admin') throw new Error('后台仅限管理员使用');
  state.user = data.user; state.csrf = data.csrf;
  state.schemas = await api('/api/v1/admin/schema');
  $('#identity').textContent = state.user.displayName;
  const nav = $('#navigation'); nav.replaceChildren();
  for (const [key, title] of Object.entries(pages)) {
    const link = element('a', title, { href: `#/${key}` });
    link.addEventListener('click', (event) => { event.preventDefault(); navigate(key); });
    nav.append(link);
  }
  $('#login-form').reset(); $('#login-error').textContent = '';
  $('#login-page').hidden = true; $('#admin-shell').hidden = false;
  await navigate(state.nextPage, true);
}
// 載入時恢復 Cookie Session；正常未登入不顯示錯誤，服務故障則提示。
async function bootstrap() {
  state.nextPage = pageFromHash();
  const epoch = state.epoch;
  try { await signedIn(await api('/api/v1/auth/session')); }
  catch (e) { if (epoch === state.epoch) showLogin(e.status === 401 ? '' : e.message); }
}
// ── 頁面事件：表單與導覽只呼叫 API，不把憑證存入瀏覽器儲存。 ──
$('#login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget, submit = form.querySelector('[type=submit]'); submit.disabled = true;
  const epoch = ++state.epoch; // 明確登入優先於稍後回來的初始 Session 查詢。
  $('#login-error').textContent = '';
  try { await signedIn(await api('/api/v1/auth/login', { method: 'POST', body: Object.fromEntries(new FormData(form)) })); }
  catch (e) {
    if (epoch === state.epoch) showLogin(e.message);
  } finally { submit.disabled = false; }
});
$('#logout').addEventListener('click', async () => {
  if (state.dirty && !confirm('未保存输入将清除，确定登出？')) return;
  $('#logout').disabled = true;
  try { await api('/api/v1/auth/logout', { method: 'POST' }); showLogin('已登出。'); state.nextPage = 'dashboard'; }
  catch (e) { notice(e.message, true); }
  finally { $('#logout').disabled = false; }
});
window.addEventListener('hashchange', () => {
  if (state.user) navigate(pageFromHash(), true);
  else if (location.hash !== '#/login') { state.nextPage = pageFromHash(); pageURL('login', true); }
});
window.addEventListener('beforeunload', (event) => { if (state.dirty) { event.preventDefault(); event.returnValue = ''; } });
bootstrap();
