import assert from 'node:assert/strict';
import {readFileSync, writeFileSync} from 'node:fs';
import example from './example.ts';
import {pageData} from '../dist/api.js';

// 这里只加载合成样例，验证四个响应之间的关系及实际页面转换，不请求网站。
const file = new URL('./example.json', import.meta.url);
const samples = JSON.parse(readFileSync(new URL('../../docs/public-api.samples.json', import.meta.url)));
function check({home,people,detail,publications}) {
  const base={siteSettings:{},assets:[],opportunities:[]};
  const ids=new Set(people.map(row=>row.id));
  assert.equal(ids.size,people.length);
  assert.equal(new Set(publications.map(row=>row.id)).size,publications.length);
  const current=people.find(person=>person.id===detail.person.id);
  assert.ok(current);
  for(const [key,value] of Object.entries(current)) assert.deepEqual(detail.person[key],value);
  for(const paper of publications) {
    assert(paper.authors.every(a=>a.name.trim()&&(a.personId===null||ids.has(a.personId))));
    assert(paper.tags.every(tag=>tag&&tag.trim()===tag));
    assert.equal(new Set(paper.tags.map(tag=>tag.toLowerCase())).size,paper.tags.length);
  }
  assert.deepEqual(detail.publications,publications.filter(p=>p.authors.some(a=>a.personId===current.id)));
  const directory=pageData(base,'member',null,people);
  const profile=pageData(base,'member',current.id,detail);
  assert.equal(directory.people.find(p=>p.id===current.id).name,profile.people[0].name);
  assert.deepEqual(directory.assets,[]);
  assert.equal(pageData(base,'home',null,home).assets.length,home.assets.length);
  assert.deepEqual(pageData(base,'publications',null,publications).publications.map(p=>p.id),publications.map(p=>p.id));
}
check(example);
check({home:samples['/api/v1/public/home'],people:samples['/api/v1/public/people'],
  detail:samples['/api/v1/public/people/member-example'],publications:samples['/api/v1/public/publications']});
if(process.argv.includes('--write')) writeFileSync(file,JSON.stringify(example,null,2)+'\n');
assert.deepEqual(JSON.parse(readFileSync(file)),example);
console.log('PASS: SQLite11 public API examples and page data.');
