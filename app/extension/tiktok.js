// Inject into the active tab. The serialized entry point must contain its own helpers.
export async function readTikTokPage() {
  const origin = 'https://www.tiktok.com';
  const handlePattern = /^[A-Za-z0-9_.]{1,32}$/;
  const feedSelector = 'article[data-e2e="recommend-list-item-container"]';
  const cardSelector = '[data-e2e="search_top-item"], [data-e2e="search_video-item"]';

  function urlOf(value) {
    try { return new URL(value); } catch { return null; }
  }
  function workLink(value) {
    const url = urlOf(value);
    if (url?.origin !== origin || url.username || url.password) return null;
    const match = url.pathname.match(/^\/@([\w.]{1,32})\/(video|photo)\/(\d+)\/?$/);
    return match && {handle: match[1], type: match[2], id: match[3]};
  }
  function sameWork(a, b) {
    return a?.id === b?.id && a?.handle.toLowerCase() === b?.handle.toLowerCase();
  }
  function isVisible(rect) {
    return rect.height > 0 && rect.width > 0 && rect.bottom > 0 && rect.right > 0 &&
      rect.top < innerHeight && rect.left < innerWidth;
  }
  function feedWork() {
    // Feed cards outside the viewport stay mounted and can have preloaded players.
    const cards = Array.from(document.querySelectorAll(feedSelector)).filter(card => {
      const rect = card.getBoundingClientRect();
      return isVisible(rect) && rect.top <= innerHeight / 2 && rect.bottom > innerHeight / 2;
    });
    if (cards.length === 1) {
      const node = cards[0];
      const id = node.querySelector('[data-more-menu-item-id]')?.getAttribute('data-more-menu-item-id');
      const author = urlOf(node.querySelector('[data-e2e="video-author-avatar"]')?.href);
      const handle = author?.origin === origin && author.pathname.match(/^\/@([\w.]{1,32})\/?$/)?.[1];
      if (handle && /^\d+$/.test(id || '')) {
        const linked = Array.from(node.querySelectorAll('a[href]'), a => workLink(a.href)).find(w => w?.id === id);
        if (linked && !sameWork(linked, {id, handle})) throw Error('TikTok 作品与发布者尚未同步，请稍候再采集');
        // TikTok identifies video players on the feed, even when their src is a blob.
        const wrapper = node.querySelector('[id^="xgwrapper-"]');
        if (wrapper && !wrapper.id.endsWith('-' + id)) throw Error('TikTok 播放器仍在切换作品，请稍候再采集');
        return {id, handle, type: linked?.type || 'video', node};
      }
    }
    throw Error('请将一条 TikTok 作品停在推荐页中央，或进入作品详情后采集');
  }
  function activeWork() {
    const current = new URL(location.href);
    if (current.origin !== origin) throw Error('请打开 TikTok 网页版作品');
    const direct = workLink(current.href);
    if (direct) return direct;
    if (current.pathname === '/' || /^\/foryou\/?$/.test(current.pathname)) return feedWork();
    if (/^\/search(?:\/|$)/.test(current.pathname)) {
      const modalId = current.searchParams.get('modal_id');
      if (modalId) {
        const links = Array.from(document.querySelectorAll(cardSelector), card =>
          workLink(card.querySelector('a[href*="/video/"],a[href*="/photo/"]')?.href));
        const work = links.find(link => link?.id === modalId);
        if (work) return work;
      } else {
        const players = Array.from(document.querySelectorAll('video')).filter(video =>
          !video.paused && !video.ended && video.readyState >= 2 &&
          video.closest(cardSelector) && isVisible(video.getBoundingClientRect()));
        if (players.length === 1) {
          const node = players[0].closest(cardSelector);
          const work = workLink(players[0].closest('a[href]')?.href);
          const wrapper = players[0].closest('[id^="xgwrapper-"]');
          if (work?.type === 'video' && wrapper?.id.endsWith('-' + work.id)) return {...work, node};
        }
      }
      throw Error('请在 TikTok 搜索结果中打开一条视频或图集，再采集当前作品');
    }
    throw Error('请打开 TikTok 视频或图集详情页');
  }
  function matches(item, target) {
    return item && (typeof item.id === 'string' || Number.isSafeInteger(item.id)) &&
      String(item.id) === target.id && typeof item.author?.uniqueId === 'string' &&
      item.author.uniqueId.toLowerCase() === target.handle.toLowerCase() && (item.video || item.imagePost);
  }
  function hydrated(doc, target) {
    const script = doc.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__');
    if (!script) return null;
    try {
      const scope = JSON.parse(script.textContent).__DEFAULT_SCOPE__;
      const detail = scope?.['webapp.video-detail']?.itemInfo?.itemStruct;
      if (matches(detail, target)) return detail;
      const list = scope?.['webapp.updated-items'];
      return Array.isArray(list) ? list.find(item => matches(item, target)) : null;
    } catch { return null; }
  }
  function componentItem(node, target) {
    if (!node) return null;
    const key = Object.keys(node).find(k => k.startsWith('__reactFiber$'));
    let fiber = key && node[key];
    // Only inspect this card and its ancestors, never neighboring cards or comments.
    for (let depth = 0; fiber && depth < 48; depth++, fiber = fiber.return) {
      const props = fiber.memoizedProps;
      const found = [props?.item, props?.itemInfo?.itemStruct, props?.itemInfo, props?.data, props?.awemeInfo]
        .find(item => matches(item, target));
      if (found) return found;
    }
    return null;
  }
  async function fetchWork(target) {
    const address = origin + '/@' + target.handle + '/' + target.type + '/' + target.id;
    let response;
    try {
      response = await fetch(address, {credentials: 'same-origin', redirect: 'error', signal: AbortSignal.timeout(12000)});
    } catch { throw Error('无法读取 TikTok 作品资料，请在浏览器打开详情页后重试'); }
    if (!response.ok) throw Error('TikTok 作品详情暂时不可访问（HTTP ' + response.status + '）');
    const limit = 8 * 1024 * 1024;
    if (Number(response.headers.get('Content-Length')) > limit) throw Error('TikTok 作品页面过大');
    const reader = response.body.getReader(), decoder = new TextDecoder();
    const parts = [];
    let bytes = 0;
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > limit) { await reader.cancel(); throw Error('TikTok 作品页面过大'); }
      parts.push(decoder.decode(value, {stream: true}));
    }
    parts.push(decoder.decode());
    return hydrated(new DOMParser().parseFromString(parts.join(''), 'text/html'), target);
  }
  function mediaUrl(value, kind) {
    const url = urlOf(value);
    if (url?.protocol !== 'https:' || url.username || url.password || url.port) return '';
    if (kind === 'image') return /^p\d+(?:-[a-z0-9-]+)?\.tiktokcdn\.com$/.test(url.hostname) ? url.href : '';
    const videoHosts = ['v16-webapp-prime.tiktok.com', 'v19-webapp-prime.tiktok.com', 'v16-webapp.tiktok.com'];
    const mime = url.searchParams.get('mime_type');
    return videoHosts.includes(url.hostname) && url.pathname.startsWith('/video/') &&
      !/\.(?:m3u8|mpd|m4s|ts)$/i.test(url.pathname) && (!mime || /^video[_/]mp4$/i.test(mime)) ? url.href : '';
  }
  const dimension = n => Number.isInteger(n) && n > 0 && n <= 100000 ? n : 0;
  function videoAsset(video) {
    const candidates = [];
    function add(format, urls, w, h, bitrate) {
      if (String(format).toLowerCase() !== 'mp4' || !Array.isArray(urls)) return;
      const url = urls.map(link => mediaUrl(link, 'video')).find(Boolean);
      if (url) candidates.push({url, width: dimension(w), height: dimension(h), bitrate: Number(bitrate) || 0});
    }
    for (const variant of video?.bitrateInfo || []) {
      const addr = variant.PlayAddr;
      add(variant.Format, addr?.UrlList, addr?.Width, addr?.Height, variant.Bitrate);
    }
    const play = video?.playAddr;
    const format = video?.format || (urlOf(play)?.searchParams.get('mime_type') === 'video_mp4' ? 'mp4' : '');
    add(format, [play], video?.width, video?.height, video?.bitrate);
    candidates.sort((a, b) => b.width * b.height - a.width * a.height || b.bitrate - a.bitrate);
    if (!candidates.length) throw Error('当前 TikTok 作品没有可获取的完整 MP4 视频');
    const {url, width, height} = candidates[0];
    return {kind: 'video', format: 'mp4', url, width, height};
  }
  function photoAssets(post) {
    if (!Array.isArray(post?.images) || post.images.length < 1 || post.images.length > 1000) {
      throw Error('未能取得完整的 TikTok 图集');
    }
    return post.images.map(image => {
      const urls = image?.imageURL?.urlList;
      const url = Array.isArray(urls) && urls.map(link => mediaUrl(link, 'image')).find(Boolean);
      if (!url) throw Error('TikTok 图集缺少可获取的作品图片，请刷新详情页后重试');
      const format = urlOf(url).pathname.match(/\.(jpg|jpeg|png|webp)$/i)?.[1].toLowerCase().replace('jpeg','jpg');
      const thumb = image.thumbnail?.urlList?.map(link=>mediaUrl(link,'image')).find(Boolean);
      return {kind: 'image', url, preview_url:thumb, width: dimension(image.imageWidth), height: dimension(image.imageHeight), format};
    });
  }

  try {
    const target = activeWork();
    let item, assets, photo, mediaError;
    function select(candidate) {
      if (!candidate) return false;
      if (candidate.isAd || candidate.takeDown || candidate.isProhibited) throw Error('该 TikTok 作品不可采集');
      const isPhoto = Boolean(candidate.imagePost) || target.type === 'photo';
      try {
        assets = isPhoto ? photoAssets(candidate.imagePost) : [videoAsset(candidate.video)];
      } catch (error) {
        mediaError = error;
        return false;
      }
      item = candidate;
      photo = isPhoto;
      return true;
    }
    if (!select(hydrated(document, target)) && !select(componentItem(target.node, target))) {
      // Search cards sometimes contain only a cover or a subset of a gallery.
      // A direct request uses the normal, public-facing page and checks its item ID again.
      let detail;
      try { detail = await fetchWork(target); } catch (error) { throw mediaError || error; }
      if (!select(detail)) throw mediaError || Error('未能核对当前 TikTok 作品和发布者，请进入该作品的详情页后重试');
    }
    if (!sameWork(activeWork(), target)) throw Error('TikTok 当前作品已切换，请重新采集');
    if (!photo && item.video?.cover) assets[0].preview_url = mediaUrl(item.video.cover, 'image');
    const user = item.author;
    if (!handlePattern.test(user.uniqueId)) throw Error('无法核对 TikTok 发布者账号');
    const author = {handle: user.uniqueId, name: user.nickname?.trim() || user.uniqueId,
                    avatar_url: mediaUrl(user.avatarLarger || user.avatarMedium, 'image')};
    const description = String(item.desc || item.contents?.map(part => part.desc || '').join('\n') || '');
    const title = String(item.imagePost?.title || description.split(/[\r\n]/)[0] || '').trim().slice(0, 300);
    const tags = new Set();
    function tag(name) { if (typeof name === 'string' && name.trim() && name.length <= 300) tags.add(name.trim()); }
    for (const entity of item.textExtra || []) tag(entity.hashtagName);
    for (const part of item.contents || []) for (const entity of part.textExtra || []) tag(entity.hashtagName);
    for (const challenge of item.challenges || []) tag(challenge.title);
    const seconds = Number(item.createTime);
    const date = seconds > 0 && new Date(seconds * 1000);
    return {site: 'tiktok', source_url: origin + '/@' + user.uniqueId + '/' + (photo ? 'photo' : 'video') + '/' + target.id,
            assets, page_count: assets.length, title, description, author, tags: [...tags].slice(0, 2000),
            published_at: date && Number.isFinite(date.getTime()) ? date.toISOString() : null};
  } catch (error) {
    // Network and page exceptions can contain temporary media URLs.
    return {error: error?.message?.includes('TikTok') && !/https?:|www\./i.test(error.message)
      ? error.message : '无法读取当前 TikTok 作品，请刷新详情页后重试'};
  }
}
