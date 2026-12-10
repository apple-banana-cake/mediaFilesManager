// Chrome injects this function by value into the active tab.
export function readRule34Page() {
  const pageOrigin = 'https://rule34.xxx';
  const pageHosts = ['rule34.xxx', 'www.rule34.xxx'];

  function address(value, base) {
    if (!value) return null;
    try { return new URL(value, base); } catch { return null; }
  }

  function pageAddress(value, base) {
    const url = address(value, base);
    return url?.protocol === 'https:' && pageHosts.includes(url.hostname) &&
      !url.port && !url.username && !url.password && /^\/(?:index\.php)?$/.test(url.pathname)
      ? url : null;
  }

  function postId(url) {
    if (!url) return '';
    const params = url.searchParams;
    const id = params.get('id');
    if (['page', 's', 'id'].some(key => params.getAll(key).length !== 1)) return '';
    return params.get('page') === 'post' && params.get('s') === 'view' &&
      /^[1-9][0-9]*$/.test(id || '') ? id : '';
  }

  function originalAsset(href, current) {
    const url = address(href, current);
    if (url?.protocol !== 'https:' || !/^(?:[a-z0-9-]+\.)?rule34\.xxx$/.test(url.hostname) ||
        url.username || url.password || url.port) return null;
    const file = url.pathname.match(/^\/{1,2}images\/[0-9]+\/([a-z0-9_-]+)\.(jpe?g|png|gif|webp|mp4|webm)$/i);
    if (!file || /^(?:sample|thumbnail)(?:[_-]|$)/i.test(file[1])) return null;
    const format = file[2].toLowerCase();
    const kind = ['mp4', 'webm'].includes(format) ? 'video' : 'image';
    url.hash = '';
    return {url: url.href, kind, format, capture_type: format === 'gif' ? 'animation' : kind};
  }

  function tagName(row, current) {
    let fromSearch = '', visible = '';
    const declared = row.getAttribute('data-tag-name')?.trim();
    if (declared) return declared;
    for (const link of row.querySelectorAll('a[href]')) {
      const href = link.getAttribute('href')?.replace(/&amp;/gi, '&');
      const target = address(href, current);
      const text = link.textContent.trim();
      if (target?.origin === current.origin && text && !/^[?+−-]$|^\d+\s*[kKmM]?$/.test(text)
          && !['+', '-', '?'].includes(href) && (target.searchParams.has('tags') || /\/(?:posts|tags)\//.test(target.pathname)))
        visible ||= text.replace(/\s+/g, '_');
      const url = pageAddress(href, current);
      if (!url) continue;
      const params = url.searchParams;
      if (params.get('page') === 'wiki') {
        const name = params.get('search')?.trim();
        if (name && !/\s/.test(name)) return name;
      } else if (params.get('page') === 'post' && params.get('s') === 'list') {
        const label = link.textContent.trim();
        if (!label || /^[+?−-]$/.test(label)) continue;
        const tokens = params.get('tags')?.trim().split(/\s+/).filter(Boolean) || [];
        const visibleName = label.replace(/\s+/g, '_');
        // A search link may retain other tags from the previous search.
        const name = tokens.length === 1 ? tokens[0] : tokens.find(token => token === visibleName);
        if (name && !name.startsWith('-')) fromSearch ||= name;
      }
    }
    if (fromSearch || visible) return fromSearch || visible;
    // The tag type is already known from the row. Exclude wiki, operator and count links.
    const labels = [...row.querySelectorAll('a[href]')].filter(link => {
      const target = address(link.getAttribute('href'), current);
      return target?.origin === current.origin && target.searchParams.get('page') !== 'wiki';
    }).map(link => link.textContent.trim()).filter(text => text && !/^[?+−-]$|^\d+[kKmM]?$/.test(text));
    return labels.length === 1 ? labels[0].replace(/\s+/g, '_') : '';
  }

  const active = pageAddress(location.href);
  const id = postId(active);
  if (!id) return {error: '请打开 Rule34.xxx 的单条帖子详情页'};
  const source_url = pageOrigin + '/index.php?page=post&s=view&id=' + id;

  const canonical = postId(pageAddress(document.querySelector('link[rel="canonical"]')?.getAttribute('href'), active));
  const originalPage = performance.getEntriesByType('navigation')[0]?.name;
  const loadedId = postId(pageAddress(originalPage));
  for (const row of document.querySelectorAll('#stats li')) {
    const declaredId = row.textContent.trim().match(/^id\s*:\s*([0-9]+)$/i)?.[1];
    if (declaredId && declaredId !== id) return {error: 'Rule34.xxx 页面切换中，请刷新帖子后重试'};
  }
  if ((canonical && canonical !== id) || (loadedId && loadedId !== id)) {
    return {error: 'Rule34.xxx 页面切换中，请刷新帖子后重试'};
  }

  const originals = new Map();
  for (const link of document.querySelectorAll('.link-list a[href]')) {
    if (!/^original\s+(?:image|video|file)$/i.test(link.textContent.trim())) continue;
    const asset = originalAsset(link.getAttribute('href'), active);
    if (asset) originals.set(asset.url.split('?')[0], asset);
  }
  if (originals.size !== 1) return {error: '未找到唯一可核实的 Rule34.xxx 原文件，请打开帖子后重试'};
  const [asset] = originals.values();
  const poster = document.querySelector('#image, #gelcomVideoPlayer')?.getAttribute(asset.kind === 'video' ? 'poster' : 'src');
  if (poster) asset.preview_url = address(poster, active)?.href;

  const tags = new Set(), artists = new Set();
  for (const row of document.querySelectorAll('#tag-sidebar li[class*="tag-type-"], #tag-sidebar .artist-tag-list li, #tag-list li.tag-type-artist, #tag-sidebar li[data-tag-type="artist"]')) {
    const tag = tagName(row, active);
    if (!tag || tag.length > 300 || /[\x00-\x1f\x7f]/.test(tag)) continue;
    if (tags.size < 2000) tags.add(tag);
    if ((row.classList.contains('tag-type-artist') || row.closest?.('.artist-tag-list') || row.dataset?.tagType === 'artist') && !/^(?:unknown_artist|artist_unknown|artist_request|anonymous)$/i.test(tag)) {
      artists.add(tag);
    }
  }
  const posted = document.querySelector('#stats time[datetime]')?.getAttribute('datetime') || '';
  const timestamp = /^\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d{2}:\d{2})$/i.test(posted) ? Date.parse(posted) : NaN;
  return {
    site: 'rule34', source_url, title: 'Rule34 #' + id, description: '', page_count: 1,
    authors: [...artists].map(name => ({name})),
    author: artists.size === 1 ? {name: artists.values().next().value} : {},
    tags: [...tags], published_at: Number.isFinite(timestamp) ? new Date(timestamp).toISOString() : null,
    // The server reads dimensions from the original file. The page can display a resized version.
    assets: [{...asset, width: 0, height: 0}],
  };
}
