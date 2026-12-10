// Pure metadata fixtures; never requests a real website or reads browser profiles.
import assert from 'node:assert/strict';
import {readPixiv} from '../app/extension/pixiv.js';
import {readTenorPage} from '../app/extension/tenor.js';
import {readXPage,buildXCapture,selectCapture} from '../app/extension/x.js';
const image='https://i.pximg.net/img-original/2026/11/12/00/00/00/151737034_p0.jpg';
globalThis.DOMParser=class{parseFromString(text){return {querySelectorAll:()=>[],body:{textContent:text}};}};
globalThis.location={hostname:'www.pixiv.net',pathname:'/artworks/151737034'};
let body={pageCount:2,illustType:0,urls:{original:image},createDate:'2026-11-12T20:34:56+08:00',illustTitle:'Fixture',illustComment:'Caption',tags:{tags:[{tag:'原名',translation:{en:'ignored'}}]},userId:'123',userName:'Creator',width:100,height:200};
let missing=false;
globalThis.fetch=async path=>({ok:true,json:async()=>({error:false,body:path.includes('/user/')?{imageBig:'https://i.pximg.net/avatar.jpg'}:path.endsWith('/pages')?Array.from({length:missing?1:2},(_,i)=>({urls:{original:image.replace('_p0','_p'+i)},width:100,height:200})):path.endsWith('/ugoira_meta')?{frames:[{file:'000000.jpg',delay:40},{file:'000001.jpg',delay:120}]}:body})});
const multi=await readPixiv();assert.equal(multi.assets.length,2);assert.match(multi.assets[1].url,/_p1.jpg$/);assert.deepEqual(multi.tags,['原名']);
assert.equal(Date.parse(multi.published_at),Date.parse('2026-11-12T12:34:56Z'));
missing=true;await assert.rejects(readPixiv(),/完整/);missing=false;
location.pathname='/artworks/151993643';
body={...body,illustType:2,pageCount:1,urls:{original:image.replace('151737034_p0','151993643_ugoira0')}};
const animation=await readPixiv();assert.match(animation.assets[1].url,/img-original\/.*_ugoira1.jpg$/);assert.deepEqual(animation.animation.delays,[40,120]);
assert.throws(()=>selectCapture(animation,'image'),/没有图片/);
assert.equal(selectCapture(animation,'animation').assets.length,2);
const frame0=body.urls.original;
body.urls={original:frame0+'?v=1&name=_ugoira0.jpg'};
assert.deepEqual((await readPixiv()).assets.map(asset=>asset.url), [
  frame0+'?v=1&name=_ugoira0.jpg',
  frame0.replace('_ugoira0','_ugoira1')+'?v=1&name=_ugoira0.jpg'
]);
body={...body,illustType:0,pageCount:1};assert.equal((await readPixiv()).assets.length,1);

body={...body,urls:{original:image.replace('.jpg','.gif')}};
const directGif=await readPixiv();
assert.equal(selectCapture(directGif,'animation').assets[0].url,body.urls.original);
assert.throws(()=>selectCapture(directGif,'image'),/没有图片/);
body={...body,illustType:2};
const wholeGif=await readPixiv();
assert.equal(wholeGif.animation, null);
assert.equal(selectCapture(wholeGif,'animation').assets[0].url,body.urls.original);

const author={name:'Creator',screen_name:'fixture',profile_image_url_https:'https://pbs.twimg.com/profile_images/123/avatar.jpg'};
const photo=index=>({type:'photo',media_url_https:`https://pbs.twimg.com/media/fixture${index}.jpg`,original_info:{width:2048,height:4096}});
const clip=type=>({type,media_url_https:'https://pbs.twimg.com/preview.jpg',video_info:{variants:[
  {content_type:'application/x-mpegURL',url:'https://video.twimg.com/playlist.m3u8'},
  {content_type:'video/mp4',url:'https://video.twimg.com/vid/320x180/low.mp4',bitrate:256000},
  {content_type:'video/mp4',url:'https://video.twimg.com/vid/1280x720/high.mp4',bitrate:2176000}]}});
