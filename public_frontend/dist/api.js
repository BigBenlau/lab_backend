// 公開頁只讀 API；固定設定由後端管理的 public/site.json 提供。
const idPattern = /^[A-Za-z0-9][A-Za-z0-9_-]{0,199}$/;
export const pdfPath = value => typeof value === 'string' && !/\s/.test(value) && /^\/assets\/(?:[A-Za-z0-9_-]+\/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.pdf$/i.test(value) ? value : '';

// 每次向同源 Nginx 讀取；錯誤交給畫面重試，不回退舊快照。
async function read(path, missingAllowed = false) {
  const response = await fetch(path, {
    cache: 'no-store', credentials: 'omit', headers: {Accept: 'application/json'},
    signal: AbortSignal.timeout(15000),
  });
  if (missingAllowed && response.status === 404) return null;
  if (!response.ok || !response.headers.get('content-type')?.startsWith('application/json')) {
    throw new Error('Invalid content response: HTTP ' + response.status);
  }
  return response.json();
}

// 固定設定不包含 people/publications，不能用來回退業務內容。
export const readSettings = () => read('/data/site.json');

// 一頁對應一個內容端點；不存在的 ID 由畫面顯示找不到。
export function readPage(page, id) {
  if (page === 'home' || page === 'news') return read('/api/home');
  if (page === 'member') return id ? (idPattern.test(id) && !/\s/.test(id) ? read('/api/people/' + encodeURIComponent(id), true) : null) : read('/api/people');
  if (page === 'publications') return read('/api/publications');
}

/** @param {import('../contracts/public-api').PublicPublication} row */
function paper(row) {
  // 缺少新版字段时让页面明确提示重试，避免把旧格式误当作无会议或无标签。
  if (!Array.isArray(row.tags) || !Array.isArray(row.authors) || !row.authors.length ||
      !Object.hasOwn(row,'venueName') || !Object.hasOwn(row,'venueShortName')) {
    throw new Error('Invalid publication response');
  }
  return {...row, pageUrl: '#publications/' + encodeURIComponent(row.id)};
}

/** @param {import('../contracts/public-api').PersonSummary} row */
export function displayName(row) {
  // 只按完整前缀去重，区分 Ben 和 Benny。
  const english = row.englishName?.trim(), name = row.name.trim();
  return english && !(name.toLowerCase()+' ').startsWith(english.toLowerCase()+' ') ? english+' '+name : name;
}

function person(row) {
  // 身份和状态由 API 计算，照片只属于本人，不加入品牌和合照列表。
  if (!['member','alumni'].includes(row.status) ||
      (row.status==='member' ? row.alumniSince!==null : !/^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(row.alumniSince)) ||
      (row.portrait!==null && typeof row.portrait!=='string')) {
    throw new Error('Invalid member response');
  }
  return {...row, name:displayName(row), interests:row.interests??[], links:row.links??[]};
}

// 只调整展示形状，不重排论文，不复制人与论文的双向关联。
export function pageData(base, page, id, payload) {
  const assets = [...base.assets];
  const data = {...base, assets, people: [], publications: []};
  if (page === 'home' || page === 'news') {
    const photos = payload.assets.map(({id,url,metadata}) => {
      if (metadata.purpose!=='group_photo' || !metadata.mimeType.startsWith('image/')) throw new Error('Invalid group photo');
      return {id:'api:group:'+id, url, caption:metadata.caption, takenAt:metadata.takenAt};
    });
    assets.push(...photos);
    data.siteSettings = {...base.siteSettings, heroPhotoAssetIds: photos.map(photo => photo.id)};
  } else if (page === 'member' && id) {
    if (payload) {
      if (payload.person.id!==id) throw new Error('Unexpected member response');
      data.people = [person(payload.person)];
      data.publications = payload.publications.map(paper);
    }
  } else if (page === 'member') {
    data.people = payload.map(person);
  } else if (page === 'publications') {
    data.publications = payload.map(paper);
  }
  return data;
}
