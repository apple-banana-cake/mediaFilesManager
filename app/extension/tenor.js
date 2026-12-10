// Chrome injects this function by value, so its helpers must be self-contained.
export function readTenorPage() {
  function urlOf(value) {
    try { return new URL(value); } catch { return null; }
  }
  function postId(value) {
    const url = urlOf(value);
    if (url?.origin !== 'https://tenor.com' || url.username || url.password) return null;
    return url.pathname.match(/^\/(?:[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*\/)?view\/(?:[^/]+-)?(\d+)\/?$/)?.[1];
  }
  function jsonOf(node) {
    try { return JSON.parse(node.textContent); } catch { return null; }
  }
  const current = urlOf(location.href);
  const id = postId(current);
  if (!id) throw new Error('请打开 Tenor 动图详情页');

  // After navigation the initial cache can still belong to an earlier page.
  // Both legacy and current Tenor IDs occur in detail URLs. Keep them as strings.
  function isCurrent(item) {
    const ids = [item?.id, item?.legacy_info?.post_id]
      .filter(value => typeof value === 'string' || Number.isSafeInteger(value)).map(String);
    const linkId = postId(item?.itemurl);
    if (item?.itemurl && !linkId) return false;
    return linkId === id || (ids.includes(id) && (!linkId || ids.includes(linkId)));
  }
  const gifs = jsonOf(document.querySelector('#store-cache'))?.gifs;
  let post;
  for (const group of [gifs?.byId, gifs?.related, gifs?.searchByUsername]) {
    for (const page of Object.values(group || {})) {
      post = Array.isArray(page?.results) && page.results.find(isCurrent);
      if (post) break;
    }
    if (post) break;
  }

  const article = Array.from(document.querySelectorAll('script[type="application/ld+json"]'), jsonOf)
    .find(entry => entry?.['@type'] === 'Article' && postId(entry.url || entry.mainEntityOfPage) === id);
  const image = article?.image;
  const formats = [post?.media_formats?.gif, post?.media_formats?.mediumgif];
  if (image && (!image.url || postId(image.url) === id)) {
    formats.push({url: image.contentUrl, dims: [image.width, image.height]});
  }
  // During navigation the rendered detail panel may update before either script.
  const container = document.querySelector('.GifPage .single-view-container');
  const detail = postId(container?.querySelector(':scope > meta[itemprop="url"]')?.content) === id ? container : null;
  const domImage = detail?.querySelector('#single-gif-container [itemprop="image"]');
  const prop = key => domImage?.querySelector('meta[itemprop="' + key + '"]')?.content;
  if (domImage && postId(prop('url')) === id) {
    formats.push({url: prop('contentUrl'), dims: [Number(prop('width')), Number(prop('height'))]});
  }
  const variants = formats.filter(format => {
    const url = urlOf(format?.url);
    return url && ['https://media.tenor.com', 'https://media1.tenor.com'].includes(url.origin) &&
      !url.username && !url.password && /^\/(?:m\/)?[\w-]+\/[^/]+\.gif$/i.test(url.pathname) &&
      Array.isArray(format.dims) && format.dims.length === 2 &&
      format.dims.every(n => Number.isInteger(n) && n > 0 && n <= 100000);
  });
  if (!variants.length) throw new Error('未找到当前 Tenor 作品的完整 GIF，请刷新详情页后重试');
  const area = format => format.dims[0] * format.dims[1];
  variants.sort((a, b) => area(b) - area(a) || (b.size || 0) - (a.size || 0));
  const best = variants[0];

  const panel = detail?.closest('.main-container');
  const profile = panel?.querySelector('.profile-info a.author-username[rel="author"]');
  const user = post?.user;
  const profileUrl = urlOf(user?.url || profile?.href);
  const profileHandle = profileUrl?.origin === 'https://tenor.com' ?
    profileUrl.pathname.match(/\/users\/([\w.-]{1,100})\/?$/)?.[1] : '';
  const handle = user?.username || profileHandle;
  const author = {};
  if (/^[\w.-]{1,100}$/.test(handle || '') && handle !== '.' && handle !== '..') {
    author.handle = handle;
    author.name = user?.partnername || user?.username || profile?.textContent.trim() || handle;
    author.id = String(user?.userid || handle);
    const avatar = urlOf(user?.avatars?.['256'] || user?.avatars?.['128']);
    if (avatar?.origin === 'https://c.tenor.com' && !avatar.username && !avatar.password) author.avatar_url = avatar.href;
  }
  const tags = Array.isArray(post?.tags) ? post.tags :
    Array.from(panel?.querySelectorAll('.gif-details-container .tag-list a') || [], link => link.textContent.trim());
  const published = Number.isFinite(post?.created) && post.created > 0 ?
    post.created * 1000 : Date.parse(article?.datePublished || detail?.querySelector(':scope > meta[itemprop="datePublished"]')?.content || '');
  const title = post?.title || post?.h1_title || panel?.querySelector('h1')?.textContent.trim() || article?.headline || article?.name || '';
  const description = post?.content_description || panel?.querySelector('.single-view-container .Gif img')?.alt || article?.description || '';
  return {
    site: 'tenor', source_url: current.origin + current.pathname.replace(/\/$/, ''),
    title: title.slice(0, 300), description, author,
    tags: [...new Set(tags.filter(tag => typeof tag === 'string' && tag.trim() && tag.length <= 300))].slice(0, 2000),
    published_at: Number.isFinite(new Date(published).getTime()) ? new Date(published).toISOString() : null,
    page_count: 1,
    assets: [{url: urlOf(best.url).href, ...(post?.media_formats?.tinygif?.url ? {preview_url:post.media_formats.tinygif.url} : {}), kind: 'image', capture_type: 'animation', width: best.dims[0], height: best.dims[1]}]
  };
}