const page={source_url:'https://x.com/fixture/status/2120762394721108258'};
const tweet=media=>({id_str:'2120762394721108258',user:author,full_text:'First sentence!\nFull text #not-a-tag',extended_entities:{media},quoted_tweet:{mediaDetails:[photo(99)]}});
const single=buildXCapture(page,tweet([photo(0)]));assert.equal(single.assets.length,1);assert.match(single.assets[0].url,/format=jpg&name=orig$/);assert.equal(single.title,'First sentence!');assert.deepEqual(single.tags,[]);
for(const [text,title] of [
  ['The price is 1.50 today. More news.', 'The price is 1.50 today.'],
  ['Download https://example.com/demo?ref=1.0 today. Next.', 'Download https://example.com/demo?ref=1.0 today.'],
  ['你好！第二句。', '你好！'], ['First line\nSecond line', 'First line']
]){
  const result=buildXCapture(page,{...tweet([photo(0)]),full_text:text});
  assert.equal(result.title,title);assert.equal(result.description,text);
}
assert.equal(single.published_at,null);
const originalGif=buildXCapture(page,tweet([{...photo(0),media_url_https:'https://pbs.twimg.com/media/original.GIF'}]));
assert.equal(selectCapture(originalGif,'animation').assets[0].url,'https://pbs.twimg.com/media/original?format=gif&name=orig');
assert.throws(()=>selectCapture(originalGif,'image'),/没有图片/);
assert.equal(buildXCapture(page,{...tweet([photo(0)]),created_at:'Thu Nov 12 12:34:56 +0000 2026'}).published_at,'2026-11-12T12:34:56.000Z');
assert.equal(buildXCapture({...page,published_at:'2026-11-12T12:34:56Z'},tweet([photo(0)])).published_at,'2026-11-12T12:34:56.000Z');
const hashtags=['東方Project','Touhou_Project','touhou','art','東方'];
const tagged=buildXCapture({...page,hashtags:['Touhou_Project']},{...tweet([photo(0)]),entities:{hashtags:hashtags.map(text=>({text}))},quoted_tweet:{entities:{hashtags:[{text:'QuotedOnly'}]}}});
assert.deepEqual(tagged.tags,hashtags);
assert.equal(buildXCapture(page,tweet([photo(0),photo(1),photo(2)])).assets.length,3);
for(const type of ['video','animated_gif'])assert.match(buildXCapture(page,tweet([clip(type)])).assets[0].url,/1280x720\/high.mp4$/);
const mixed=buildXCapture(page,tweet([photo(0),clip('video'),clip('animated_gif')]));
assert.deepEqual(selectCapture(mixed,'auto').assets.map(a=>a.capture_type),['image','video','animation']);
for(const mode of ['image','video','animation'])assert.equal(selectCapture(mixed,mode).assets.length,1);
for(const [handle,id,media] of [
  ['themagejellie','2120762394721108258',[photo(0)]],
  ['telsonknife','2117701923612889335',[photo(0),photo(1)]],
  ['20page_','2120502071720087746',[clip('animated_gif')]],
  ['FutureWingEmi','2120313943726146043',[clip('video')]]]){
  const result=buildXCapture({source_url:`https://x.com/${handle}/status/${id}`},{...tweet(media),id_str:id,user:{...author,screen_name:handle}});
  assert.equal(result.assets.length,media.length);assert.equal(result.author.handle,handle);assert.deepEqual(result.tags,[]);
}
assert.throws(()=>buildXCapture(page,{...tweet([photo(0)]),id_str:'wrong'}),/当前帖子/);
assert.throws(()=>buildXCapture({...page,visible_media_count:4},tweet([photo(0)])),/不完整/);
assert.throws(()=>buildXCapture(page,tweet([{...clip('video'),video_info:{variants:[]}}])),/MP4/);

