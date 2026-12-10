// This function is serialized into the active tab by Chrome.
export async function readDanbooruPage() {
  const origin = 'https://danbooru.donmai.us';
  const page = new URL(location.href);
  const id = page.origin === origin && !page.username && !page.password &&
    /^\/posts\/([1-9][0-9]*)\/?$/.exec(page.pathname)?.[1];
  if (!id) return {error:'请打开 Danbooru 的单条帖子详情页'};
  const source_url = origin + '/posts/' + id;

  async function readPost(query = '') {
    const response = await fetch(source_url + '.json' + query, {
      credentials:'same-origin', redirect:'error', signal:AbortSignal.timeout(15000)
    });
    if (!response.ok) return {error:'无法读取 Danbooru 帖子（HTTP ' + response.status + '）'};
    const limit = 1024 * 1024;
    if (Number(response.headers.get('content-length')) > limit) return {error:'Danbooru 帖子资料超出大小限制'};
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let text = '', size = 0;
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) {
        await reader.cancel();
        return {error:'Danbooru 帖子资料超出大小限制'};
      }
      text += decoder.decode(value, {stream:true});
    }
    const post = JSON.parse(text + decoder.decode());
    if (!post || String(post.id) !== id) return {error:'Danbooru 返回了不同的帖子，请刷新后重试'};
    return post;
  }

  const tagNames = value => typeof value === 'string' ?
    [...new Set(value.split(/\s+/).filter(tag => tag && tag.length <= 300 && !/[\x00-\x1f\x7f]/.test(tag)))] : [];
  try {
    const post = await readPost();
    if (post.error) return post;
    if (!post.file_url || typeof post.file_url !== 'string') {
      return {error:'当前 Danbooru 帖子未提供原文件，请检查浏览器中的访问权限'};
    }
    if (post.file_ext === 'swf') return {error:'Danbooru 的 Flash 文件暂未支持'};
    const url = new URL(post.file_url, origin);
    const prefix = url.origin === 'https://cdn.donmai.us' ? '/original/' :
      url.origin === origin ? '/data/original/' : '';
    const path = prefix && url.pathname.startsWith(prefix) ? url.pathname.slice(prefix.length) : '';
    const match = /^(?:([a-f0-9]{2})\/([a-f0-9]{2})\/)?([a-f0-9]{32})\.(jpe?g|png|gif|webp|avif|mp4|webm|zip)$/i.exec(path);
    if (!match || url.username || url.password || match[3] !== post.md5 || match[4] !== post.file_ext ||
        (match[1] && match[1] + match[2] !== post.md5.slice(0, 4))) {
      return {error:'无法核对 Danbooru 原文件地址与帖子'};
    }
    const format = match[4];
    const kind = ['mp4','webm'].includes(format) ? 'video' : 'image';
    const tags = tagNames(post.tag_string);
    const artists = tagNames(post.tag_string_artist).filter(tag =>
      !['artist_request','unknown_artist','artist_unknown','anonymous'].includes(tag.toLowerCase()));
    const date = /^\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d{2}:\d{2})$/i.test(post.created_at || '') ?
      Date.parse(post.created_at) : NaN;
    const dimension = n => Number.isInteger(n) && n > 0 && n <= 100000 ? n : 0;
    const asset = {url:url.href, kind, format, width:dimension(post.image_width), height:dimension(post.image_height)};
    if (post.preview_file_url) asset.preview_url = new URL(post.preview_file_url, origin).href;
    asset.capture_type = (format === 'zip' || format === 'gif' ||
      (format === 'avif' && post.media_asset?.duration > 0)) ? 'animation' : kind;
    if (Number.isSafeInteger(post.file_size) && post.file_size > 0) asset.size = post.file_size;
    if (format === 'zip') {
      // Older archives may have their frame timing stored separately.
      let metadata;
      try { metadata = await readPost('?only=id,media_metadata'); } catch {}
      const delays = metadata?.media_metadata?.metadata?.['Ugoira:FrameDelays'];
      if (Array.isArray(delays) && delays.length && delays.length <= 1000 &&
          delays.every(n => Number.isInteger(n) && n >= 1 && n <= 60000)) asset.ugoira_delays = delays;
    }
    return {site:'danbooru', source_url, title:'Danbooru #' + id, page_count:1,
      tags:tags.slice(0, 2000), author:artists.length === 1 ? {name:artists[0]} : {},
      published_at:Number.isFinite(date) ? new Date(date).toISOString() : null, assets:[asset]};
  } catch {
    return {error:'无法读取 Danbooru 帖子，请刷新详情页后重试'};
  }
}
