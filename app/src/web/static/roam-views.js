import {matchLabels} from '/media-meta.js';
import {pagination} from '/controls.js';
import {animationAttributes, playbackKind} from '/playback.js';

export const modes = {
  home: ['总览', '浏览已保存的媒体。'],
  discover: ['发现', '在当前范围内挑选一批作品，按喜好调整熟悉与新鲜内容的比例。'],
  gallery: ['沉浸画廊', '按原比例连续看图。'],
  time: ['时间漫游', '按接收月份和日期回看。'],
  themes: ['主题集合', '查看已有集合和标签。'],
  walk: ['推荐浏览', '结合收藏、近期接收和较早作品逐件浏览。'],
  compact: ['紧凑浏览', '按名称、标签和类型快速查找。'],
};
export const shelfNames = {recent: '最近接收', related: '收藏相关推荐', older: '较早接收', all: '库中作品'};
const modeIcons = {home: 'library', discover: 'search', time: 'recent', themes: 'tags', walk: 'browse', compact: 'list'};
export const kinds = {image: '图片', animation: '动图', video: '视频', audio: '音频', group: '图集', other: '其他文件'};
export const day = value => /^\d{4}-\d{2}-\d{2}/.test(value || '') ? value.slice(0, 10) : '时间未知';
export const monthName = value => value === 'unknown' ? '时间未知' : String(value || '').replace(/^(\d{4})-(\d\d)$/, '$1 年 $2 月');
export const newSeed = () => 2 + crypto.getRandomValues(new Uint32Array(1))[0] % 2147483644;

export function topicList(meta) {
  return [
    ...meta.collections.map(x => ({key: 'collection:' + x.id, name: x.name, kind: '我的智能集合', scope: JSON.parse(x.spec)})),
    ...meta.tags.filter(x => x.usage_count).sort((a, b) => b.usage_count - a.usage_count).map(x => ({
      key: 'tag:' + x.id, name: x.name, aliases: x.aliases,
      kind: x.category_name ? '标签 · ' + x.category_name : '标签归集', scope: {tag_ids: [x.id]}
    })),
    {key: 'rule:favorites', name: '我的收藏', kind: '规则集合', scope: {collection: 'favorites'}},
    {key: 'rule:recent', name: '最近七天', kind: '规则集合', scope: {collection: 'recent'}},
    {key: 'rule:video', name: '视频', kind: '规则集合', scope: {media_type: 'video'}},
  ];
}

export function pageQuery(s, scope) {
  const filters = {
    keyword: String(s.q || '').trim(), media_type: s.type || null,
    tag_ids: s.tag ? [Number(s.tag)] : [], collection: s.fav ? 'favorites' : ''
  };
  const query = new URLSearchParams({scope: JSON.stringify(scope), filters: JSON.stringify(filters), sort: s.order || 'newest'});
  if (s.mode === 'time') {
    query.set('timeline', '1');
    if (s.month) query.set('month', s.month);
  }
  if (s.mode === 'walk') {
    query.set('seed', Number(s.seed) || 1);
    if (Array.isArray(s.lead)) query.set('lead', s.lead.slice(0, 15).join(','));
  }
  return query;
}