// A quoted/recommended post must not supply the requested post's attachments.
globalThis.location={hostname:'x.com',pathname:'/fixture/status/2120762394721108258'};
globalThis.Node=class{};
const article={querySelectorAll:()=>[],querySelector:()=>({innerText:'visible text'}),__reactProps$fixture:{tweet_results:{result:{rest_id:'2120762394721108258',legacy:tweet([photo(0)]),core:{user_results:{result:{legacy:author}}}}}}};
const anchor={getAttribute:()=>'/fixture/status/2120762394721108258',querySelector:()=>({})};
article.querySelectorAll=selector=>selector==='a[href]'?[anchor]:[];
globalThis.document={querySelectorAll:()=>[article]};
const extracted=readXPage();assert.equal(extracted.tweet.id_str,'2120762394721108258');assert.equal(buildXCapture(extracted).assets.length,1);
const originalQuery=article.querySelector;
article.querySelector=selector=>selector==='[data-testid="tweetText"]'?{innerText:'Letty #東方Project #Touhou_Project',querySelectorAll:()=>[
  {getAttribute:()=>'/hashtag/'+encodeURIComponent('東方Project')+'?src=hashtag_click',textContent:'#translated text'},
  {getAttribute:()=>'/hashtag/Touhou_Project',textContent:'#Touhou_Project'},
  {getAttribute:()=>'/hashtag/QuotedOnly',textContent:'#QuotedOnly',closest:()=>({})},
  {getAttribute:()=>'/unrelated',textContent:'#NotATopic'}]}:originalQuery(selector);
assert.deepEqual(buildXCapture(readXPage()).tags,['東方Project','Touhou_Project']);
article.querySelector=originalQuery;
article.__reactProps$fixture.tweet_results.result.note_tweet={note_tweet_results:{result:{text:'Long post #Touhou_Project',entity_set:{hashtags:[{text:'Touhou_Project'}]}}}};
assert.deepEqual(buildXCapture(readXPage()).tags,['Touhou_Project']);
delete article.__reactProps$fixture.tweet_results.result.note_tweet;
const reply=(id,parent,likes)=>({querySelectorAll:selector=>selector==='a[href]'?[{getAttribute:()=>'/reader/status/'+id,querySelector:()=>({})}]:[],__reactProps$fixture:{tweet_results:{result:{rest_id:id,legacy:{id_str:id,in_reply_to_status_id_str:parent,favorite_count:likes,full_text:'Reply '+id},core:{user_results:{result:{legacy:{name:'Reader',screen_name:'reader'}}}}}}}});
const parent='2120762394721108258';
const replies=[...Array.from({length:7},(_,i)=>reply(String(1000+i),parent,i*5)),reply('2000','unrelated',999999),reply('3000',parent,'18K')];
globalThis.document.querySelectorAll=()=>[article,...replies];
assert.equal(readXPage().comments,undefined);
assert.equal(readXPage({comments:true}).comments,undefined);
assert.equal(buildXCapture(readXPage()).source_context,undefined);

globalThis.document.querySelectorAll=()=>[article];
article.__reactProps$fixture.tweet_results.result.rest_id='another-post';
article.__reactProps$fixture.tweet_results.result.legacy.id_str='another-post';
assert.equal(readXPage().tweet,undefined);

