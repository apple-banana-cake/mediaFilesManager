import assert from 'node:assert/strict';
import {readDanbooruPage} from '../app/extension/danbooru.js';
import {selectCapture} from '../app/extension/x.js';

const origin = 'https://danbooru.donmai.us';
const page = origin + '/posts/999999901';
const md5 = 'abcd0123456789abcdef0123456789ab';
const original = 'https://cdn.donmai.us/original/ab/cd/' + md5;
let calls = [];
let post;
let timing = null;
globalThis.location = new URL(page + '?q=fixture#comments');
globalThis.fetch = async (url, options) => {
  calls.push(url);
  assert.equal(options.credentials,'same-origin');
  assert.equal(options.redirect,'error');
  assert.ok(url === page + '.json' || url === page + '.json?only=id,media_metadata');
  return Response.json(url.includes('?') ? timing : post);
};

function fixture(file_ext) {
  return {
    id:999999901, md5, file_ext, file_url:original+'.'+file_ext,
    large_file_url:original.replace('/original/','/sample/')+'.jpg',
    image_width:24, image_height:32, file_size:100,
    tag_string:'landscape starry_sky synthetic_artist', tag_string_artist:'synthetic_artist', uploader_id:42,
    created_at:'2026-01-01T20:10:00+02:00'
  };
}
for (const [format, mode] of [['jpg','image'],['png','image'],['webp','image'],['avif','image'],
  ['gif','animation'],['mp4','video'],['webm','video'],['zip','animation']]) {
  calls = [];
  post = fixture(format);
  timing = {id:post.id,media_metadata:{metadata:{'Ugoira:FrameDelays':[80,140]}}};
  const result = await readDanbooruPage();
  assert.equal(result.source_url,page);
  assert.deepEqual(result.tags,['landscape','starry_sky','synthetic_artist']);
  assert.deepEqual(result.author,{name:'synthetic_artist'});
  assert.equal(result.published_at,'2026-01-01T18:10:00.000Z');
  assert.equal(selectCapture(result,mode).assets[0].url,post.file_url);
  assert.equal(result.assets[0].size,100);
  assert.equal(calls.length,format==='zip'?2:1);
  if (format==='zip') assert.deepEqual(result.assets[0].ugoira_delays,[80,140]);
}

post = {...fixture('png'), tag_string_artist:'artist_request', file_url:'/data/original/ab/cd/'+md5+'.png'};
assert.deepEqual((await readDanbooruPage()).author,{});
post.tag_string_artist = 'artist_one artist_two';
assert.deepEqual((await readDanbooruPage()).author,{});
for (const invalid of [
  {...fixture('png'),file_url:null}, {...fixture('png'),id:123},
  {...fixture('png'),file_url:original.replace('/original/','/sample/')+'.png'},
  {...fixture('png'),file_url:original.replace('cdn.donmai.us','cdn.donmai.us.example')+'.png'},
  {...fixture('png'),md5:'e'.repeat(32)}, {...fixture('mp4'),file_url:original+'.png'},
  fixture('swf')
]) {
  post=invalid;
  assert.ok((await readDanbooruPage()).error);
}
calls = [];
for (const path of ['/posts','/pools/20','/posts/999999901.json','/posts/999999901/extra']) {
  globalThis.location = new URL(origin+path);
  assert.ok((await readDanbooruPage()).error);
}
assert.deepEqual(calls,[]);
console.log('Danbooru post identity, originals, media formats, tags and ZIP timings passed');
