import assert from 'node:assert/strict';
import {readRule34Page} from '../app/extension/rule34.js';
import {selectCapture} from '../app/extension/x.js';

const origin = 'https://rule34.xxx';
const post = origin + '/index.php?page=post&s=view&id=9000000000000000123';
const token = 'a'.repeat(32);
const image = 'https://wimg.rule34.xxx/images/141/' + token + '.png';
const video = '//uswebm.rule34.xxx//images/141/' + token + '.webm';

function node(textContent, attrs = {}, links = [], artist = false) {
  return {
    textContent, getAttribute: name => attrs[name] ?? null,
    querySelectorAll: selector => selector === 'a[href]' ? links : [],
    classList: {contains: name => artist && name === 'tag-type-artist'},
  };
}
const anchor = (name, href) => node(name, {href});

function page({
  url = post, original = url, canonical = null, links = [], stats = [], tags = [], date = null,
} = {}) {
  globalThis.location = {href: url};
  Object.defineProperty(globalThis, 'performance', {
    configurable: true, value: {getEntriesByType: () => original ? [{name: original}] : []},
  });
  globalThis.document = {
    querySelector(selector) {
      if (selector === 'link[rel="canonical"]' && canonical) return node('', {href: canonical});
      if (selector === '#stats time[datetime]' && date) return node('', {datetime: date});
      return null;
    },
    querySelectorAll(selector) {
      if (selector === '#stats li') return stats.map(text => node(text));
      if (selector === '.link-list a[href]') return links;
      if (selector.startsWith('#tag-sidebar li[class*=')) return tags;
      return [];
    },
  };
}

const artist = node('', {}, [
  anchor('?', '?page=wiki&s=view&search=example_artist'),
  anchor('example artist', '?page=post&s=list&tags=example_artist'),
], true);
const tag = node('', {}, [
  anchor('+', '?page=post&s=list&tags=other_tag'),
  anchor('−', '?page=post&s=list&tags=-cloud_sky'),
  anchor('cloud sky', '?page=post&s=list&tags=another_tag+cloud_sky'),
]);
const otherOriginTag = node('', {}, [
  anchor('other', 'https://fixture.invalid/?page=post&s=list&tags=unrelated'),
]);
const tracked = post.replace(origin, 'https://www.rule34.xxx') + '&tracking=fixture#comments';
page({
  url: tracked, original: tracked, canonical: post,
  links: [anchor('Preview', image.replace('/images/', '/samples/')), anchor('Original image', image + '?fixture#ignored')],
  stats: ['Id: 9000000000000000123', 'Size: 1024 x 768', 'Posted by: uploader'],
  tags: [artist, tag, tag, otherOriginTag], date: '2025-07-03T14:25:30+08:00',
});
const captured = readRule34Page();
assert.equal(captured.source_url, post);
assert.equal(captured.page_count, 1);
assert.equal(captured.published_at, '2025-07-03T06:25:30.000Z');
assert.deepEqual(captured.tags, ['example_artist', 'cloud_sky']);
assert.deepEqual(captured.author, {name: 'example_artist'});
assert.deepEqual(captured.assets, [
  {url: image + '?fixture', kind: 'image', format: 'png', capture_type: 'image', width: 0, height: 0},
]);
assert.equal(selectCapture(captured, 'image').assets.length, 1);

for (const [extension, mode, url] of [
  ['jpeg', 'image', image.replace('.png', '.JPEG')],
  ['webp', 'image', image.replace('.png', '.webp')],
  ['gif', 'animation', image.replace('.png', '.gif')],
  ['mp4', 'video', video.replace('.webm', '.mp4')],
  ['webm', 'video', video],
]) {
  page({links: [anchor('Original image', url)], stats: ['Posted by: uploader']});
  const received = readRule34Page();
  const asset = selectCapture(received, mode).assets[0];
  assert.equal(asset.format, extension);
  assert.equal(asset.url, new URL(url, post).href);
  assert.deepEqual(received.author, {});
  assert.equal(received.published_at, null);
}

for (const bad of [
  image.replace('/images/', '/thumbnails/'),
  image.replace(token, 'sample_' + token),
  image.replace(token, 'thumbnail-' + token),
  image.replace('.png', '.m3u8'),
  image.replace('wimg.rule34.xxx', 'wimg.rule34.xxx.fixture.invalid'),
  image.replace('https://', 'https://user@'),
  image.replace('wimg.rule34.xxx', 'wimg.rule34.xxx:444'),
  image.replace('https://', 'http://'),
]) {
  page({links: [anchor('Original image', bad)]});
  assert.match(readRule34Page().error, /原文件/);
}
page({links: [anchor('Preview', image)]});
assert.match(readRule34Page().error, /原文件/);
page({links: [anchor('Original image', image), anchor('Original file', video)]});
assert.match(readRule34Page().error, /唯一/);
page({url: post.replace('s=view', 's=list'), links: [anchor('Original image', image)]});
assert.match(readRule34Page().error, /单条帖子/);
page({url: post + '&id=2', links: [anchor('Original image', image)]});
assert.match(readRule34Page().error, /单条帖子/);
page({links: [anchor('Original image', image)], stats: ['ID: 2']});
assert.match(readRule34Page().error, /页面切换/);
page({links: [anchor('Original image', image)], original: post.replace(/\d+$/, '2')});
assert.match(readRule34Page().error, /页面切换/);
page({
  links: [anchor('Original image', image)], tags: [artist, node('', {}, [
    anchor('other artist', '?page=post&s=list&tags=other_artist'),
  ], true)], date: '2025-07-03T14:25:30',
});
assert.deepEqual(readRule34Page().author, {});
assert.deepEqual(readRule34Page().authors, [{name:'example_artist'}, {name:'other_artist'}]);
assert.deepEqual(readRule34Page().tags, ['example_artist', 'other_artist']);
assert.equal(readRule34Page().published_at, null);

// Named artist rows may have a plain same-site link in place of the wiki link.
const labelArtist = node('', {}, [anchor('line artist', '/index.php?tag=42')], true);
page({links:[anchor('Original image',image)],tags:[labelArtist,labelArtist]});
assert.deepEqual(readRule34Page().authors,[{name:'line_artist'}]);
page({links:[anchor('Original image',image)],tags:[node('',{},[anchor('artist request','?page=post&s=list&tags=artist_request')],true)]});
assert.deepEqual(readRule34Page().authors,[]);
// The browser runs serialized function text instead of the entire extension module.
const injected = new Function('return (' + readRule34Page.toString() + ')')();
assert.equal(injected().assets[0].url, image);
console.log('Rule34 original image, GIF, WebP, MP4, WebM, tag and post identity checks passed');