// Like a navigated Tenor page, the initial byId entry belongs to another work.
const tenorUrl = 'https://tenor.com/zh-TW/view/fixture-gif-345';
const format = (token, width, height, size, ext='gif') => ({
  url: `https://media1.tenor.com/m/${token}/fixture.${ext}`, dims: [width, height], size
});
const formats = {
  gif: format('standard', 498, 373, 2093956),
  mediumgif: format('larger', 640, 480, 2780734),
  tinygif: format('small', 220, 165, 1000),
  gifpreview: format('still', 640, 480, 40000, 'png'),
  mp4: format('video', 640, 480, 60000, 'mp4')
};
const currentGif = {
  id: '9000000000000000123', legacy_info: {post_id:'345'}, itemurl: tenorUrl.replace('/zh-TW', ''),
  h1_title: 'Fixture GIF', title: '', content_description: 'A red dot moves.',
  tags: ['Dot', 'Pixel Art'], created: 1704067200, media_formats: formats,
  user: {username:'fixture', url:'https://tenor.com/users/fixture', userid:'543'}
};
const otherGif = {
  ...currentGif, id:'9000000000000000124', legacy_info:{post_id:'999'},
  itemurl:'https://tenor.com/view/other-gif-999', h1_title:'Unrelated',
  tags:['Recommended'], media_formats:{gif:format('other', 1600, 1200, 3200000)}
};
const byId = {[otherGif.id]:{results:[otherGif]}};
let store = {gifs:{byId, related:{[otherGif.id]:{results:[otherGif, currentGif]}}}};
let articles = [{
  '@type':'Article', url:tenorUrl, mainEntityOfPage:tenorUrl, name:'Fixture GIF',
  datePublished:'2024-01-01T00:00:00Z',
  image:{'@type':'ImageObject', url:tenorUrl, contentUrl:formats.gif.url,
    width:498, height:373, representativeOfPage:true, thumbnailUrl:formats.gifpreview.url}
}];
globalThis.location = new URL(tenorUrl);
globalThis.document = {
  querySelector: selector => selector === '#store-cache' && store ? {textContent:JSON.stringify(store)} : null,
  querySelectorAll: selector => selector.includes('ld+json') ? articles.map(value=>({textContent:JSON.stringify(value)})) : []
};
const capturedGif = await readTenorPage();
assert.equal(capturedGif.source_url, tenorUrl);
assert.equal(capturedGif.assets.length, 1);
const [asset] = capturedGif.assets;
assert.deepEqual([asset.url, asset.width, asset.height], [formats.mediumgif.url, 640, 480]);
assert.equal(capturedGif.title, currentGif.h1_title);
assert.equal(capturedGif.description, currentGif.content_description);
assert.equal(capturedGif.author.handle, currentGif.user.username);
assert.deepEqual(capturedGif.tags, currentGif.tags);
assert.equal(Date.parse(capturedGif.published_at), Date.parse('2024-01-01T00:00:00Z'));
assert.equal(selectCapture(capturedGif, 'animation').assets[0], asset);
for (const mode of ['image','video']) assert.throws(()=>selectCapture(capturedGif, mode), /当前作品没有/);

// A view URL can use the long ID even when the work's share URL uses its old ID.
globalThis.location = new URL('https://tenor.com/view/' + currentGif.id);
const largerGif = format('full', 800, 600, 3000000);
store.gifs.related[otherGif.id].results[1] = {...currentGif, media_formats:{...formats, gif:largerGif}};
assert.equal((await readTenorPage()).assets[0].url, largerGif.url);

globalThis.location = new URL(tenorUrl);
store = {gifs:{byId, related:{}}};
const fallback = await readTenorPage();
assert.equal(fallback.assets[0].url, formats.gif.url);
assert.ok(!fallback.tags.includes('Recommended'));
globalThis.location = new URL('https://tenor.com/view/missing-gif-777');
await assert.rejects(async()=>readTenorPage());
globalThis.location = new URL('https://tenor.com/search/fixture-gifs');
await assert.rejects(async()=>readTenorPage());
globalThis.location = new URL(tenorUrl);
articles = [];
store.gifs.byId[currentGif.id] = {results:[{...currentGif, media_formats:{
  tinygif:formats.tinygif, gifpreview:formats.gifpreview, mp4:formats.mp4
}}]};
await assert.rejects(async()=>readTenorPage());

// When the scripts are stale, both the view and its nested ImageObject must match.
const content = {
  url:tenorUrl, contentUrl:formats.gif.url, width:'498', height:'373'
};
const domImage = {querySelector(selector) {
  const key = selector.match(/^meta\[itemprop="(\w+)"\]$/)?.[1];
  return key in content ? {content:content[key]} : null;
}};
let detailUrl = tenorUrl;
const detail = {
  querySelector(selector) {
    if (selector === ':scope > meta[itemprop="url"]') return {content:detailUrl};
    if (selector === '#single-gif-container [itemprop="image"]') return domImage;
    return null;
  },
  closest:()=>null
};
globalThis.document.querySelector = selector => selector === '.GifPage .single-view-container' ? detail : null;
assert.equal((await readTenorPage()).assets[0].url, formats.gif.url);
content.url = otherGif.itemurl;
await assert.rejects(async()=>readTenorPage());
content.url = tenorUrl;
detailUrl = otherGif.itemurl;
await assert.rejects(async()=>readTenorPage());
console.log('capture adapter fixtures: PASS (Pixiv, X and Tenor metadata, resource quality and active work identity)');
