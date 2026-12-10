import assert from 'node:assert/strict';
import {readBilibiliPage} from '../app/extension/bilibili.js';
import {selectCapture} from '../app/extension/x.js';

const origin = 'https://www.bilibili.com';
const opus = origin + '/opus/934567890123456789';
const bv = 'BV123456789A';
const video = origin + '/video/' + bv + '/';
function navigate(href, initial = href) {
  globalThis.location = new URL(href);
  Object.defineProperty(globalThis, 'performance', {configurable:true,
    value:{getEntriesByType:() => [{name:initial}]}});
  globalThis.window = {};
}
const attr = value => ({getAttribute:() => value});
function installOpus() {
  const authors = [{module_author:{name:'Example', mid:9962, pub_ts:1700000000}}];
  const pics = [{url:'//i1.hdslb.com/bfs/article/first.png', width:600, height:900},
    {url:'https://i0.hdslb.com/bfs/article/second.gif', width:100, height:100}];
  const paragraphs = [{pic:{pics}}];
  const data = {id_str:'934567890123456789', modules:[...authors,{module_content:{paragraphs}}]};
  const frame = {querySelectorAll:() => [attr('//i1.hdslb.com/bfs/article/original.png@1192w.avif 1192w')],
    querySelector:() => attr('./saved_files/original.png@1192w.webp')};
  const para = {querySelectorAll:selector => selector === '.opus-pic-view .bili-dyn-pic__img picture' ? [frame] : []};
  const body = {innerText:'Fixture article', querySelectorAll:() => [para]};
  const view = {__vue__:{$props:{data}}, querySelector:selector => ({
    '.opus-module-content':body,
    '.opus-module-author__name':{textContent:'Visible name'},
    '.opus-module-title__text':{textContent:'Two pictures'}
  })[selector] || null, querySelectorAll:selector => selector === 'a.opus-module-extend__item' ? [
    {href:'https://search.bilibili.com/all?keyword=Art', querySelector:() => ({textContent:'Art'})},
    {href:'https://other.example/promoted', querySelector:() => ({textContent:'Advertisement'})}
  ] : []};
  globalThis.document = {querySelector:selector => selector === '.opus-detail .bili-opus-view' ? view : null};
  return {view, pics, data};
}

navigate(opus+'?from=fixture');
const {view, pics, data} = installOpus();
const article = readBilibiliPage();
assert.equal(article.site,'bilibili');
assert.equal(article.source_url,opus);
assert.deepEqual(article.assets.map(p => [p.url, p.width, p.height, p.capture_type]),[
  ['https://i1.hdslb.com/bfs/article/first.png',600,900,'image'],
  ['https://i0.hdslb.com/bfs/article/second.gif',100,100,'animation']
]);
assert.deepEqual(article.tags,['Art']);
assert.equal(article.author.id,'9962');
assert.equal(article.published_at,'2023-11-14T22:13:20.000Z');
assert.equal(selectCapture(article,'animation').assets[0].format,'gif');
pics[1].url = 'https://i1.hdslb.com.invalid/bfs/article/unrelated.gif';
assert.ok(readBilibiliPage().error);
pics[1].live_url = 'https://sample.invalid/movie';
assert.match(readBilibiliPage().error,/实况/);
data.id_str = '934567890123456788';
assert.ok(readBilibiliPage().error);
delete view.__vue__;
const visible = readBilibiliPage();
assert.equal(visible.published_at,null);
assert.equal(visible.assets[0].url,'https://i1.hdslb.com/bfs/article/original.png');
assert.equal(visible.author.name,'Visible name');
navigate(opus,origin + '/opus/123');
assert.ok(readBilibiliPage().error);

function track(kind, id, cid, width, height, bandwidth) {
  return {id, baseUrl:'https://fixture.bilivideo.com/path/' + cid + '-1-' + id + '.m4s?example=value',
    width,height, bandwidth, mimeType:kind+'/mp4', frameRate:'30'};
}
const higher = track('video',112,4567,1920,1080,3700000);
const chosen = track('video',64,4567,1280,720,1050000);
const lesser = track('video',32,4567,852,480,400000);
const audio = track('audio',32,4567,0,0,170000);
const play = {code:0,data:{dash:{duration:3600,video:[lesser,higher,chosen],audio:[
  {...audio,bandwidth:80000},audio]}}};
const ld = {'@type':'VideoObject',url:video,name:'Fixture film',description:'Moved',
  author:{name:'Creator',url:'https://space.bilibili.com/3456',image:'https://i1.hdslb.com/bfs/face/avatar.jpg'},
  datePublished:'2025-01-01T00:00:00Z',keywords:['Film']};
navigate(video+'?tracking=example');
globalThis.document = {querySelectorAll:selector => selector.includes('ld+json') ?
  [{textContent:JSON.stringify(ld)}] : [{textContent:'window.__playinfo__='+JSON.stringify(play)+';'}]};
const capture = readBilibiliPage();
assert.equal(capture.source_url,video);
assert.equal(capture.author.id,'3456');
assert.equal(capture.page_count,1);
assert.deepEqual(capture.tags,['Film']);
assert.deepEqual(selectCapture(capture,'video').assets.map(a => a.url),[chosen.baseUrl,audio.baseUrl]);
assert.deepEqual(capture.assets.map(a => a.kind),['video','audio']);

const firstPart = 1234;
navigate(video+'?p=2', video);
window.__INITIAL_STATE__ = {videoData:{bvid:bv, owner:{mid:12345,name:'Artist'},title:'Series',
  pages:[{page:1,cid:firstPart,part:'A'},{page:2,cid:4567,part:'B'}]}};
window.__playinfo__=play;
assert.equal(readBilibiliPage().title,'Series · P2 B');
assert.equal(readBilibiliPage().source_url,video+'?p=2');
window.__INITIAL_STATE__.videoData.pages[1].cid = firstPart;
assert.ok(readBilibiliPage().error);
window.__INITIAL_STATE__.videoData.pages[1].cid = 4567;
const direct = 'https://fixture.bilivideo.com/segment/4567-1-100.mp4';
window.__playinfo__={code:0,data:{durl:[{url:direct,size:100}]}};
assert.equal(readBilibiliPage().assets[0].url,direct);
window.__playinfo__.data.durl.push({url:direct,size:100});
assert.ok(readBilibiliPage().error);
window.__playinfo__.data={dash:{duration:30,video:[chosen],audio:[]}};
assert.ok(readBilibiliPage().error);
window.__playinfo__.data={is_preview:1,durl:[{url:direct}]};
assert.ok(readBilibiliPage().error);
navigate(origin+'/bangumi/play/ep123');
assert.ok(readBilibiliPage().error);
console.log('Bilibili Opus, BV playback, size selection, part identity and unsupported forms passed');
