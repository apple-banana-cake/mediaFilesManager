// This reader runs by value in the active tab's MAIN world.
export function readBilibiliPage() {
  const origin = 'https://www.bilibili.com';
  const sizeLimit = 512 * 1024 ** 2;
  function absolute(value) {
    if (!value || typeof value !== 'string') return null;
    try { return new URL(value, origin); } catch { return null; }
  }
  function work(value) {
    const url = absolute(value);
    if (url?.origin !== origin || url.username || url.password) return null;
    const video = url.pathname.match(/^\/video\/(BV[a-zA-Z0-9]{10})\/?$/);
    if (video) {
      const part = url.searchParams.get('p') ?? '1';
      if (!/^[1-9]\d{0,4}$/.test(part)) return null;
      return {video:video[1], part:Number(part), source:origin + '/video/' + video[1] + '/' + (part === '1' ? '' : '?p=' + part)};
    }
    const opus = url.pathname.match(/^\/opus\/([1-9]\d*)\/?$/);
    return opus ? {opus:opus[1], source:origin + '/opus/' + opus[1]} : null;
  }
  const current = work(location.href);
  if (!current) return {error:'请打开哔哩哔哩的 BV 视频或含图的 opus 图文详情页'};
  const original = work(performance.getEntriesByType('navigation')[0]?.name);
  const initialDocument = original?.source === current.source;
  const text = value => typeof value === 'string' ? value.trim() : '';
  const tagsOf = values => [...new Set(values.map(text).filter(t => t && t.length <= 300))].slice(0,2000);
  const isoDate = value => {
    const date = new Date(value);
    return value && Number.isFinite(date.getTime()) ? date.toISOString() : null;
  };
  function imageUrl(value, avatar = false) {
    const url = absolute(value);
    if (!url || !['http:','https:'].includes(url.protocol) || !/^i[012]\.hdslb\.com$/.test(url.hostname) ||
        url.username || url.password || url.port) return '';
    // Bilibili appends its requested display size/format after the original filename.
    const match = url.pathname.match(/^\/bfs\/(article|album|new_dyn|face)\/[a-zA-Z0-9_-]+\.(?:jpeg|jpg|png|webp|gif)(?=@|$)/i);
    if (!match || avatar !== (match[1] === 'face')) return '';
    return 'https://' + url.hostname + match[0];
  }
  function author(name, id, avatar) {
    if (!text(name)) return {};
    return {name:text(name).slice(0,300), id:/^[1-9]\d*$/.test(id || '') ? String(id) : '',
      avatar_url:imageUrl(avatar, true)};
  }
  function dimension(value) {
    return Number.isInteger(value) && value > 0 && value <= 100000 ? value : 0;
  }

  if (current.opus) {
    const view = document.querySelector('.opus-detail .bili-opus-view');
    const data = view?.__vue__?.$props?.data;
    if (!view || (data?.id_str ? data.id_str !== current.opus : !initialDocument)) {
      return {error:'图文与当前地址尚未匹配，请刷新详情页后重试'};
    }
    const modules = Array.isArray(data?.modules) && data.id_str === current.opus ? data.modules : [];
    if (modules.some(m => ['MODULE_TYPE_PAYWALL','MODULE_TYPE_BLOCKED'].includes(m.module_type)) ||
        view.querySelector('.opus-module-paywall, .opus-module-blocked')) {
      return {error:'当前图文仅展示受限内容，无法核实完整正文'};
    }
    const paragraphs = modules.find(m => m.module_content)?.module_content.paragraphs;
    const body = view.querySelector('.opus-module-content');
    if (!body) return {error:'当前图文没有可识别的图片正文'};
    const pictures = [];
    if (Array.isArray(paragraphs)) {
      for (const paragraph of paragraphs) {
        for (const pic of paragraph?.pic?.pics || []) {
          if (pic.live_url) return {error:'当前图文含实况照片，尚未支持同时保存动态部分'};
          pictures.push({url:imageUrl(pic.url), width:dimension(pic.width), height:dimension(pic.height)});
        }
      }
    } else {
      // Only the work's picture paragraphs. Headers, profiles and sidebars have their own pictures.
      for (const paragraph of body.querySelectorAll('.opus-para-pic')) {
        const frames = paragraph.querySelectorAll('.opus-pic-view .bili-dyn-pic__img picture');
        if (!frames.length) return {error:'部分正文图片尚未加载，请展开图文后重试'};
        for (const frame of frames) {
          const sources = Array.from(frame.querySelectorAll('source[srcset]'), node => node.getAttribute('srcset'));
          sources.push(frame.querySelector('img')?.getAttribute('src'));
          const url = sources.flatMap(set => (set || '').split(',').map(src => imageUrl(src.trim().split(/\s+/)[0]))).find(Boolean);
          pictures.push({url, width:0, height:0});
        }
      }
    }
    if (!pictures.length || pictures.length > 1000 || pictures.some(pic => !pic.url)) {
      return {error:'未能取得整篇图文的正文原图，或图片超过 1000 张'};
    }
    const info = modules.find(m => m.module_author)?.module_author;
    const byline = view.querySelector('.opus-module-author__name');
    const title = view.querySelector('.opus-module-title__text');
    const tags = [];
    for (const link of view.querySelectorAll('a.opus-module-extend__item')) {
      const target = absolute(link.href);
      if (target?.origin === 'https://search.bilibili.com' && target.pathname === '/all' && target.searchParams.has('keyword')) {
        tags.push(link.querySelector('.opus-module-extend__item__text')?.textContent);
      }
    }
    return {site:'bilibili', source_url:current.source, page_count:pictures.length, title:text(title?.textContent).slice(0,300),
      description:text(body.innerText).slice(0,100000), tags:tagsOf(tags), published_at:isoDate(Number(info?.pub_ts) * 1000),
      author:author(info?.name || byline?.textContent, info?.mid, info?.face),
      assets:pictures.map(pic => ({...pic, kind:'image', capture_type:/\.gif$/i.test(pic.url) ? 'animation' : 'image',
        format:pic.url.split('.').pop().toLowerCase()}))};
  }

  function embeddedVideo() {
    for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
      let entry;
      try { entry = JSON.parse(script.textContent); } catch { continue; }
      if (entry?.['@type'] === 'VideoObject' && work(entry.url || entry['@id'])?.video === current.video) return entry;
    }
    return null;
  }
  function initialPlayback() {
    if (!initialDocument) return null;
    for (const script of document.querySelectorAll('script:not([src])')) {
      const source = script.textContent.trimStart();
      const prefix = /^window\.__playinfo__\s*=\s*/.exec(source);
      if (!prefix) continue;
      try { return JSON.parse(source.slice(prefix[0].length).trim().replace(/;$/, '')); } catch { continue; }
    }
    return null;
  }
  const video = window.__INITIAL_STATE__?.videoData;
  const details = video?.bvid === current.video ? video : null;
  const ld = embeddedVideo();
  if (!details && !(initialDocument && ld)) return {error:'当前 BV 号与视频资料不符，请刷新视频页后重试'};
  if (details?.rights?.is_stein_gate || details?.is_upower_exclusive) return {error:'互动或受限稿件尚未支持'};
  const page = details?.pages?.find(p => Number(p.page) === current.part);
  if ((Array.isArray(details?.pages) && !page) || (current.part > 1 && !page)) {
    return {error:'未能核对当前视频的分 P，请打开所选分 P 并刷新后重试'};
  }
  const cid = String(page?.cid || (current.part === 1 && details?.cid) || '');
  const embedded = initialPlayback();
  const live = window.__playinfo__;
  // Live globals may still describe the previous part after client navigation.
  // Unidentified data is accepted only from the original document's inline response.
  const payload = cid && live?.code === 0 ? live : embedded;
  const play = payload?.code === 0 ? payload.data : null;
  if (!play || play.is_preview || play.is_drm || play.drm_type) return {error:'当前作品缺少完整、可下载的公开播放资源，请刷新后重试'};
  function mediaUrl(raw, format) {
    const url = absolute(raw);
    if (!url || url.protocol !== 'https:' || !url.hostname.endsWith('.bilivideo.com') ||
        url.username || url.password || url.port || !url.pathname.toLowerCase().endsWith('.' + format)) return '';
    if (cid && !url.pathname.split('/').pop().startsWith(cid + '-')) return '';
    return url.href;
  }

  const assets = [];
  if (play.dash) {
    const duration = Number(play.dash.duration) || Number(play.timelength) / 1000;
    function tracks(rows, kind) {
      const usable = [];
      for (const row of Array.isArray(rows) ? rows : []) {
        if (!row || row.drm || row.contentProtection || (row.mimeType || row.mime_type) !== kind + '/mp4') continue;
        const urls = [row.baseUrl, row.base_url, ...(row.backupUrl || row.backup_url || [])];
        const url = urls.map(value => mediaUrl(value, 'm4s')).find(Boolean);
        const width = dimension(row.width), height = dimension(row.height);
        const rate = Number(row.bandwidth);
        const size = Number(row.size) || duration * rate / 8;
        if (url && size > 0 && size <= sizeLimit && (kind === 'audio' || (width && height))) {
          const [frames, seconds = 1] = String(row.frameRate || row.frame_rate || '0').split('/').map(Number);
          usable.push({asset:{url, width, height, kind, capture_type:'video', format:'m4s'}, rate, pixels:width * height,
            fps:seconds > 0 && Number.isFinite(frames) ? frames / seconds : 0});
        }
      }
      return usable.sort((a,b) => b.pixels - a.pixels || b.fps - a.fps || b.rate - a.rate);
    }
    const videoTrack = tracks(play.dash.video, 'video')[0];
    const audioTrack = tracks(play.dash.audio, 'audio')[0];
    if (!videoTrack || !audioTrack) return {error:'没有可配对且每轨在 512 MiB 内的 MP4 画面和音频，请检查播放权限或刷新后重试'};
    assets.push(videoTrack.asset, audioTrack.asset);
  } else {
    const parts = play.durl;
    const file = Array.isArray(parts) && parts.length === 1 && parts[0];
    const url = file && [file.url, ...(file.backup_url || [])].map(value => mediaUrl(value, 'mp4')).find(Boolean);
    if (!url || file.size > sizeLimit) return {error:'当前稿件没有可保存的单段 MP4，或文件超过 512 MiB'};
    assets.push({kind:'video', capture_type:'video', format:'mp4', url, width:0, height:0});
  }
  const owner = details?.owner;
  const ldOwner = ld?.author;
  const mid = owner?.mid || /^https:\/\/space\.bilibili\.com\/(\d+)\/?$/.exec(ldOwner?.url)?.[1];
  if (details?.pic) assets[0].preview_url = details.pic.replace(/^\/\//,'https://');
  let title = text(details?.title || ld?.name);
  if (page && details.pages.length > 1) title += ' · P' + current.part + (page.part ? ' ' + page.part : '');
  return {site:'bilibili', source_url:current.source, page_count:1, title:title.slice(0,300),
    description:text(details?.desc ?? ld?.description).slice(0,100000), author:author(owner?.name || ldOwner?.name, mid, owner?.face || ldOwner?.image),
    published_at:isoDate(Number(details?.pubdate) * 1000 || ld?.datePublished || ld?.uploadDate),
    tags:tagsOf(Array.isArray(ld?.keywords) ? ld.keywords : []), assets};
}