export function createViews({esc, icon, title}) {
  const pic = (id, kind = 'image', size = 'thumb', row = null) => `<span class="rv-picture">${icon(kind)}${id ? `<img src="/${size}/${Number(id)}" loading="lazy" decoding="async" alt="" ${row && !row.missing && ['image', 'video', 'animation'].includes(row.media_type) ? `data-roam-poster="${id}" ${row.media_type === 'image' ? '' : 'data-motion-poster'} width="${Number(row.width) || 0}" height="${Number(row.height) || 0}"` : ''}>` : ''}</span>`;
  const select = (name, text, items, value) => `<label class="rv-select"><span>${text}</span><select data-rfield="${name}" aria-label="${text}">${items.map(([key, name]) => `<option value="${esc(key)}"${String(key) === String(value ?? '') ? ' selected' : ''}>${esc(name)}</option>`).join('')}</select></label>`;

  function search(value, placeholder) {
    return `<form class="rv-search" data-rsearch>${icon('search')}<input type="search" name="q" autocomplete="off" spellcheck="false" value="${esc(value)}" placeholder="${esc(placeholder)}" aria-label="${esc(placeholder)}"><button type="submit">搜索</button></form>`;
  }

  function nav(mode) {
    return `<div class="rv-navigation"><nav class="rv-nav" aria-label="漫游页面">${Object.entries(modeIcons).map(([key, glyph]) =>
      `<button type="button" data-rmode="${key}" title="${modes[key][1]}" ${key === mode ? 'aria-current="page"' : ''}>${icon(glyph)}${modes[key][0]}</button>`).join('')}</nav>
      ${mode === 'home' ? `<button class="rv-jump" data-rjump hidden aria-controls="rv-gallery-title">${icon('gallery')}沉浸画廊</button>` : ''}</div>`;
  }

  function shelfCards(key, rows, lead) {
    return rows.map((row, i) => {
      const feature = lead && i === 0;
      const detail = key === 'related'
        ? (row.reason_weight === 3 ? '共同标签 · ' : '同一发布者 · ') + row.reason
        : (kinds[row.media_type] || '文件') + ' · ' + day(row.imported_at);
      const source = key === 'related' && row.anchor_name ? '（来自收藏《' + row.anchor_name + '》）' : '';
      return `<article class="rv-card${feature ? ' rv-feature' : ''}">
        <button type="button" class="rv-thumb-card" data-rshelf="${key}" data-index="${i}">
          ${pic(row.id, row.media_type, 'thumb', feature && row.media_type === 'image' ? row : null)}
          <span class="rv-caption"><strong>${esc(title(row))}</strong><small title="${esc(detail + source)}">${esc(detail)}</small></span>
        </button>${star(row)}</article>`;
    }).join('');
  }

  function home(overview, resume) {
    const keys = Object.keys(shelfNames).filter(key => overview[key]?.length);
    const shelves = keys.map((key, i) => {
      const rows = overview[key];
      const lead = i === 0 && !(rows.length === 5 && ['related', 'older'].includes(key));
      return `<section class="rv-shelf"><header><h2>${shelfNames[key]}</h2>
        ${key === 'older' ? `<button type="button" data-rshuffle>${icon('refresh')}换一批</button>` : ''}</header>
        <div class="rv-shelf-row${lead ? ' rv-spread' : ''}" data-count="${rows.length}">${shelfCards(key, rows, lead)}</div></section>`;
    }).join('');
    return `<div class="rv-intro rv-home-tools">${search('', '搜索全部作品或标签')}
      <a class="button" href="#browse">${icon('library')}全部作品</a>
      ${keys.length ? `<button class="button primary" data-rstart>${icon('play')}开始浏览</button>` : ''}
      ${resume ? `<button class="button" data-rresume>${icon('recent')}继续浏览</button>` : ''}</div>
      ${shelves || '<div class="rv-empty"><h3>媒体库中还没有作品</h3><button class="button" data-action="import">导入媒体</button></div>'}`;
  }

  function filters(s, meta, topics, topic) {
    const showOrder = s.mode === 'compact' || s.mode === 'gallery' || s.mode === 'themes';
    const tags = meta.tags.filter(t => t.usage_count);
    const opts = [['', '全部类型'], ...Object.entries(kinds)];
    const chips = [[s.q, 'q', '搜索 · ' + s.q], [s.type, 'type', kinds[s.type]], [s.fav, 'fav', '已收藏'], [s.tag, 'tag', tags.find(t => t.id === Number(s.tag))?.name || '标签']];
    if (s.scope && s.mode !== 'themes') chips.push([s.scope, 'scope', topic?.name]);
    const applied = chips.filter(([v]) => v);
    return `<div class="rv-tool"><div class="rv-search-line">${search(s.q || '', topic ? '在「' + topic.name + '」内搜索' : '搜索全部作品或标签')}
      <details class="rv-filter"${s.tag || s.type || (s.scope && s.mode !== 'themes') ? ' open' : ''}><summary aria-controls="rv-filter-fields">${icon('filter')}筛选</summary></details>
      <label class="rv-check"><input type="checkbox" data-rfield="fav" ${s.fav ? 'checked' : ''}>仅看收藏</label>
      ${showOrder ? select('order', '排序', [['newest', '最近接收'], ['oldest', '最早接收'], ['name', '名称'], ['size', '文件大小']], s.order || 'newest') : ''}</div>
      <div id="rv-filter-fields" class="rv-filter-fields">
      ${select('type', '媒体类型', opts, s.type)}${select('tag', '包含标签', [['', '全部标签'], ...tags.map(t => [t.id, t.name])], s.tag)}
      ${s.mode === 'themes' ? '' : select('scope', '浏览范围', [['', '全部作品'], ...topics.filter(t => !t.key.startsWith('tag:')).map(t => [t.key, t.name])], s.scope)}
      </div>
      ${applied.length ? `<div class="rv-chips">${applied.map(([, field, name]) => `<button data-rclear="${field}" aria-label="移除${esc(name)}">${esc(name)} ×</button>`).join('')}<button data-rreset>清除条件</button></div>` : ''}</div>`;
  }

  function star(row) {
    return `<button class="rv-star icon-button card-favorite ${row.favorite ? 'on' : ''}" data-rstar="${row.id}" aria-label="${row.favorite ? '取消收藏' : '收藏'} ${esc(title(row) || `作品 ${row.id}`)}" aria-pressed="${!!row.favorite}">${icon('favorite')}</button>`;
  }

  function card(row, index, mode) {
    const compact = mode === 'compact';
    const hit = row.search_match;
    const match = row.discoveryReason || (hit ? (hit.member != null ? '组内 · ' : '') + matchLabels[hit.field] + ' · ' + hit.match : '');
    const poster = row.cover || row;
    return `<article class="rv-card"><button class="rv-work" data-rindex="${index}" aria-label="查看${esc(title(row) || `作品 ${row.id}`)}">${pic(poster.id, poster.media_type, 'thumb', mode === 'gallery' ? poster : null)}
      <span class="rv-card-text"><small title="${esc(match)}">${esc(match || kinds[row.media_type] || '文件')}${compact ? ' · ' + esc(day(row.imported_at)) : ''}</small><strong>${esc(title(row))}</strong>
      ${compact && row.tags.length ? `<span class="rv-tagline">${row.tags.map(t => esc(t.name)).join(' / ')}</span>` : ''}</span></button>${star(row)}</article>`;
  }

  function density(mode, value) {
    const options = mode === 'compact' ? [['standard', '标准'], ['dense', '密集'], ['list', '列表']] : [['standard', '标准'], ['wide', '宽松']];
    return `<div class="rv-density" aria-label="显示密度">${options.map(([key, name]) => `<button data-rdensity="${key}" aria-pressed="${value === key}">${name}</button>`).join('')}</div>`;
  }

  function timeline(data) {
    const months = [['', '全部月份'], ...data.months.map(m => [m.month, monthName(m.month) + ' · ' + m.count])];
    if (data.month && !data.months.some(m => m.month === data.month)) months.push([data.month, monthName(data.month) + ' · 0']);
    return `<div class="rv-timeline"><aside>${select('month', '接收月份', months, data.month)}</aside><div class="rv-dates"></div></div>`;
  }

  function timelineBatch(items, start) {
    const groups = new Map();
    items.forEach((row, i) => {
      const date = day(row.imported_at);
      if (!groups.has(date)) groups.set(date, []);
      groups.get(date).push(card(row, start + i, 'time'));
    });
    return [...groups].map(([date, cards]) => `<section class="rv-day"><h3>${esc(date)}</h3><div class="rv-grid">${cards.join('')}</div></section>`).join('');
  }

  function walk(row, index, total, position, upcoming, reason, prefs) {
    const poster = row.cover || row;
    const source = poster.media_type === 'image' ? 'media' : ['video', 'animation'].includes(poster.media_type) ? 'preview' : 'thumb';
    const kind = playbackKind(poster);
    const player = !row.missing && !poster.missing && (kind === 'audio' || kind === 'video');
    const name = esc(title(row));
    const animation = prefs.roam_enabled && prefs.roam_animation ? animationAttributes(poster) : '';
    const frame = player
      ? `<div class="rv-walk-frame"><div class="rv-picture rv-walk-${kind}">${kind === 'audio' ? icon('audio') : ''}
          <${kind} data-walk-player controls preload="metadata" aria-label="${name || `作品 ${row.id}`}" ${kind === 'video' ? `playsinline poster="/preview/${Number(poster.id)}"` : ''}></${kind}></div></div>`
      : `<button class="rv-walk-frame" data-rindex="${index}" ${animation} aria-label="打开${name || `作品 ${row.id}`}">${pic(poster.id, poster.media_type, source)}</button>`;
    return `<article class="rv-walk"><div class="rv-walk-main">
      ${frame}
      <div class="rv-walk-caption"><div><small>${esc(kinds[row.media_type] || '文件')} · ${esc(day(row.imported_at))}</small><h2>${name}</h2></div>
      <div class="rv-walk-actions">${player ? `<button type="button" class="button" data-rindex="${index}">查看作品</button>` : ''}${star(row)}</div></div>
      <div class="rv-walk-step"><button class="button" data-rstep="-1" data-page-step="-1" ${position === 0 ? 'disabled' : ''}>← 上一件</button><span>${position + 1} / ${total}</span>
      ${position + 1 < total ? '<button class="button primary" data-rstep="1" data-page-step="1">下一件 →</button>' : '<button class="button primary" data-rround>重新推荐</button>'}</div></div>
      <aside class="rv-walk-aside"><h3>推荐依据</h3><p>${esc(reason)}</p>
      <div class="rv-chips">${row.tags.map(t => `<button data-rtopic="tag:${t.id}">${esc(t.name)}</button>`).join('')}</div>
      ${upcoming.length ? `<h3>接下来</h3><div class="rv-queue">${upcoming.map((next, i) => `<button data-rindex="${index + i + 1}">${pic(next.cover?.id || next.id, next.media_type)}<span><strong>${esc(title(next))}</strong><small>${esc(kinds[next.media_type] || '文件')}</small></span></button>`).join('')}</div>` :
        position + 1 === total ? '<p>本轮已看完。</p>' : ''}</aside></article>`;
  }

  function catalogue(topics) {
    return `<div class="rv-topics">${topics.map(t => `<button class="rv-topic" data-rtopic="${esc(t.key)}"><span class="rv-collage" data-count="${t.ids.length}">${t.ids.length ? t.ids.map(id => pic(id)).join('') : pic(null, 'tags')}</span>
      <small>${esc(t.kind)} · ${t.total} 件</small><strong>${esc(t.name)}</strong></button>`).join('')}</div>`;
  }

  const pager = (page, total, limit) => total > limit ? `<nav class="pagination" aria-label="作品分页">${pagination(page, Math.ceil(total / limit), 'data-rpage', '作品')}</nav>` : '';
  return {home, shelfCards, nav, filters, card, walk, catalogue, timeline, timelineBatch, density, pager, search};
}
