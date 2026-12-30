import type {PersonSummary, PublicPages, PublicPublication} from './models.ts';

// 与旧初始化来源的合成样例对应。Python 回归会把它与四个 API 的实际响应逐项比对。
const member: PersonSummary = {
  id:'person-alex', name:'Alex EXAMPLE', englishName:null, title:'PHD',
  portrait:null, status:'member', alumniSince:null,
};
const paper: PublicPublication = {
  id:'pub-example', title:'[Sample] Everyday privacy decisions', year:2026, type:'conference',
  venueName:'Example Conference', venueShortName:null, tags:['Privacy'], sourceUrl:null, pdfPath:null,
  authors:[
    {personId:member.id, name:'Alex Example'},
    {personId:null, name:'External Example'},
    {personId:'person-sam', name:'Sam Example'},
  ],
};

export default {
  home:{assets:[{
    id:'asset-group', url:'https://example.org/assets/group-photo.png',
    metadata:{mimeType:'image/png', caption:'Our group', takenAt:null, purpose:'group_photo'},
  }]},
  people:[member, {...member, id:'person-sam', name:'Sam EXAMPLE', status:'alumni', alumniSince:'2026-06'}],
  detail:{person:{
    ...member, bioMarkdown:'Sample profile for API integration.', interests:['Privacy'], publicEmail:null,
    links:[{label:'Website', url:'https://example.org/alex'}],
  }, publications:[paper]},
  publications:[paper],
} satisfies PublicPages;
