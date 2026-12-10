import assert from 'node:assert/strict';
import {readTikTokPage} from '../app/extension/tiktok.js';

const origin = 'https://www.tiktok.com';
const id = '9007199254740993001', otherId = '9007199254740993002';
const creator = 'example.author';
const videoUrl = origin + '/@' + creator + '/video/' + id;
const photoUrl = origin + '/@' + creator + '/photo/' + id;
const cdn = (name, host = 'v16-webapp-prime.tiktok.com') => 'https://' + host + '/video/' + name + '?mime_type=video_mp4';
const picture = name => 'https://p16-common-sign.tiktokcdn.com/tos-alisg-p/' + name;
function variant(w, h, bitrate, link, format = 'mp4') {
  return {Format: format, Bitrate: bitrate, PlayAddr: {Width: w, Height: h, UrlList: [link]}};
}
function post() {
  return {
    id, author: {uniqueId: creator, nickname: 'Example Artist', avatarLarger: picture('avatar.jpeg')},
    desc: 'A public work\n#Two', createTime: '1704067200', textExtra: [{hashtagName: 'Two'}],
    contents: [{textExtra: [{hashtagName: 'Two'}, {hashtagName: 'Three'}]}], challenges: [{title: 'Two'}],
    video: {format: 'mp4', width: 320, height: 360, bitrate: 50, playAddr: cdn('direct'), bitrateInfo: [
      variant(6000,4000,9000,cdn('segmented'),'dash'),
      variant(1080,1920,1900,cdn('better')), variant(1080,1920,1500,cdn('lower-bitrate')),
      variant(4000,4000,8000,cdn('wrong', 'v16-webapp-prime.tiktok.com.example')),
      variant(4000,4000,8000,cdn('playlist.m3u8')), variant(720,1280,1050,cdn('normal'))
    ]}
  };
}
const current = post(), other = {...post(), id: otherId, desc: 'Other work'};
const rect = (top, bottom) => ({top, bottom, left: 10, right: 410, height: bottom - top, width:400});
const feedSel = 'article[data-e2e="recommend-list-item-container"]';
const searchSel = '[data-e2e="search_top-item"], [data-e2e="search_video-item"]';
globalThis.innerHeight = 800; globalThis.innerWidth = 1024;
function article(itemId, top, bottom, who = creator) {
  return {
    getBoundingClientRect: () => rect(top,bottom),
    querySelectorAll: () => [],
    querySelector(sel) {
      if (sel === '[data-more-menu-item-id]') return {getAttribute:()=>itemId};
      if (sel === '[data-e2e="video-author-avatar"]') return {href:origin+'/@'+who};
      if (sel === '[id^="xgwrapper-"]') return {id:'xgwrapper-0-'+itemId};
      return null;
    }
  };
}
function player(target, playing=true, wrapperId=id) {
  const node = {querySelector:()=>({href:target})};
  return {
    paused:!playing, ended:false, readyState:3,
    getBoundingClientRect:()=>rect(80,400),
    closest(sel) {
      if (sel===searchSel) return node;
      if (sel==='a[href]') return {href:target};
      return {id:'xgwrapper-1-'+wrapperId};
    }
  };
}
function page(url, state={}, {articles=[], players=[], cards=[]}={}) {
  globalThis.location=new URL(url);
  globalThis.document={
    getElementById:()=>({textContent:JSON.stringify({__DEFAULT_SCOPE__: state})}),
    querySelectorAll:sel=>sel===feedSel ? articles : sel===searchSel ? cards : sel==='video' ? players : []
  };
  globalThis.fetch=async()=>{throw Error('unexpected fetch');};
}
page(videoUrl+'?share=1', {'webapp.updated-items':[other, current]});
let r=await readTikTokPage();
assert.equal(r.source_url,videoUrl);
assert.deepEqual(r.assets,[{kind:'video',format:'mp4',url:cdn('better'),width:1080,height:1920}]);
assert.equal(r.author.name,'Example Artist');
assert.deepEqual(r.tags,['Two','Three']);
assert.equal(r.published_at,'2024-01-01T00:00:00.000Z');
assert.equal(r.title,'A public work');

const gallery={...current,imagePost:{title:'Photo set',images:[
  {imageURL:{urlList:[picture('p1.jpeg')]},imageWidth:1000,imageHeight:800},
  {imageURL:{urlList:[picture('p2.webp')]},imageWidth:900,imageHeight:700}
]}, video:{playAddr:cdn('sound-only')}, music:{playUrl:cdn('soundtrack')}};
const detail = item => ({'webapp.video-detail':{itemInfo:{itemStruct:item}}});
page(photoUrl,detail(gallery));
r=await readTikTokPage();
assert.deepEqual(r.assets.map(({url,kind,format})=>[url,kind,format]),[
  [picture('p1.jpeg'),'image','jpg'],[picture('p2.webp'),'image','webp']]);
assert.equal(r.source_url,photoUrl);
assert.equal(r.title,'Photo set');
page(photoUrl,detail({...gallery,imagePost:{cover:{imageURL:{urlList:[picture('cover.jpg')]}},images:[
  gallery.imagePost.images[0],{imageURL:{urlList:['https://p16-common-sign.tiktokcdn.com.example/untrusted.jpg']}}
]}}));
assert.match((await readTikTokPage()).error,/图集缺少/);
page(videoUrl,detail({...current, video:{cover:picture('cover.jpg'), playAddr:'blob:https://www.tiktok.com/preview'}}));
assert.match((await readTikTokPage()).error,/MP4/);

const selected=article(id,20,760);
selected.__reactFiber$test={memoizedProps:{},return:{memoizedProps:{item:current}}};
const offscreen=article(otherId,-900,-100);
page(origin+'/foryou',{}, {articles:[offscreen,selected]});
assert.equal((await readTikTokPage()).source_url,videoUrl);
page(origin+'/foryou',{}, {articles:[article(otherId,-900,-100)]});
assert.match((await readTikTokPage()).error,/中央/);
page(origin+'/search?q=test',{'webapp.updated-items':[other,current]},{players:[player(videoUrl)]});
assert.equal((await readTikTokPage()).assets[0].url,cdn('better'));
for (const players of [[],[player(videoUrl,false)],[player(videoUrl,true,otherId)],[player(videoUrl),player(videoUrl)]]) {
  page(origin+'/search?q=test',{'webapp.updated-items':[other,current]},{players});
  assert.match((await readTikTokPage()).error,/打开一条/);
}
page(origin+'/search?modal_id='+id,detail(gallery),{cards:[{querySelector:()=>({href:photoUrl})}]});
assert.equal((await readTikTokPage()).source_url,photoUrl);

// Feed pages can contain only blob players. Resolve through the identified work's own detail page.
const makeHTML = item => '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">' +
  JSON.stringify({__DEFAULT_SCOPE__:detail(item)})+'</script>';
globalThis.DOMParser=class {
  parseFromString(html) { return {getElementById:()=>({textContent:html.split('>')[1].split('<')[0]})}; }
};
const feed=()=>page(origin+'/foryou',{'webapp.updated-items':[other]}, {articles:[article(id,0,800)]});
feed();
globalThis.fetch=async(url,opts)=>{
  assert.equal(url,videoUrl); assert.equal(opts.credentials,'same-origin');
  return new Response(makeHTML(current));
};
assert.equal((await readTikTokPage()).assets[0].url,cdn('better'));
page(videoUrl,detail({...current,video:{cover:picture('cover.jpg')}}));
globalThis.fetch=async()=>new Response(makeHTML(current));
assert.equal((await readTikTokPage()).assets[0].url,cdn('better'));
feed(); globalThis.fetch=async()=>new Response(makeHTML(other));
assert.match((await readTikTokPage()).error,/未能核对/);
feed(); globalThis.fetch=async()=>new Response(makeHTML({...current,author:{uniqueId:'other'}}));
assert.match((await readTikTokPage()).error,/未能核对/);
feed(); globalThis.fetch=async()=>{globalThis.location=new URL(origin+'/@another/video/'+otherId);return new Response(makeHTML(current));};
assert.match((await readTikTokPage()).error,/已切换/);
page(videoUrl,detail({...current,isAd:true}));
assert.match((await readTikTokPage()).error,/不可采集/);
console.log('TikTok adapter fixtures: PASS (feed, search, video quality, complete photo sets, identity and navigation)');
