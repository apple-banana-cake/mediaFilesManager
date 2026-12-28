import {gridSpeed} from '/grid-speed.js';
import {bindTagSearch} from '/tag-search.js';
import {createImportWorkspace} from '/import-workspace.js';
import {askConfirmation, readResponse, consumeEvents} from '/dialog.js';
import {startTagReview} from '/tag-review.js';
import {explain, installButtonFeedback, setTagWriteLock} from '/button-feedback.js';
import {tagMark, publishedText, observeCategoryColors, helpTip, matchLabels, reducedQuery} from '/media-meta.js';
import {createEditor} from "/editor.js";
import {linkList} from "/links.js";
import {createAuthorBrowser} from "/authors.js";
import {
  observeControls, enhanceControls, categoryInput, closeControls, observeHelpTips,
  bindDetailDismiss, pagination
} from "/controls.js";
import {createTagManager} from "/management.js";
import {createGroupBrowser} from "/groups.js";
import {observeRoaming, upgradeRoamingPosters} from "/roaming.js";
import {rememberView} from '/discovery.js';
import {createRoamHome} from "/roam-home.js";
import {createRoamReader} from "/roam-reader.js";
import {addPlaybackOptions, playbackKind, previewMarkup} from "/playback.js";
import {installDesktopPlayback} from "/desktop-playback.js";
import {createImageViewer} from "/image-viewer.js";
import {renderSettings} from "/settings-page.js";
import {createSourceSearch} from "/source-search.js";
import {tools, renderTools, renderDuplicates} from "/tools.js";
import {catalog} from "/tool-catalog.js";
import {renderBoard} from '/board.js';
import {createReading,videoMarks,seekTo} from '/reading.js';
import {organize,historyMarkup} from '/organize.js';
import {removalNotes} from '/versions.js';
import {createToolFlow} from '/tool-flow.js';
import {renderWorkshop} from "/workshop.js";
import {installPhoneUI} from "/phone-ui.js";
"use strict";
const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const hint = (label, topic, text) => helpTip(label, topic, esc, text);
const icons = {
  stats: '<path d="M4 3v17h17M9 16v-5m5 5V5m5 11V8"/>',
  compare: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M12 2v20M6 9h3m6 6h3"/>',
  colors: '<path d="M12 3a9 9 0 0 0 0 18c5 0-2-6 3-6h2a4 4 0 0 0 4-4c0-4-4-8-9-8Z"/><circle cx="7" cy="12" r=".8"/><circle cx="10" cy="8" r=".8"/><circle cx="15" cy="8" r=".8"/>',
  crop: '<path d="M6 3v13a2 2 0 0 0 2 2h13M3 6h13a2 2 0 0 1 2 2v13"/>',
  split: '<path d="M12 3v2m0 3v2m0 3v2m0 3v3M8 5H3v14h5M16 5h5v14h-5"/>',
  library: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  browse: '<circle cx="12" cy="12" r="9"/><path d="m16 8-2.5 5.5L8 16l2.5-5.5Z"/>',
  authors: '<circle cx="9" cy="8" r="3"/><path d="M3 21v-3a6 6 0 0 1 12 0v3M17 5a3 3 0 0 1 0 6M18 15a5 5 0 0 1 3 4v2"/>',
  tags: '<path d="M3 4v7l10 10 8-8L11 3H4Z"/><circle cx="7.5" cy="7.5" r="1"/>',
  tasks: '<rect x="5" y="4" width="15" height="17" rx="2"/><path d="M9 3h7v4H9zM9 12l2 2 5-5M9 18h7"/>',
  archives: '<path d="M3 7h18M5 7v14h14V7M8 7V3h8v4M10 11v6M14 11v6"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="m9 3-1 3-3 1-2 3 2 2-1 3 2 3 3-1 2 3h4l1-3 3-1 2-3-2-2 1-3-2-3-3 1-2-3Z"/>',
  favorite: '<path d="m12 3 2.8 5.8 6.4.9-4.6 4.5 1 6.4-5.6-3-5.7 3 1.1-6.4L3 9.7l6.3-.9Z"/>',
  recent: '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  image: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8" cy="8" r="1.5"/><path d="m3 17 5-5 4 4 4-6 5 7"/>',
  animation: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m10 9 5 3-5 3Z"/>',
  other: '<path d="M14 3H6a1 1 0 0 0-1 1v16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8Z"/><path d="M14 3v5h5"/>',
  video: '<rect x="3" y="5" width="14" height="14" rx="2"/><path d="m17 10 4-3v10l-4-3"/>',
  audio: '<path d="M9 18V5l11-2v13M9 8l11-2"/><ellipse cx="6" cy="18" rx="3" ry="3"/><ellipse cx="17" cy="16" rx="3" ry="3"/>',
  group: '<rect x="3" y="7" width="14" height="14" rx="2"/><path d="M7 3h14v14M8 12h4M10 10v4"/>',
  search: '<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>',
  tools: '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M3 12h18M8 11v3m8-3v3"/>',
  duplicates: '<rect x="7" y="3" width="14" height="14" rx="2"/><path d="M3 8v11a2 2 0 0 0 2 2h11M7 14l4-4 3 3 2-2 5 5"/><circle cx="16" cy="7" r="1"/>',
  source: '<path d="M8 3H5a2 2 0 0 0-2 2v3m13-5h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3"/><circle cx="12" cy="12" r="5"/><path d="m16 16 5 5"/>',
  filter: '<path d="M3 7h3m4 0h11M3 17h11m4 0h3"/><circle cx="8" cy="7" r="2.2"/><circle cx="16" cy="17" r="2.2"/>',
  add: '<path d="M5 12h14M12 5v14"/>',
  help: '<circle cx="12" cy="12" r="9"/><path d="M9.4 9a2.65 2.65 0 1 1 4.1 2.2c-1 .63-1.5 1.1-1.5 2.3M12 16.8v.1"/>',
  refresh: '<path d="M20 4v6h-6M4 20v-6h6M20 10a8.2 8.2 0 0 0-15-2M4 14a8.2 8.2 0 0 0 15 2"/>',
  gallery: '<rect x="3" y="4" width="8" height="16" rx="1.5"/><rect x="14" y="4" width="7" height="6" rx="1.5"/><rect x="14" y="13" width="7" height="7" rx="1.5"/>',
  play: '<path d="M6 5.1a1 1 0 0 1 1.5-.88l12 6.9a1 1 0 0 1 0 1.76l-12 6.9A1 1 0 0 1 6 18.9Z" fill="currentColor" stroke="none"/>',
  folder: '<path d="M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18"/>',
  missing: '<path d="M10 3H5a2 2 0 0 0-2 2v5m18 0V5a2 2 0 0 0-2-2h-5M3 14v5a2 2 0 0 0 2 2h5m4 0h5a2 2 0 0 0 2-2v-5"/><path d="M12 8v5m0 3v.1"/>',
  person: '<circle cx="12" cy="8" r="4"/><path d="M4.5 21a7.5 7.5 0 0 1 15 0"/>',
  list: '<path d="M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1M3 19h1"/>',
  moon: '<path d="M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11Z"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1 1M18 18l1 1M5 19l1-1M18 6l1-1"/>'
};
const icon = key => `<svg viewBox="0 0 24 24" aria-hidden="true">${Object.hasOwn(icons, key) ? icons[key] : icons.other}</svg>`;
const labels = {
  library: "媒体库", roam: "漫游", browse: "漫游", tools: "工具", authors: "发布者", manage: "标签",
  ...Object.fromEntries(Object.entries(tools).map(([key, tool]) => [key, tool.name])),
  "tag-review": "AI 标签整理", tasks: "任务", archives: "恢复", settings: "设置"
};
const types = {image: "图片", animation: "动图", video: "视频", audio: "音频", group: "组"};
const S = {
  meta: null, items: [], total: 0, selected: new Set(), spec: {}, page: 0, sort: "newest",
  view: "grid", route: "library", key: "", detail: null, dirty: false, modalDirty: false,
  tasks: [], taskSignature: "", load: 0, management: "tag", authorPage: 0, archivePage: 0
};
const authorOrigins = [];
const toolFlow=createToolFlow({api,modal,closeModal,navigate,meta:()=>S.meta,pageState,esc,icon,toast,
  restore:page=>{S.toolReturn=page;location.hash=page.hash;}
});
let replayingEdit = false;
let toastTimer, searchTimer, lastHash = location.hash, modalCleanup = null, modalSave = null, pollTimer, pollSettings;
let pollTools, workshop;
function leaveWorkshop() {
  if (!workshop) return;
  workshop.close();
  workshop = pollTools = null;
  delete document.body.dataset.workshop;
}

function toast(message, error = false) {
  const node = $('#toast');
  const parent = document.querySelector('#action-confirm[open]') || document.querySelector('#modal[open]') || [...document.querySelectorAll('dialog[open]:not(.select-popup)')].at(-1) || document.body;
  if (node.parentElement !== parent) parent.append(node);
  clearTimeout(toastTimer);
  node.textContent = message;
  node.classList.toggle('error', error);
  node.hidden = false;
  toastTimer = setTimeout(() => node.hidden = true, error ? 12000 : 4500);
}

document.addEventListener('close', e => {
  const node = $('#toast');
  if (node && e.target.contains(node)) document.body.append(node);
}, true);
const androidPage = navigator.userAgent.includes('MediaFilesManagerAndroid/');
if (androidPage) {
  document.documentElement.classList.add('android');
  window.phoneCloseChoices = () => {
    if (!document.querySelector('.select-popup')) return false;
    closeControls();
    return true;
  };
  const menu = document.createElement('dialog');
  menu.id = 'phone-menu';
  menu.setAttribute('aria-label', '媒体库菜单');
  menu.innerHTML = '<div class="phone-menu-head"><b>电脑媒体库</b><button class="button">关闭</button></div>';
  const sidebar = $('.sidebar');
  sidebar.querySelector('.brand').remove();
  $('.local-card-name',sidebar).textContent = '电脑媒体库';
  sidebar.querySelector('.sidebar-bottom').insertAdjacentHTML('afterbegin',
    '<div class="phone-history"><button class="button" id="phone-undo" disabled>撤销</button><button class="button" id="phone-redo" disabled>重做</button></div>');
  menu.append(sidebar);
  document.body.append(menu);
  $('.topbar').insertAdjacentHTML('afterbegin','<button class="icon-button" id="phone-open" aria-label="菜单" aria-haspopup="dialog">'+icon('list')+'</button>');
  $('#phone-open').onclick = () => menu.showModal();
  menu.addEventListener('click', event => {
    if (event.target === menu || event.target.closest('button')) menu.close();
  },true);
  for (const key of ['undo','redo']) $('#phone-'+key).onclick = () => applyEditHistory(key);
  installPhoneUI({icon, select, state:S, navigate, home:async () => {
    if (!await clean()) return;
    await importEditor.flush();
    location.href='/phone.html#home';
  }, toast});
  window.phoneShared = () => {
    if (!editor.active && !S.dirty && !S.modalDirty && !document.querySelector('dialog[open]'))
      location.href='/phone.html#inbox';
    else toast('分享链接已保留，请在结束编辑后打开「本机」。');
  };
  $('#help').target = '_self';
  $('#help').title = '使用帮助';
  $('#help').setAttribute('aria-label','使用帮助');
  window.phonePicked = async id => {
    if (importEditor.active) importEditor.add([{id, name:'手机暂存'}]);
    else if (editor.active) toast('已暂存在手机，结束编辑后可从「本机」继续。');
    else await openEditor({upload:id});
  };
}
const desktopPage = navigator.userAgent.includes('MediaFilesManagerDesktop');
const pageId = (performance.getEntriesByType('navigation')[0]?.type === 'reload' && sessionStorage.getItem('mfm-page')) || ((desktopPage ? 'desktop-' : '') + crypto.randomUUID());
sessionStorage.setItem('mfm-page', pageId);
let reviewSession = null, remoteReviewBusy = false;
const reviewBusy = () => Boolean(reviewSession?.locked || remoteReviewBusy);
const lockReason = '标签整理正在使用标签库，请先保存或结束整理，再进行此操作。';
installButtonFeedback();

function updateReviewLink() {
  const link = $('#review-link');
  link.hidden = !reviewSession;
  if (reviewSession && link.textContent !== '标签整理 · ' + reviewSession.message) link.textContent = '标签整理 · ' + reviewSession.message;
  setTagWriteLock(reviewBusy() ? lockReason : '', remoteReviewBusy && !reviewSession?.locked);
}

function showTagReview(visible) {
  $('#tag-review-root').hidden = !visible;
  reviewSession?.view.setVisible(visible);
}

function openTagReview(launch) {
  if (reviewSession) {
    navigate('tag-review');
    return;
  }
  if (remoteReviewBusy) {
    explain(lockReason);
    return;
  }
  const session = {id: crypto.randomUUID(), message: '生成中', locked: true};
  reviewSession = session;
  const root = $('#tag-review-root');
  updateReviewLink();
  navigate('tag-review');
  session.view = startTagReview(root, launch, {
    id: session.id, pageId,
    close() {
      reviewSession = null;
      root.replaceChildren();
      updateReviewLink();
      if (location.hash.startsWith('#tag-review')) navigate('manage');
    },
    notice(message, locked) {
      if (reviewSession !== session) return;
      session.message = message;
      session.locked = locked;
      session.reviewing = locked;
      remoteReviewBusy = false;
      updateReviewLink();
      explain('AI 标签整理 · ' + message);
    },
    onSaved(result) {
      tagManager.remapSelection(result);
      api('/api/bootstrap').then(meta => {
        S.meta = meta;
        if (S.route === 'manage' && !editor.active && !S.dirty && !S.modalDirty) tagManager.render();
      }).catch(e => toast('标签已保存，刷新列表失败：' + e.message, true));
    }
  });
}

$('#review-link').onclick = () => navigate('tag-review');

async function api(path, body, options = {}) {
  const headers = {
    "X-Library-Page": pageId,
    ...(body === undefined ? {} : {"Content-Type": "application/json", "X-Library-Token": S.meta.token}),
    ...options.headers
  };
  const {receive,...fetchOptions}=options;
  const response = await fetch(path, {
    cache: "no-store",
    ...(body === undefined ? {} : {method: "POST", body: JSON.stringify(body)}), ...fetchOptions,
    headers
  });
  return receive ? consumeEvents(response,receive) : readResponse(response);
}

function size(value) {
  if (!value) return "—";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (value >= 1024 && i < u.length - 1) {
    value /= 1024;
    i++;
  }
  return `${value.toFixed(i > 1 ? 1 : 0)} ${u[i]}`;
}

const lastRoamFailure = new Map();

function reportRoamFailure(phase, error) {
  if (error) toast(error.message || String(error), true);
  if (!S.meta?.token) return;
  const now = Date.now();
  if (now - (lastRoamFailure.get(phase) || 0) < 15000) return;
  lastRoamFailure.set(phase, now);
  api('/api/logs/event', {phase}).catch(() => {});
}

const time = value => !value ? "—" : `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2, "0")}`;
const title = row => row.alias || row.original_name || '';

function navigationBusy() {
  return editor === importEditor ? !importEditor.canSuspend : editor.busy;
}

function clean() {
  if (navigationBusy()) return false;
  return !(S.modalDirty || (S.dirty && editor !== importEditor)) || askConfirmation("还有未保存的修改，确定放弃吗？", "放弃修改", "未保存的修改");
}

function pageState() {
  return {
    hash: location.hash || '#library', scroll: window.scrollY, selected: [...S.selected],
    group: groupBrowser.id
  };
}

async function navigate(route, spec = {}, page = 0, item = null, {themes = false, sort = S.sort} = {}) {
  if (navigationBusy()) {
    toast("请等待当前操作完成");
    return;
  }
  if (!await clean()) return false;
  if (route === 'authors' && (S.route !== 'authors' || (spec.author_id && spec.author_id !== S.spec.author_id))) {
    if (S.route !== 'authors') authorOrigins.length = 0;
    const origin = pageState();
    if (authorOrigins.at(-1)?.hash !== origin.hash) authorOrigins.push(origin);
    if (authorOrigins.length > 30) authorOrigins.shift();
  }
  S.dirty = false;
  S.modalDirty = false;
  const query = new URLSearchParams();
  if (Object.keys(spec).length) query.set("spec", JSON.stringify(spec));
  if (page) query.set("page", page);
  if (sort !== "newest") query.set("sort", sort);
  if (themes) query.set("themes", "1");
  if (item) query.set("item", item);
  const hash = `#${route}${query.size ? "?" + query : ""}`;
  if (location.hash === hash) routePage();
  else location.hash = hash;
}

async function backFromAuthor() {
  if (!await clean()) return;
  S.dirty = false;
  S.modalDirty = false;
  let origin;
  do {origin = authorOrigins.pop();} while (origin?.hash === location.hash);
  S.authorReturn = origin || {hash: S.spec.author_id ? '#authors' : '#library', scroll: 0, selected: [], group: null};
  location.hash = S.authorReturn.hash;
}

function collection(value) {
  navigate("library", value ? {collection: value} : {});
}

function empty(symbol, heading, body, action = "") {
  return `<div class="empty-state"><span class="empty-symbol">${icon(symbol)}</span><h2>${esc(heading)}</h2><p>${esc(body)}</p>${action}</div>`;
}

const buttonHelp = {
  'export-config': 'backupConfig', 'export-media': 'exportMedia',
  'export-json': 'exportJSON', scan: 'pathScan',
  'rebuild-thumbs': 'thumbnails', 'config-import': 'restoreConfig'
};

function button(text, action, extra = '') {
  const control = `<button type="button" class="button" data-action="${action}" ${extra}>${text}</button>`;
  return buttonHelp[action] ? `<span class="feature-help">${control}${hint(text, buttonHelp[action])}</span>` : control;
}

function staticHelp() {
  $('#filters').insertAdjacentHTML('afterbegin', '<span class="help-label search-example">多词搜索 · 海边 帆船 -夜景 ' + hint('多词搜索','wordSearch') + '</span>');
  for (const [selector, label, key] of [['#filter-tags', '包含标签', 'includeTags'], ['#filter-exclude', '排除标签', 'excludeTags'], ['#filter-mode', '匹配方式', 'tagMode'], ['.collection-label', '智能集合', 'smartCollection']]) {
    const node = $(selector), container = node.closest('label') || node, first = container.firstChild;
    const text = document.createElement('span');
    text.className = 'help-label';
    text.textContent = first.textContent;
    text.insertAdjacentHTML('beforeend', hint(label, key));
    first.replaceWith(text);
  }
}

function applyTheme(theme) {
  try {localStorage.setItem("mfm-theme", theme);} catch {}
  $("#theme-toggle").setAttribute("aria-label", theme === "dark" ? "切换浅色外观" : "切换深色外观");
  document.body.classList.toggle("dark", theme === "dark");
  $("#theme-toggle").innerHTML = icon(theme === "dark" ? "sun" : "moon") + `<span class="nav-text">${theme === "dark" ? "切换浅色外观" : "切换深色外观"}</span>`;
}

function renderNavigation() {
  $("#demo-badge").hidden = !S.meta.demo;
  const inTool = Object.hasOwn(tools, S.route);
  if (androidPage) {
    const active = inTool ? 'tools' : S.route==='browse' ? 'roam' : S.route;
    for (const tab of $$('#phone-nav [data-route]')) {
      if (tab.dataset.route===active) tab.setAttribute('aria-current','page');
      else tab.removeAttribute('aria-current');
    }
  }
  $('#tools-back').hidden = !inTool;
  $("#navigation").innerHTML = Object.entries(labels).filter(([key]) => key !== 'browse' && key !== 'tag-review' && !Object.hasOwn(tools, key)).map(([key, label]) => {
    const active = (S.route === key && !(key === 'library' && S.spec.collection)) ||
      (key === 'roam' && S.route === 'browse') || (key === 'tools' && inTool);
    return `<button class="nav-item ${active ? "active" : ""}" data-route="${key}" title="${label}" ${active ? 'aria-current="page"' : ""}>${icon(key === "manage" ? "tags" : key === "roam" ? "browse" : key)}<span class="nav-text">${label}</span>${key === "library" ? `<span class="nav-count">${Object.values(S.meta.stats).reduce((total, entry) => total + entry.count, 0)}</span>` : ""}</button>`;
  }).join("");
  const builtins = [["favorites", "我的收藏", "favorite"], ["recent", "最近接收", "recent"], ["untagged", "尚未分类", "folder"], ["unauthored", "未标记发布者", "person"], ["missing", "文件待检索", "missing"]];
  $("#collections").innerHTML = builtins.map(([key, label, symbol]) => `<button class="nav-item ${S.spec.collection === key ? 'active' : ''}" data-collection="${key}" title="${label}">${icon(symbol)}<span class="nav-text">${label}</span></button>`).join("") + S.meta.collections.map(row => `<div class="nav-item"><button class="icon-button" data-saved="${row.id}" title="${esc(row.name)}">${icon("group")}</button><button class="nav-text collection-open" data-saved="${row.id}">${esc(row.name)}</button><button class="icon-button collection-delete" data-delete-collection="${row.id}" title="删除集合" aria-label="删除${esc(row.name)}">×</button></div>`).join("");
  const stats = Object.values(S.meta.stats);
  $("#storage-info").textContent = `${stats.reduce((n, v) => n + v.count, 0)} 份媒体 · 原始大小 ${size(stats.reduce((n, v) => n + v.size, 0))}`;
  renderDiskUsage(S.meta.disk_usage);
}

function renderDiskUsage(usage) {
  let label = '正在统计磁盘占用…';
  if (usage) {
    if (usage.bytes == null) label = '磁盘占用暂不可用';
    else {
      const amount = usage.bytes === 0 ? '0 B' : size(usage.bytes);
      label = usage.unknown
        ? `已统计占用 ${amount} · ${usage.unknown} 项${usage.scanning ? '待统计' : '未知'}`
        : `磁盘占用 ${amount}`;
    }
  }
  const node = $('#disk-usage');
  if (node.textContent !== label) node.textContent = label;
}

function options(rows, first = "不限") {
  return `<option value="">${first}</option>` + rows.map(r => `<option value="${r.id}">${esc(r.name)}</option>`).join("");
}

const filterOptions = new Map();

function updateFilterOptions(id, markup) {
  if (filterOptions.get(id) === markup) return;
  $('#' + id).innerHTML = markup;
  filterOptions.set(id, markup);
}

function syncFilters() {
  const searchInput = $("#search"), nextKeyword = S.spec.keyword || "";
  if (searchInput.value !== nextKeyword) searchInput.value = nextKeyword;
  const tags = S.meta.tags.map(t => `<option value="${t.id}">${esc(t.category_name ? `${t.category_name} / ${t.name}` : t.name)}</option>`).join("");
  updateFilterOptions("filter-tags", tags);
  updateFilterOptions("filter-exclude", tags);
  bindTagSearch($("#filter-tags"), S.meta.tags);
  bindTagSearch($("#filter-exclude"), S.meta.tags);
  updateFilterOptions("filter-author", options(S.meta.authors, "所有发布者"));
  updateFilterOptions("filter-platform", options(S.meta.platforms, "所有平台"));
  const fields = {
    "filter-mode": "tag_mode", "filter-author": "author_id",
    "filter-platform": "platform_id", "filter-orientation": "orientation",
    "filter-width": "min_width", "filter-height": "min_height",
    "filter-min-size": "min_size", "filter-max-size": "max_size",
    "filter-min-duration": "min_duration", "filter-max-duration": "max_duration"
  };
  for (const [id, key] of Object.entries(fields))
    $("#" + id).value = (S.spec[key] && key.endsWith("size") ? S.spec[key] / 1048576 : S.spec[key]) || (key === "tag_mode" ? "all" : "");
  for (const [id, key] of [["filter-tags", "tag_ids"], ["filter-exclude", "exclude_tag_ids"]]) {
    const select = $('#' + id), ids = new Set(S.spec[key] || []);
    if (select.selectedOptions.length === ids.size && [...select.selectedOptions].every(o => ids.has(Number(o.value)))) continue;
    for (const option of select.options) option.selected = ids.has(Number(option.value));
  }
  const newest = $('#sort option[value=newest]');
  const sortLabel = S.spec.keyword ? '精确优先 · 最近接收' : '最近接收';
  if (newest.textContent !== sortLabel) newest.textContent = sortLabel;
  $("#sort").value = S.sort;
  const count = Object.entries(S.spec).filter(([k, v]) => k !== "keyword" && k !== "media_type" && v && (!Array.isArray(v) || v.length)).length;
  $("#filter-count").textContent = count || "";
  $("#clear-filters").hidden = !Object.keys(S.spec).length && S.sort === 'newest';
  syncRoamGridActions();
  enhanceControls();
}

function syncRoamGridActions() {
  const browsing = S.route === 'browse';
  $('#roam-grid-actions').hidden = !browsing;
  for (const control of $$('[data-browse-only]')) control.hidden = !browsing;

}

function filterChanged() {
  clearTimeout(searchTimer);
  const input = $("#search");
  if (document.activeElement === input) S.searchFocus = {start: input.selectionStart, end: input.selectionEnd};
  const spec = {...S.spec, keyword: input.value.trim()};
  const fields = {
    "filter-mode": "tag_mode", "filter-author": "author_id",
    "filter-platform": "platform_id", "filter-orientation": "orientation",
    "filter-width": "min_width", "filter-height": "min_height",
    "filter-min-size": "min_size", "filter-max-size": "max_size",
    "filter-min-duration": "min_duration", "filter-max-duration": "max_duration"
  };
  for (const [id, key] of Object.entries(fields)) {
    let value = $("#" + id).value;
    if (!["tag_mode", "orientation"].includes(key)) value = value ? Number(value) * (key.endsWith("size") ? 1048576 : 1) : null;
    if (value !== null && value !== "" && value !== "all") spec[key] = value;
    else delete spec[key];
  }
  for (const [id, key] of [["filter-tags", "tag_ids"], ["filter-exclude", "exclude_tag_ids"]]) {
    const v = [...$("#" + id).selectedOptions].map(o => Number(o.value));
    if (v.length) spec[key] = v;
    else delete spec[key];
  }
  if (!spec.keyword) delete spec.keyword;
  navigate(S.route, spec);
}

async function leaveEditor(discard) {
  try {
    if (editor === importEditor) {
      importEditor.suspend();
      editor = ordinaryEditor;
    }
    else await editor.hide(discard);
    $('#editor-page').hidden = true;
    return true;
  }
  catch (error) {
    S.dirty = true;
    location.replace(lastHash);
    toast(error.message, true);
    return false;
  }
}

async function routePage() {
  if (!S.meta) return;
  if (S.route === 'settings') await settingsWrites;
  const requestedHash = location.hash;
  if (requestedHash !== lastHash) clearTimeout(searchTimer);
  if (sourceSearch.active && requestedHash !== lastHash &&
      (sourceSearch.dialogOpen || requestedHash.split('?')[0] !== '#source')) sourceSearch.close();
  if (requestedHash.startsWith('#tag-review') && !reviewSession) {
    location.replace('#manage');
    return;
  }
  const batchTagRoute = requestedHash.startsWith('#batch-ai?');
  if (batchTagRoute || requestedHash.startsWith('#edit?')) {
    const params = new URLSearchParams(requestedHash.split('?')[1]);
    if (reviewBusy() && !params.has('author') && !params.has('new-author')) {
      explain(lockReason);
      location.replace(lastHash.startsWith('#edit') || lastHash.startsWith('#batch-ai') ? '#manage' : lastHash || '#manage');
      return;
    }
    if (!batchTagRoute && params.get('tool') === 'ai-selection') {
      location.replace('#batch-ai?' + new URLSearchParams({ids: params.get('ids') || ''}));
      return;
    }
    if (editor.active && lastHash === location.hash) return;
    if (params.has('upload') && editor !== importEditor && editor.active) {
      toast('请先结束当前编辑，再返回导入。');
      location.replace(lastHash);
      return;
    }
    if (!await clean()) {
      location.replace(lastHash);
      return;
    }
    if (editor.active && !await leaveEditor(true)) return;
    leaveWorkshop();
    S.dirty = false;
    S.modalDirty = false;
    lastHash = location.hash;
    editor = batchTagRoute ? batchTagger : params.has('upload') ? importEditor : ordinaryEditor;
    if (!batchTagRoute) {
      $('#editor-page').replaceChildren(editor === importEditor ? importHost : ordinaryHost);
      $('#editor-page').hidden = false;
    }
    S.load++;
    gridRequests.cancel();
    roamHome.leave();
    reader.close(false);
    clearCardPreviews();
    closeDetail(false);
    closeModal(false);
    groupBrowser.close();
    authorBrowser.hide();
    showTagReview(false);
    $('#library-view').hidden = true;
    $('#roam-home').hidden = true;
    $('#other-view').hidden = true;
    $('#selection-bar').hidden = true;
    document.body.dataset.page = batchTagRoute ? 'batch-ai' : 'edit';
    document.body.classList.remove('browsing');
    $('#crumb').textContent = $('#page-title').textContent = batchTagRoute ? '批量 AI 打标' : '编辑';
    window.scrollTo(0, 0);
    try {
      await editor.open(params);
    } catch (error) {
      if (location.hash !== requestedHash) return;
      if (editor === importEditor && importEditor.active) importEditor.suspend();
      else await editor.hide(false);
      editor = ordinaryEditor;
      $('#editor-page').hidden = true;
      S.dirty = false;
      S.key = '';
      S.editorReturn = S.editorOrigin;
      location.replace(S.editorOrigin?.hash || '#library');
      toast(error.message, true);
    }
    return;
  }
  if (editor.active) {
    if (!await clean()) {
      location.replace(lastHash);
      return;
    }
    if (!S.editorReturn && requestedHash === S.editorOrigin?.hash) S.editorReturn = S.editorOrigin;
    if (!await leaveEditor(!S.editorSaved)) return;
    S.dirty = false;
    $('#editor-page').hidden = true;
    S.editorSaved = false;
    S.key = '';
  }
  if (editor === importEditor && !importEditor.active) {
    editor = ordinaryEditor;
    $('#editor-page').hidden = true;
  }
  if ((S.dirty || S.modalDirty) && !await clean()) {
    location.replace(lastHash);
    return;
  }
  S.dirty = false;
  S.modalDirty = false;
  lastHash = location.hash;
  const [route, query = ""] = (location.hash.slice(1) || "library").split("?");
  const params = new URLSearchParams(query);
  let spec = {};
  try {
    spec = JSON.parse(params.get("spec") || "{}");
    if (!spec || typeof spec !== "object" || Array.isArray(spec)) spec = {};
  } catch (error) {
    toast('筛选链接无效：' + error.message, true);
  }
  const themes = route === 'roam' && params.get('themes') === '1';
  const key = route + "|" + JSON.stringify(spec) + "|" + (params.get("page") || 0) + "|" + (params.get("sort") || "newest") + "|" + themes;
  const item = Number(params.get("item"));
  if (S.key === key) {
    // The user may return to the same text after aborting a still pending search.
    if (['library','browse'].includes(S.route) && S.gridQuery !== mediaQuery().toString())
      await loadMedia();
    if (!item) closeDetail(false);
    await restorePageState(item);
    return;
  }
  // Library and roaming share the same query. Reuse its current page while the
  // server validates it, so switching layouts can paint from cached thumbnails.
  const sharedPage = (route === 'browse' && S.route === 'library') || (route === 'library' && S.route === 'browse');
  roamHome.leave();
  reader.close(false);
  clearCardPreviews();
  closeDetail(false);
  closeModal(false);
  document.body.classList.remove("browsing");
  S.load++;
  gridRequests.cancel();
  S.route = Object.hasOwn(labels, route) ? route : "library";
  leaveWorkshop();
  pollTools = null;
  S.spec = spec;
  S.page = Math.max(0, parseInt(params.get("page")) || 0);
  S.sort = params.get("sort") || "newest";
  S.key = key;
  S.selected.clear();
  updateSelection();
  if (themes && !spec.mode) spec.mode = 'themes';
  $("#crumb").textContent = labels[S.route];
  $("#page-title").textContent = labels[S.route];
  const library = ["library", "browse"].includes(S.route), roaming = S.route === 'roam';
  $("#library-view").hidden = !library;
  $("#roam-home").hidden = !roaming;
  $("#other-view").hidden = library || roaming || route === 'tag-review';
  showTagReview(route === 'tag-review');
  if (S.route === 'browse') $("#page-title").textContent = '全部作品';

  document.body.dataset.page = S.route;
  if (S.route==='tools' || Object.hasOwn(tools,S.route)) window.scrollTo(0,0);
  if (S.route !== 'authors') authorBrowser.hide();
  renderNavigation();
  if (library) {
    syncFilters();
    await loadMedia(true, sharedPage);
  }
  else if (roaming) {
    await roamHome.render(S.spec, S.page, reader.position());
  }
  else if (route !== 'tag-review') await renderOther();
  // A quick resume can change the hash before the previous render finishes.
  // Only the destination page may open the reader.
  if (S.key !== key || location.hash !== requestedHash) return;
  if (library || roaming) await roamHome.resumePending();
  if (S.key !== key) return;
  if (S.searchFocus && library && [document.body, $("#search")].includes(document.activeElement)) {
    const input = $("#search");
    input.focus({preventScroll: true});
    input.setSelectionRange(S.searchFocus.start, S.searchFocus.end);
  }
  S.searchFocus = null;
  await restorePageState(item);
}

async function restorePageState(item) {
  const saved = S.editorReturn || S.authorReturn || S.toolReturn;
  S.toolReturn = null;
  S.editorReturn = null;
  S.authorReturn = null;
  if (saved?.group)
    await groupBrowser.open(await api("/api/detail?id=" + saved.group), {resume: true});
  if (item) await openDetail(item);
  else if (saved?.detail) await openDetail(saved.detail,true);
  if (saved) {
    S.selected = new Set(saved.selected);
    updateSelection();
    requestAnimationFrame(() => window.scrollTo(0, saved.scroll));
  }
}

function searchMatchMarkup(hit) {
  if (!hit) return "";
  const source = hit.member ? `组内：${hit.member} · ` : hit.member === "" ? "组内作品 · " : "";
  return `<div class="card-search-match"><span class="search-match-source">${esc(source + matchLabels[hit.field])}</span><span>${esc(hit.before)}<mark>${esc(hit.match)}</mark>${esc(hit.after)}</span></div>`;
}

function card(row) {
  const mid = row.id, kind = row.media_type;
  const accessibleName = esc(title(row) || `作品 ${mid}`);
  const group = row.group;
  const roaming = S.route === "browse";
  const montage = group?.previews.length ? `<span class="group-montage" data-count="${group.previews.length}">${group.previews.map(id => `<span><img src="/thumb/${id}" loading="lazy" fetchpriority="low" decoding="async" alt=""></span>`).join("")}</span>` : "";
  const groupCount = group && !roaming ? `<span class="group-count">${group.member_count} 项</span>` : "";
  const preview = `/thumb/${mid}`;
  const poster = roaming && ['image', 'video'].includes(kind);
  const dimensions = roaming && row.width > 0 && row.height > 0 ? `width="${Number(row.width)}" height="${Number(row.height)}"` : '';
  const previewButton = `<button class="card-preview" data-open="${mid}" aria-label="查看${accessibleName}">` +
    `<span class="placeholder">${icon(kind)}</span>` +
    `${group ? montage + groupCount : !row.missing ? `<img src="${preview}" ${dimensions} ${poster ? `data-roam-poster="${mid}"` : ''} loading="lazy" fetchpriority="low" decoding="async" alt="">` : ''}` +
    `<span class="card-type">${icon(kind)}${types[kind] || "文件"}${kind === 'audio' && row.duration ? ' · ' + time(row.duration) : ''}</span>` +
    `${row.missing ? '<span class="card-missing">文件待检索</span>' : ''}</button>`;
  return `<article class="media-card ${S.selected.has(mid) ? 'selected' : ''}" data-id="${mid}">` +
    `<input class="card-check" type="checkbox" data-select="${mid}" aria-label="选择${accessibleName}" ${S.selected.has(mid) ? 'checked' : ''}>` +
    `<button class="icon-button card-favorite ${row.favorite ? 'on' : ''}" data-favorite="${mid}" aria-label="${row.favorite ? '取消收藏' : '收藏'}${accessibleName}" aria-pressed="${!!row.favorite}">${icon('favorite')}</button>` +
    `${roaming ? `<div class="roam-preview-box">${previewButton}</div>` : previewButton}` +
    `<div class="card-info">` +
    `<button class="card-name" data-open="${mid}" aria-label="查看${accessibleName}" title="${esc(title(row))}">${esc(title(row))}</button>` +
    `<div class="card-meta">` +
    `<span class="card-author">${esc((row.authors || []).map(a => a.name).join("、") || "未标记发布者")}</span>` +
    `<span>${group ? size(group.total_size) : row.width ? `${row.width} × ${row.height}` : size(row.file_size)}</span></div>` +
    `${searchMatchMarkup(row.search_match)}</div></article>`;
}

const gridRequests = gridSpeed(api, androidPage);
let stopCardPreviews = null;

function clearCardPreviews() {
  stopCardPreviews?.();
  stopCardPreviews = null;
}

function renderCards(grid, markup) {
  clearCardPreviews();
  const stopImages = gridRequests.mount(grid, markup, S.route === 'library');
  stopCardPreviews = stopImages;
  if (S.route === 'browse') {
    const stopPosters = upgradeRoamingPosters(grid, reportRoamFailure);
    const stopPlayback = observeRoaming(grid, {
      api, title, icon, fail: error => toast(error.message, true), prefs: S.meta.settings,
      findRow: id => S.items.find(row => row.id === id)
    });
    stopCardPreviews = () => {
      stopPosters();
      stopPlayback();
      stopImages();
    };
  }
}

function gridMarkup() {
  if (S.items.length) return S.items.map(card).join("");
  const filtered = Object.keys(S.spec).length;
  if (filtered) {
    const shorter = reducedQuery(S.spec.keyword);
    const only = S.spec.keyword && Object.keys(S.spec).some(k => k !== 'keyword');
    return empty("search", "没有匹配结果", "试试减少关键词，或去掉类型、标签等筛选条件。",
      (shorter ? button("去掉最后一个词", "less-words") : "") +
      (only ? button("只保留关键词", "only-words") : "") + button("清除筛选", "clear-filters"));
  }
  return empty("image", "媒体库为空", androidPage ? "导入图片、动图、视频或音频。" : "将图片、动图、视频或音频拖到这里，或选择文件和文件夹。", button(icon("add") + "导入媒体", "import"));
}

function mediaQuery() {
  return new URLSearchParams({spec: JSON.stringify(S.spec), offset: S.page * 60, sort: S.sort});
}

async function loadMedia(preserve = true, sharedPage = false, validateOnly = false) {
  const load = ++S.load;
  const signal = gridRequests.start(S.meta);
  const scroll = window.scrollY;
  const grid = $("#media-grid");
  grid.setAttribute("aria-busy", "true");
  if (!preserve || !S.items.length) {
    clearCardPreviews();
    grid.innerHTML = Array.from({length: 8}, () => '<div class="skeleton"></div>').join("");
  }
  try {
    const query = mediaQuery();
    grid.className = "media-grid" + (S.view === "list" ? " list" : S.route === "browse" ? " roam" : "");
    const queryKey = query.toString();
    let painted;
    if ((sharedPage || validateOnly) && S.gridQuery === queryKey && S.items.length) {
      painted = gridMarkup();
      if (sharedPage) {
        document.body.classList.toggle('browsing', S.route === 'browse');
        renderCards(grid, painted);
        grid.removeAttribute('aria-busy');
      }
    }
    const data = await api("/api/media?" + query, undefined, {signal});
    if (signal.aborted || load !== S.load || !['library', 'browse'].includes(document.body.dataset.page)) return;
    S.gridQuery = queryKey;
    S.items = data.items;
    S.total = data.total;
    S.selected = new Set([...S.selected].filter(id => S.items.some(r => r.id === id)));
    if (S.page > 0 && !data.items.length && data.total) {
      navigate(S.route, S.spec, Math.ceil(data.total / 60) - 1);
      return;
    }
    const stats = S.meta.stats;
    $("#type-tabs").innerHTML = [["", "全部"], ...Object.entries(types)].map(([key, label]) => `<button class="type-tab ${(S.spec.media_type || '') === key ? 'active' : ''}" data-type="${key}" aria-pressed="${(S.spec.media_type || '') === key}">${label}<small>${key ? (stats[key]?.count || 0) : Object.values(stats).reduce((a, v) => a + v.count, 0)}</small></button>`).join("");
    const special = {favorites: "我的收藏", recent: "最近接收", untagged: "尚未分类", unauthored: "未标记发布者", missing: "文件待检索"};
    if (special[S.spec.collection]) $("#page-title").textContent = special[S.spec.collection];
    $("#result-count").textContent = `共 ${S.total.toLocaleString()} 项${S.total > 60 ? ` · 第 ${S.page * 60 + 1}–${S.page * 60 + S.items.length} 项` : ""}`;
    document.body.classList.toggle('browsing', S.route === 'browse');
    const markup = gridMarkup();
    if (markup !== painted) renderCards(grid, markup);
    $("#pagination").innerHTML = pagination(S.page, Math.ceil(S.total / 60), 'data-action="media-page"', '媒体');
    const author = S.meta.authors.find(a => a.id === S.spec.author_id);
    $("#author-profile").hidden = !author;
    if (author)
      $("#author-profile").innerHTML = `<div class="author-profile"><div class="avatar">${esc(author.name[0])}</div><div><h3>${esc(author.name)}</h3><p>${esc(author.introduction || "还没有发布者介绍")}</p>${button("编辑资料", "edit-author", `data-id="${author.id}"`)}</div></div>`;
    updateSelection();
    if (preserve) window.scrollTo(0, scroll);
    if (S.route === "library" && (S.page + 1) * 60 < S.total) gridRequests.preload(query, (S.page + 1) * 60);
  } catch (error) {
    if (signal.aborted) return;
    if (load === S.load) {
      clearCardPreviews();
      grid.innerHTML = empty("library", "暂时无法载入", error.message, button("重新加载", "refresh"));
      $("#result-count").textContent = "载入失败";
      toast(error.message, true);
    }
  }
  finally {
    if (load === S.load) grid.removeAttribute("aria-busy");
  }
}

function updateSelection() {
  const count = S.selected.size;
  $("#selection-bar").hidden = !count;
  $("#selection-count").textContent = `已选 ${count} 项`;
  if (androidPage) {
    const compare = $('#phone-compare');
    const pictures = S.items.filter(row => S.selected.has(row.id) && row.media_type==='image' && !row.missing);
    compare.hidden = count!==2 || pictures.length!==2;
  }
  $("#select-all").checked = !!S.items.length && count === S.items.length;
  $("#select-all").indeterminate = !!count && count < S.items.length;
  $("#group-selected").disabled = $("#add-to-group").disabled = S.items.some(r => S.selected.has(r.id) && r.media_type === "group");
  for (const card of $$(".media-card", $("#media-grid"))) {
    const selected = S.selected.has(Number(card.dataset.id));
    card.classList.toggle("selected", selected);
    $(".card-check", card).checked = selected;
  }
}

function select(id, shift = false) {
  if (shift && S.lastSelected) {
    const a = S.items.findIndex(r => r.id === S.lastSelected), b = S.items.findIndex(r => r.id === id);
    for (const row of S.items.slice(Math.min(a, b), Math.max(a, b) + 1)) S.selected.add(row.id);
  } else if (S.selected.has(id)) S.selected.delete(id);
  else S.selected.add(id);
  S.lastSelected = id;
  updateSelection();
}

async function refreshed(message = "已保存") {
  S.meta = await api("/api/bootstrap");
  renderNavigation();

  if (["library", "browse"].includes(S.route)) {
    syncFilters();
    await loadMedia();
  }
  else if (S.route === 'roam') {
    if (!reader.active) await roamHome.render(S.spec, S.page, reader.position());
  }
  else if (workshop) await workshop.refresh();
  else await renderOther();
  if (message) toast(message);
}

function openItem(id) {
  return navigate(S.route, S.spec, S.page, id);
}

function adjacentDetailId(direction) {
  const ids = groupBrowser.id ? groupBrowser.visibleMemberIds : S.route === 'duplicates'
    ? $$('.check-preview[data-open]').map(el => Number(el.dataset.open))
    : workshop ? $$('.work-results [data-open]').map(el => Number(el.dataset.open)) : S.items.map(row => row.id);
  const index = ids.indexOf(S.detail?.id);
  return index >= 0 ? ids[index + direction] : undefined;
}

let detailRequest = 0;

async function closeDetail(guard = true) {
  if (guard && !await clean()) return false;
  detailRequest++;
  if ($('#lightbox').open) $('#lightbox').close();
  closeControls();
  groupBrowser.close();
  $("#detail").close();
  $("#detail-content").innerHTML = "";
  S.detail = null;
  S.dirty = false;
  return true;
}

function detailPreviewMarkup(row, id) {
  if (row.missing) {
    return `<div class="empty-state"><h3>文件不在原位置</h3>${button("重新检索路径", "scan")}</div>`;
  }
  const media = previewMarkup(row, `/media/${id}`, esc(title(row)));
  if (media) return media;
  if (row.media_type === "group") {
    return `<div class="empty-state"><span class="empty-symbol">${icon("group")}</span>` +
      `<h3>${row.member_count} 个组成员</h3></div>`;
  }
  return `<div class="empty-state">${icon("other")}</div>`;
}

function detailHeader(id) {
  return `<div class="detail-header"><span>媒体详情</span><div class="detail-navigation">` +
    `<button type="button" class="button subtle" data-action="find-source" data-id="${id}">${icon('source')}找来源</button>` +
    `<button class="icon-button" data-action="detail-prev" data-page-step="-1" aria-label="上一项">←</button>` +
    `<button class="icon-button" data-action="detail-next" data-page-step="1" aria-label="下一项">→</button>` +
    `<button class="icon-button" data-action="detail-close" aria-label="关闭详情">×</button></div></div>`;
}

function phoneShare(row) {
  return api('/phone/share', {id:row.id, ...(row.media_type==='group' ? {members:row.member_count} : {})});
}

function detailActions(row, id, lossy, revealFolder) {
  const share = androidPage && !row.missing && (row.media_type !== 'group' || row.member_count)
    ? button(row.media_type === 'group' ? '分享整组 ZIP' : '分享', 'phone-share') : '';
  const common = `<button class="button" data-favorite="${id}">${row.favorite ? '★ 已收藏' : '☆ 收藏'}</button>` +
    button("编辑媒体", "edit-detail") + share;
  const actions = row.media_type === "group"
    ? revealFolder + button("重命名组", "rename-group")
    : `<a class="button" href="/media/${id}?download=1">${lossy ? "下载已压缩文件" : "下载原文件"}</a>` +
      revealFolder + button("重命名", "rename") + button("设置封面", "cover");
  return `<div class="detail-actions detail-main-actions">${common}${actions}</div>`;
}

function detailAnnotations(row) {
  return `<h3>发布者</h3>${row.authors.map(a => `<button class="tag-chip" data-author="${a.id}">${esc(a.name)}</button>`).join("") || '<p class="hint">尚未标记发布者</p>'}` +
    `<h3>标签</h3>${row.tags.map(t => `<button class="tag-chip" data-tag="${t.id}">${tagMark(t, esc)}${esc(t.name)}${t.auto ? ' · 继承' : ''}</button>`).join("") || '<p class="hint">尚未标记标签。</p>'}` +
    `<h3>作品简介</h3><p class="description-text">${esc(row.description || "暂无简介")}</p>` +
    `<h3>来源链接</h3>${linkList(row.links, esc) || '<p class="hint">暂无链接</p>'}`;
}

const libraryTime = value => value?.slice(0, 19).replace('T', ' ') || '—';

function detailMetadata(row, lossy) {
  const received = row.group
    ? '导入时成组，按成员中最晚的接收时间排列。手动建组显示建组时间。'
    : '文件完整进入待导入区的时间。隔几天再确认，仍按收到的时间排列。';
  return `<dl class="detail-meta">` +
    `<div><dt>分辨率</dt><dd>${row.width ? `${row.width} × ${row.height}` : '—'}</dd></div>` +
    `<div><dt>${row.group ? '成员文件总大小' : lossy ? '原始文件大小' : '文件大小'}</dt><dd>${size(row.group ? row.group.total_size : row.file_size)}</dd></div>` +
    (lossy ? `<div><dt>压缩后大小</dt><dd>${size(row.lossy_size)}</dd></div>` : '') +
    `<div><dt>上传时间</dt><dd>${esc(publishedText(row.published_at))}</dd></div>` +
    `<div><dt>接收时间${hint('接收时间', 'receiptTime', received + '旧版已入库的作品保留原导入时间。')}</dt><dd>${esc(libraryTime(row.imported_at))}</dd></div>` +
    `<div><dt>时长</dt><dd>${time(row.duration)}</dd></div>` +
    `<div><dt>原始名称</dt><dd>${esc(row.original_name)}</dd></div>` +
    `<div><dt>文件状态</dt><dd>${row.missing ? '等待重新定位' : lossy ? (row.converted_ext === '.webp' ? '已无损转换为 WebP' : '已进行有损压缩') : '已记录'}</dd></div></dl>`;
}

function conversionControls(row) {
  if (row.media_type === "group") return '<p class="hint">组成员和阅读方式在组浏览页中管理。</p>';
  if (!row.formats.length) return '';
  const kind = playbackKind(row);
  const audioFormats = kind === 'video' ? ['mp3', 'wav', 'flac'] : [];
  const formats = [...new Set([...row.formats, ...audioFormats])];
  const options = formats.map(format => `<option>${esc(format)}</option>`).join('');
  let note = '';
  if (row.media_type === 'animation' && kind === 'image') {
    note = '<p class="hint">转换为静态图片格式时，仅导出第一帧。</p>';
  } else if (kind !== 'image') {
    note = '<p class="hint">浏览器不支持此格式时，可下载文件或转换格式。</p>';
  }
  return `<div class="section-heading"><h3>${kind === 'video' ? "转换 / 提取音频" : "格式转换"}</h3></div>` +
    `<div class="detail-actions"><select id="convert-format" aria-label="转换格式">${options}</select>` +
    `${button("转换并下载", "convert")}</div>${note}`;
}

async function openDetail(id, forceInfo = false) {
  const request = ++detailRequest;
  if (S.detail?.id === id && !forceInfo) return;
  const row = await api("/api/detail?id=" + id);
  if (request !== detailRequest) return;
  S.detail = row;
  if (!row.missing) rememberView(S.meta.library_id,row.id);
  const point=reading.take(row.id);
  if (row.media_type === "group" && !forceInfo) {
    $("#detail").close();
    $("#detail-content").innerHTML = "";
    S.dirty = false;
    await groupBrowser.open(row,{point});
    return;
  }
  const preview = detailPreviewMarkup(row, id);
  const lossy = row.lossy_size > 0 && !row.lossy_pending;
  const revealFolder = androidPage ? button("离线保存", "phone-save") : button("打开所在文件夹", "reveal-file");
  $("#detail-content").innerHTML =
    detailHeader(id) +
    `<div class="detail-preview">${preview}</div>` +
    `<div class="detail-body"><h2>${esc(title(row))}</h2>` +
    detailActions(row, id, lossy, revealFolder) +
    '<div class="detail-actions detail-explore">' + (!row.missing ? button('用工具处理','detail-tools') : '') + button('找相似作品','discover-related') + hint('找相似作品','discovery','用当前作品的标签、发布者和已登记的图片指纹在库内查找。') + '</div>' +
    (row.versions?.length?'<div class="detail-explore">同一作品 · '+row.versions.map((mid,i)=>
      '<button type="button" class="button" '+(mid===row.id?'disabled':'data-open="'+mid+'"')+'>'+(i?'版本 '+(i+1):'主版本')+'</button>').join('')+'</div>':'')+
    (row.media_type==='image'&&!row.missing?'<div class="detail-explore">'+button('按画面找图','visual-related')+hint('按画面找图','workvisual','按色调、构图、风格和标签找近似画面。')+'</div>':'')+
    '<div class="detail-explore">'+button(row.history?.later?'移出稍后整理':'稍后整理','later-detail')+button('放到灵感板','board-detail')+hint('稍后整理','organize','保存到电脑的整理清单，可在工具的整理中心继续处理。')+'</div>'+
    (row.media_type!=='group'&&!row.missing?'<div class="detail-explore">'+button('保存接续位置','save-reading')+hint('保存接续位置','sharedReading','将当前作品和播放位置保存到电脑，已配对设备可在漫游首页继续。')+'</div>':'')+
    (row.media_type==='video'&&!row.missing?'<section data-video-marks></section>':'')+
    historyMarkup(row,esc,hint)+
    detailAnnotations(row) +
    detailMetadata(row, lossy) +
    `<label class="field">显示别名<input id="detail-alias" value="${esc(row.alias || '')}" placeholder="填写显示别名" maxlength="300"></label>` +
    `<label class="field">备注<textarea id="detail-notes" placeholder="填写备注">${esc(row.notes || '')}</textarea></label>` +
    conversionControls(row) +
    `</div><div class="detail-bottom">` +
    `${button("移除", "remove-detail", 'class="danger-text"')}` +
    `${button("保存备注与别名", "save-detail")}</div>`;
  if (row.media_type === 'group')
    $("#detail-content .detail-actions").insertAdjacentHTML(
      'beforebegin',
      `<p class="disk-folder"><strong>库内文件夹</strong>　${row.disk_folder ? esc(row.disk_folder) : '等待路径检索整理'}</p>`
    );
  const detailPreview = $("#detail-content .detail-preview");
  const playback=detailPreview.querySelector('video,audio');
  if(point?.seconds)seekTo(playback,point.seconds);
  reading.follow(row,playback);
  if(row.media_type==='video'&&!row.missing)videoMarks($('[data-video-marks]'),row,playback,{api,modal,closeModal,esc,hint,toast});
  if (S.route === 'browse' || reader.active) {
    const player = detailPreview.querySelector('audio,video');
    if (player) player.loop = S.meta.settings.roam_media_loop;
  } else {
    addPlaybackOptions(detailPreview, error => toast(error.message, true));
  }
  for (const control of $$('.detail-header [data-page-step]')) {
    control.hidden = reader.active;
    control.disabled = !adjacentDetailId(Number(control.dataset.pageStep));
  }
  if (!$("#detail").open) $("#detail").showModal();
  $("#detail-alias").oninput = $("#detail-notes").oninput = () => S.dirty = true;
}

async function closeModal(guard = true) {
  if (guard && editor.busy) return false;
  if (guard && S.modalDirty && !await askConfirmation('还有未保存的修改，确定放弃吗？', '放弃修改', '未保存的修改')) return false;
  closeControls();
  $("#modal").close();
  S.modalDirty = false;
  if (modalCleanup) {
    modalCleanup();
    modalCleanup = null;
  }
  return true;
}

function modal(heading, body, onSave, submit = "保存", cleanup = null, explanation = null) {
  if (editor.busy || ($('#modal').open && S.modalDirty)) return false;
  closeModal(false);
  $("#modal-title").textContent = heading;
  if (explanation)
    $("#modal-title").insertAdjacentHTML("beforeend", hint(heading, explanation.topic, explanation.text));
  $("#modal-body").innerHTML = body;
  $("#modal-error").textContent = "";
  $("#modal-submit").textContent = submit;
  $("#modal-submit").hidden = !onSave;
  $("#modal-submit").disabled = false;
  $("#modal-cancel").textContent = "取消";
  modalSave = onSave;
  modalCleanup = cleanup;
  $("#modal").showModal();
  return true;
}

async function batchEdit(mids) {
  if (mids.length) openEditor({ids: mids.join(',')});
}

function openEditor(values, confirmed = false) {
  return openDraftPage('edit', values, confirmed);
}

async function openDraftPage(page, values, confirmed = false) {
  if (reviewBusy() && !values.author && !values['new-author']) {
    explain(lockReason);
    return false;
  }
  if (!confirmed && !await clean()) return;
  if (!editor.active || !S.editorOrigin) S.editorOrigin = pageState();
  sessionStorage.setItem('mfm-editor-origin', JSON.stringify(S.editorOrigin));
  S.dirty = false;
  S.modalDirty = false;
  location.hash = '#' + page + '?' + new URLSearchParams(values);
  return true;
}

function editorOrigin(tagMap = {}, authorMap = {}) {
  const origin = S.editorOrigin || JSON.parse(sessionStorage.getItem('mfm-editor-origin') || 'null') || {hash: '#library', scroll: 0, selected: []};
  if (Object.keys(tagMap).length || Object.keys(authorMap).length) {
    const [route, query = ''] = origin.hash.split('?'), params = new URLSearchParams(query);
    let spec = {};
    try {
      const value = JSON.parse(params.get('spec') || '{}');
      if (value && typeof value === 'object' && !Array.isArray(value)) spec = value;
    } catch {}
    for (const field of ['tag_ids', 'exclude_tag_ids'])
      if (Array.isArray(spec[field]))
        spec[field] = [...new Set(spec[field].map(id => Object.hasOwn(tagMap, id) ? tagMap[id] : id).filter(id => id != null))];
    if (Object.hasOwn(authorMap, spec.author_id)) spec.author_id = authorMap[spec.author_id];
    if (params.has('spec')) params.set('spec', JSON.stringify(spec));
    origin.hash = route + (params.size ? '?' + params : '');
  }
  return origin;
}

async function finishEditor(saved, tagMap = {}, authorMap = {}, saveMessage = '') {
  if (!saved && (S.dirty || S.modalDirty) && !await clean()) return;
  S.dirty = false;
  S.modalDirty = false;
  S.editorSaved = saved && editor.active;
  if (!editor.active) S.key = '';
  const origin = editorOrigin(tagMap, authorMap);
  S.editorReturn = origin;
  if (saved) {
    try {
      S.meta = await api('/api/bootstrap');
      toast(saveMessage || '已保存');
    }
    catch (error) {
      toast('已保存，刷新媒体库失败：' + error.message, true);
    }
  }
  location.hash = /^#(?:edit|batch-ai)\?/.test(origin.hash) ? '#library' : origin.hash;
}

async function favorite(mid) {
  const row = (reader.active && S.detail?.id === mid ? S.detail : S.items.find(r => r.id === mid)) || S.detail || await api("/api/detail?id=" + mid);
  const value = !row.favorite;
  await api('/api/annotations', {ids: [mid], favorite: value});
  if (reader.active) reader.syncFavorite(mid, value);
  if (S.detail?.id === mid) {
    S.detail = null;
    await openDetail(mid);
  }
  await refreshed(value ? '已加入收藏' : '已取消收藏');
}

function groupSelected() {
  const mids = [...S.selected];
  modal(
    "新建组",
    `<p class="hint">已选择 ${mids.length} 项。成员按当前选择顺序排列，现有标记会保留；已在其他组中的成员将移动到新组。</p><label class="field">组名称<input id="group-name" required maxlength="300" placeholder="给这组收藏起个名字"></label>`,
    async () => {
      const result = await api("/api/group", {name: $("#group-name").value, ids: mids});
      S.modalDirty = false;
      closeModal(false);
      S.selected.clear();
      await refreshed("已创建组");
      openItem(result.id);
    },
    "创建组"
  );
}

async function addSelectedToGroup() {
  let selected = null, request = 0, timer;
  const mids = [...S.selected];
  modal(
    `将 ${mids.length} 项加入组`,
    '<div data-ui-filter><input id="group-search" type="search" placeholder="输入组名称查找" aria-label="查找目标组"></div><div id="group-results" class="group-picker-results"></div>',
    async () => {
      if (!selected) throw new Error("请选择目标组");
      await api('/api/group/add', {id: selected, ids: mids});
      S.modalDirty = false;
      closeModal(false);
      S.selected.clear();
      await refreshed('已加入组');
    },
    '加入组'
  );

  async function results() {
    const revision = ++request;
    const data = await api('/api/groups?' + new URLSearchParams({keyword: $('#group-search').value}));
    if (revision !== request || !$('#group-results')) return;
    $('#group-results').innerHTML = data.items.map(row => `<label><input type="radio" name="target-group" value="${row.id}">${esc(title(row))}<span class="muted">${row.group.member_count} 项</span></label>`).join('') || '<p class="hint">没有匹配的组，请先新建组。</p>';
  }

  $('#group-search').oninput = () => {
    clearTimeout(timer);
    timer = setTimeout(() => results().catch(e => toast(e.message, true)), 200);
  };
  $('#group-results').onchange = event => {
    selected = Number(event.target.value);
    S.modalDirty = true;
  };
  await results();
}

async function remove(mids, {names = [], wholeGroup = false, peers = []} = {}) {
  if (!mids.length) return;
  let warnings=[];
  if(!peers.length&&S.detail?.versions?.length&&mids.includes(S.detail.id))peers=[S.detail.versions];
  try{warnings=await removalNotes(api,mids,peers);}catch(error){toast(error.message,true);return;}
  const selected = new Set(mids);
  const includesGroup = [S.detail, ...S.items].some(row => row?.media_type === 'group' && selected.has(row.id));
  const trash = includesGroup ? '' : '<option value="trash">媒体文件送入系统回收站</option>';
  const hint = includesGroup ? '所选项包含组。移除组会释放成员，组内的媒体文件会保留。'
    : '送入回收站后，可在系统回收站还原文件。工具会检查回到原位置的文件，并恢复媒体记录。';
  modal(
    '移除所选媒体',
    `<p class="hint">将移除 ${mids.length} 项记录，并保存可恢复的标记与关系。</p>
    ${wholeGroup ? '<p class="check-warning">有一组图片已全部选中，移除后这组将没有保留项。请核对选择。</p>' : ''}
    ${warnings.length ? '<p class="check-warning">本页同组保留项中未见以下资料，请先核对。移除不会自动转移资料。</p><ul class="check-remove-list">'+warnings.map(w=>'<li>'+esc(w)+'</li>').join('')+'</ul>':''}
    ${names.length ? '<ul class="check-remove-list">' + names.map(name=>`<li>${esc(name)}</li>`).join('') + '</ul>' : ''}
    <label class="field">处理方式<select id="remove-mode">${trash}<option value="record">仅移除记录，保留媒体文件</option></select></label>
    <p class="hint">${hint}</p>`,
    async () => {
      try {
        await api('/api/remove', {ids: mids, trash: $('#remove-mode').value === 'trash'});
      } catch (error) {
        // A recycle-bin operation can fail after earlier items were archived.
        if (names.length && S.route === 'duplicates') {
          S.modalDirty = false;
          closeModal(false);
          await refreshed('');
          toast('未全部移除，请核对剩余图片。' + error.message, true);
          return;
        }
        throw error;
      }
      S.modalDirty = false;
      closeModal(false);
      closeDetail(false);
      navigate(S.route, S.spec, S.page);
      S.selected.clear();
      await refreshed('已移除，恢复信息已保留');
    },
    '确认移除'
  );
}

function importDialog() {
  if (reviewBusy()) {
    explain(lockReason);
    return;
  }
  if (androidPage) {
    modal("导入媒体", '<p class="hint">所选文件先暂存在手机。可以确认导入，也可以传到电脑待导入。成功后只清理应用暂存。</p>' +
      '<div class="import-choices"><button type="button" class="import-choice" data-action="phone-album">'+icon('image')+'系统相册<small>照片和视频</small></button>' +
      '<button type="button" class="import-choice" data-action="phone-files">'+icon('group')+'本机文件<small>图片、动图、音频和视频</small></button></div>' +
      '<p><button class="button" type="button" data-action="phone-inbox">获取作品链接 · 接手电脑待导入</button></p>', null);
    return;
  }
  modal(
    "导入媒体",
    `<p class="hint">文件会复制到本地媒体库，通过内容指纹避免重复。浏览器会保留源文件。</p><div class="import-choices"><button type="button" class="import-choice" data-action="pick-files">${icon("image")}选择媒体文件<small>图片 · 动图 · 视频 · 音频</small></button><button type="button" class="import-choice" data-action="pick-folder">${icon("group")}选择整个文件夹<small>保留目录名称用于识别标记</small></button></div><p class="hint">也可以将文件直接拖入页面。导入前可检查、修改文件夹中的发布者、平台和标签。</p>`,
    null
  );
}

let incomingFiles = Promise.resolve();

function upload(files, config = false, fromTool=null) {
  const batch = Array.from(files);
  const receive = incomingFiles.then(() => receiveFiles(batch, config, fromTool));
  incomingFiles = receive.catch(() => {});
  return receive;
}

async function receiveFiles(files, config, fromTool) {
  if (reviewBusy()) {
    explain(lockReason);
    return;
  }
  if (!files.length) return;
  if (editor.busy || document.querySelector('#action-confirm')) throw new Error('请等待当前操作完成后再选择文件。');
  if ((config || !editor.active || S.modalDirty) && !await clean()) return;
  S.modalDirty = false;
  let uid;
  const controller = new AbortController();
  const {signal} = controller;
  const discard = () => api('/api/upload/discard', {upload_id: uid}).catch(e => toast(e.message, true));
  modal(
    "正在接收文件",
    '<p class="hint">文件正在复制到临时区，尚未写入媒体库。</p><p id="upload-name"></p><progress id="upload-progress" max="100" value="0"></progress>',
    null,
    "",
    () => {
      controller.abort();
      if (uid) discard();
    }
  );
  try {
    // Always receive the batch ID so cancellation during startup can release it.
    uid = (await api('/api/upload/start', fromTool?{from_tool:fromTool}:{})).upload_id;
    if (signal.aborted) {
      await discard();
      return;
    }
    for (let index = 0; index < files.length; index++) {
      const file = files[index];
      $("#upload-name").textContent = `${index + 1} / ${files.length} · ${file.name}`;
      const response = await fetch('/api/upload/file?' + new URLSearchParams({id: uid, name: file.webkitRelativePath || file.name}), {
        method: 'POST',
        headers: {'X-Library-Token': S.meta.token, 'Content-Type': 'application/octet-stream'},
        body: file, signal
      });
      if (signal.aborted) return;
      if (!response.ok) await readResponse(response);
      $("#upload-progress").value = (index + 1) * 100 / files.length;
    }
    const preview = await api(config ? '/api/config/inspect' : '/api/upload/preview', {upload_id: uid, queue: !config}, {signal});
    if (signal.aborted) return;
    if (config) {
      modalCleanup = null;
      modal(
        "检查并恢复配置",
        `<p class="hint">当前库共 ${Object.values(S.meta.stats).reduce((n, v) => n + v.count, 0)} 条媒体记录。覆盖恢复会先备份数据库、设置与缩略图。配置包不包含原媒体。</p><pre class="config-info">${esc(JSON.stringify(preview, null, 2))}</pre><label class="field">恢复方式<select id="config-mode"><option value="merge">合并到当前媒体库</option><option value="replace">覆盖当前媒体库（自动备份）</option></select></label>`,
        async () => {
          const mode = $("#config-mode").value;
          if (mode === 'replace' && !await askConfirmation("确认用此配置包覆盖当前媒体库？系统将先备份当前库、设置和缩略图。")) return;
          await api("/api/config/import", {upload_id: uid, mode});
          modalCleanup = null;
          S.modalDirty = false;
          closeModal(false);
          navigate("tasks");
          await pollTasks();
        },
        "开始恢复",
        () => api("/api/upload/discard", {upload_id: uid}).catch(e => toast(e.message, true))
      );
      return;
    }
    if (!preview.total) throw new Error('没有可导入的媒体');
    modalCleanup = null;
    S.modalDirty = false;
    closeModal(false);
    if (importEditor.active) importEditor.add([{id: uid, name: files[0].name}]);
    else if (editor.active) toast('已暂存，结束当前编辑后处理导入。');
    else if (await openEditor({upload: uid}, true)) await routePage();
  } catch (error) {
    if (!signal.aborted) {
      modalCleanup = null;
      closeModal(false);
      if (uid) await discard();
      toast(error.message, true);
    }
  }
}

async function renderOther() {
  const view = $('#other-view');
  if (S.route === 'tools' || S.route === 'duplicates') {
    const render = S.route === 'tools' ? renderTools : renderDuplicates;
    pollTools = render(view, {spec:S.spec, page:S.page, api, hint, icon, esc, size,
      androidPage, navigate, remove, pollTasks, toast, prefs:S.meta.settings});
    await pollTools(S.tasks);
  } else if (Object.hasOwn(catalog,S.route)) {
    document.body.dataset.workshop = '';
    workshop = renderWorkshop(view, S.route, {api, hint, icon, esc, size, navigate, toast, pollTasks, upload, androidPage, openEditor, spec:S.spec, toolFlow, read:(source,trigger)=>reader.open(source,trigger), meta:S.meta});
    pollTools = workshop.poll;
    await pollTools(S.tasks);
  } else if (S.route === 'board') {
    await renderBoard(view,{api,esc,hint,toast,spec:S.spec,dirty:v=>{S.dirty=v;},navigate,clean});
  } else if (S.route === 'organize') {
    await organize(view,{api,esc,hint,toast,openEditor,navigate,spec:S.spec,page:S.page,meta:S.meta});
  } else if (S.route === 'source') {
    sourceSearch.page(view);
  } else if (S.route === 'authors') {
    await authorBrowser.render({spec: S.spec, page: S.page});
  } else if (S.route === 'manage') {
    tagManager.render();
  } else if (S.route === 'tasks') renderTasks();
  else if (S.route === 'archives') {
    const page = S.archivePage;
    const data = await api('/api/archives?offset=' + page * 60);
    if (S.route !== 'archives' || S.archivePage !== page) return;
    const pages = Math.ceil(data.total / 60);
    if (page > Math.max(0, pages - 1)) {
      S.archivePage = Math.max(0, pages - 1);
      return renderOther();
    }
    view.innerHTML = `<div class="panel"><h3>记录恢复 ${hint("记录恢复", "recovery")}</h3>${data.items.map(r => `<div class="archive-row"><div class="row-main"><h3>${esc(r.name)}</h3><p>${esc(r.created_at)} · ${r.file_trashed ? '文件已送入系统回收站' : '仅移除记录，媒体文件保留'}</p></div>${button('恢复记录', 'restore', `data-id="${r.id}"`)}</div>`).join('') || empty('archives', '暂无移除记录', '已移除的记录会显示在这里。')}</div><div class="pagination">${pagination(page, pages, 'data-action="archives-page"', '恢复记录')}<span>${data.total} 条记录</span></div>`;
  } else if (S.route === 'settings') {
    pollSettings = renderSettings(view, {
      prefs: S.meta.settings, ffmpeg: S.meta.ffmpeg,
      dark: document.body.classList.contains('dark'),
      button, hint, api, esc, size, modal,
      closeModal, pollTasks, save: saveSettings, fail: message => toast(message, true),
      recordsDeleted: async () => {
        S.meta = await api('/api/bootstrap');
        renderNavigation();
        if (S.route === 'settings') S.meta.settings = pollSettings('library', S.meta.settings);
      }
    });
    if (!androidPage) renderBridgeStatus();
  }
}

async function taskDetails(id) {
  const {items} = await api('/api/tasks?id=' + encodeURIComponent(id));
  if (!items.length) throw new Error('任务记录已过期，请重新执行。');
  return items[0].result;
}

function renderTasks() {
  const view = $('#other-view');
  const stamp = JSON.stringify([S.tasks, S.meta.batches]);
  if (view.querySelector('#task-list') && stamp === S.taskViewStamp) return;
  S.taskViewStamp = stamp;
  const status = {queued: '排队中', running: '进行中', completed: '已完成', failed: '失败', cancelled: '已取消'};
  const failures = new Map($$('details[data-failures]', view).map(node => [node.dataset.failures, node]));

  function taskRow(t) {
    const id = 'data-id="' + esc(t.id) + '"';
    const counts = t.counts;
    return `<article class="task-row"><div class="row-main"><h3>${esc(t.title)} <span class="task-state">${status[t.status]}</span></h3>
      <p>${esc(t.message)}${t.status === 'running' ? ' · ' + t.progress + '%' : ''}</p>
      ${t.status === 'running' ? `<progress max="100" value="${t.progress}"></progress>` : ''}
      ${counts ? `<p>新增 ${counts.imported} · 重复 ${counts.duplicates} · 失败 ${counts.failed}</p>` : ''}
      ${counts?.failed ? `<details data-failures="${esc(t.id)}"><summary>查看失败原因</summary><p></p></details>` : ''}
      ${Number.isInteger(t.rebuilt) ? `<p>已重建 ${t.rebuilt} 项 · 失败 ${t.failed} 项</p>` : ''}
      ${t.missing ? `<p>跳过 ${t.missing} 个缺失文件</p>` : ''}
      ${Number.isInteger(t.group_count) ? `<p>发现 ${t.group_count} 组相似图片</p>` : ''}</div>
      ${!t.read_only && ['queued', 'running'].includes(t.status) ? button('取消', 'cancel-task', id) : ''}
      ${t.retryable ? button('重试剩余文件', 'retry-task', id) : ''}
      ${t.download ? `<a class="button" href="${esc(t.download)}">下载结果</a>` : ''}
      ${!t.read_only && Object.hasOwn(catalog,t.tool) ? button('打开工具','work-result',id+' data-tool="'+t.tool+'"') : ''}
      ${t.pixel_count && !t.read_only ? button('查看结果', 'pixel-results', id) : ''}
      ${Number.isInteger(t.group_count) ? button('查看结果', 'similar-results', id) : ''}</article>`;
  }

  view.innerHTML = `<div class="panel" id="task-list"><h3>后台任务 ${hint("后台任务", 'tasks', "后台任务按顺序执行。本次运行保留最近 100 条，导入批次可跨次查看。")}</h3>
    ${S.tasks.map(taskRow).join('') || empty('tasks', '暂无任务', '导入、转换和备份的进度会出现在这里。')}</div>
    <div class="panel"><h3>最近导入批次</h3>${S.meta.batches.map(b => `<div class="manage-row"><div class="row-main"><h3>开始导入 ${esc(libraryTime(b.created_at))}</h3>
    <p>${esc(b.status === 'finished' ? '导入结束' : b.status === 'cancelled' ? '已取消' : '未完成')}</p></div>${button('查看媒体', 'batch', `data-id="${esc(b.id)}"`)}</div>`).join('') || '<p>还没有导入批次。</p>'}</div>`;
  for (const node of $$('details[data-failures]', view)) {
    const id = node.dataset.failures;
    if (failures.has(id)) {
      node.replaceWith(failures.get(id));
      continue;
    }
    node.ontoggle = async () => {
      if (!node.open || node.dataset.loaded) return;
      node.dataset.loaded = '1';
      const body = $('p', node);
      body.textContent = '正在读取…';
      try {
        const result = await taskDetails(id);
        body.innerHTML = result.failed.map(row => esc(row.join('：'))).join('<br>');
      } catch (error) {
        body.textContent = error.message;
        delete node.dataset.loaded;
      }
    };
  }
}

const taskSignature = items => items.map(task => task.id + task.status).join('|');

function canRefreshPage() {
  return !editor.active && !S.dirty && !S.modalDirty && !document.querySelector('dialog[open]') &&
    !reader.active && !groupBrowser.id && !document.activeElement?.matches('input,textarea,select');
}

function notifyTaskChanges() {
  const previous = S.taskSignature;
  const signature = taskSignature(S.tasks);
  if (signature === previous) return;
  S.taskSignature = signature;

  for (const task of S.tasks) {
    if (!['completed', 'failed', 'cancelled'].includes(task.status)) continue;
    if (previous.includes(task.id + task.status)) continue;
    if (task.refresh_library) S.refreshPending = true;
    if (!task.recheck_import_tags && !task.import_tag_overlap) {
      toast(task.title + '：' + task.message, task.status === 'failed');
    }
  }
}

let taskPoll = 0;

async function pollTasks() {
  const request = ++taskPoll;
  try {
    const owner = reviewSession, reviewing = owner?.reviewing;
    const data = await api('/api/tasks?summary=1' + (owner?.locked ? '&review=' + encodeURIComponent(owner.id) : ''));
    // A manual refresh may have started a newer poll during this request.
    if (request !== taskPoll) return;
    if (owner === reviewSession) {
      if (reviewing && owner.reviewing && !data.tag_review_owned) owner.view.expire();
      remoteReviewBusy = !!data.tag_review_busy && !owner?.locked;
      updateReviewLink();
    }
    S.tasks = data.items;
    if (androidPage) for (const key of ['undo','redo'])
      $('#phone-'+key).disabled = !data[key] || editor.active;
    S.meta.disk_usage = data.disk_usage;
    renderDiskUsage(data.disk_usage);
    notifyTaskChanges();
    if ((S.refreshPending || data.external_revision > S.meta.revision) && canRefreshPage()) {
      const before = S.meta;
      const meta = await api('/api/bootstrap');
      // Editing can start while the new library snapshot is loading.
      if (request !== taskPoll || before !== S.meta || !canRefreshPage()) return;
      S.refreshPending = false;
      const playbackChanged = Object.keys(meta.settings).some(key => key.startsWith('roam_') && meta.settings[key] !== before.settings[key]);
      S.meta = meta;
      applyTheme(meta.settings.theme);
      renderNavigation();
      if (['library', 'browse'].includes(S.route)) {
        syncFilters();
        await loadMedia(true, false, !playbackChanged);
      } else if (S.route === 'roam') await roamHome.render(S.spec, S.page, reader.position());
      else if (S.route === 'settings') S.meta.settings = pollSettings('library', meta.settings);
      else if (['archives', 'authors', 'manage', 'duplicates', 'organize'].includes(S.route)) await renderOther();
    }
    pollErrors.delete('tasks');
    if (S.route === 'settings' && !editor.active) pollSettings?.('tasks', S.tasks);
    if (!editor.active) await pollTools?.(S.tasks);
    if (!editor.active && S.route === 'tasks' && !$('#modal').open && !$('#detail').open) renderTasks();
  } catch (error) {
    pollFailure('tasks', error);
  }
}

async function editManaged(kind, id = null) {
  if (kind === 'tag') {
    await tagManager.tagEditor(id);
    return;
  }
  if (kind === 'category') {
    tagManager.categoryEditor(id);
    return;
  }
  openEditor(id ? {author: String(id)} : {'new-author': '1'});
}

async function showLogs() {
  const data = await api('/api/logs');
  modal(
    '运行日志',
    `<div class="compact-toolbar">${button('刷新', 'logs-refresh')}${button('清除', 'logs-clear')}</div><pre class="diagnostic-log" id="diagnostic-log">${esc(data.text || '暂无日志')}</pre>`,
    null
  );
}

function renameDialog() {
  const row = S.detail;
  modal(
    '重命名',
    `<label class="field">文件名<input id="rename-name" required value="${esc(row.original_name)}"></label><label class="check-label"><input id="rename-physical" type="checkbox">同时重命名库内文件 ${hint("同时重命名库内文件", "physicalRename")}</label>`,
    async () => {
      await api('/api/rename', {
        id: row.id, name: $('#rename-name').value, expected: {original_name: row.original_name},
        physical: $('#rename-physical').checked
      });
      S.modalDirty = false;
      closeModal(false);
      S.detail = null;
      await openDetail(row.id);
      await refreshed();
    }
  );
}

function coverDialog() {
  const row = S.detail;
  modal(
    '设置封面',
    `<div id="cover-picker"></div><label class="check-label"><input id="cover-hidden" type="checkbox" ${row.cover_hidden ? 'checked' : ''}>在媒体库中隐藏封面条目</label>`,
    async () => {
      await api('/api/cover', {
        id: row.id, cover_id: S.coverSelection || null, hidden: $('#cover-hidden').checked,
        expected: {cover_media_id: row.cover_media_id, cover_hidden: row.cover_hidden}
      });
      S.modalDirty = false;
      closeModal(false);
      S.detail = null;
      await openDetail(row.id);
      await refreshed();
    }
  );
  setupCoverPicker(row.cover_media_id || null, true);
}

function renameGroupDialog() {
  const row = S.detail;
  modal(
    '重命名组',
    `<label class="field">组名称<input id="rename-group-name" required maxlength="300" value="${esc(row.original_name)}"></label>`,
    async () => {
      await api('/api/group/rename', {
        id: row.id, name: $('#rename-group-name').value.trim(),
        expected: {original_name: row.original_name}
      });
      closeModal(false);
      S.detail = null;
      await openDetail(row.id);
      await refreshed();
    }
  );
}


function exportMediaDialog() {
  modal(
    '打包媒体文件',
    `<label class="field"><span class="help-label">匹配标签 ${hint("打包媒体文件", "exportMedia")}</span><select id="export-tags" multiple>${S.meta.tags.map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join('')}</select></label>`,
    async () => {
      await api('/api/export', {kind: 'media', tag_ids: [...$('#export-tags').selectedOptions].map(n => Number(n.value))});
      S.modalDirty = false;
      closeModal(false);
      navigate('tasks');
      await pollTasks();
    },
    '开始打包'
  );
  bindTagSearch($('#export-tags'), S.meta.tags);
}

async function action(key, node) {
  if (S.dirty && ["edit-detail", "remove-detail", "rename-group", "rename", "cover", "convert"].includes(key)) {
    if (!await clean()) return;
    S.dirty = false;
  }
  switch (key) {
    case 'board-detail':
    case 'board-selected':
      return navigate('board',{ids:key==='board-detail'?[S.detail.id]:[...S.selected]});
    case 'save-reading':
      return reading.publish({id:S.detail.id,seconds:$('#detail .detail-preview :is(video,audio)')?.currentTime||0});
    case 'later-detail':
    case 'later-selected': {
      const row=key==='later-detail'?S.detail:null;
      const done=!!row?.history?.later;
      await api('/api/organize',{op:done?'done':'add',ids:row?[row.id]:[...S.selected]});
      if(row&&row===S.detail){
        row.history={...row.history,later:!done};
        node.textContent=done?'稍后整理':'移出稍后整理';
      }
      toast(done?'已移出稍后整理。':'已加入「工具 → 整理中心」。');
      break;
    }
    case 'detail-tools':
      return toolFlow.choose({ids:[S.detail.id],flow:S.spec.flow,origin:{...pageState(),detail:S.detail.id}});
    case 'selection-tools':
      return toolFlow.choose({ids:[...S.selected]});
    case 'visual-related':
      return navigate('visual',{inputs:[S.detail.id]});
    case 'discover-related':
      return navigate('roam', {mode:'discover',pick:'similar',anchor:S.detail.id});
    case 'find-source':
      sourceSearch.open(Number(node.dataset.id), node.closest('#detail')?.querySelector('.detail-preview video,.detail-preview audio'));
      break;
    case 'roam-overview':
      navigate('roam', {}, 0, null, {sort: 'newest'});
      break;
    case 'roam-selected': {
      const ids = S.items.filter(row => S.selected.has(row.id)).map(row => row.id);
      if (!ids.length) break;
      // A direct launch has no hash yet. Give the reader a return target for resume.
      if (!location.hash) history.replaceState(history.state, '', '#library');
      await reader.open({
        ids, index: 0, label: '所选作品', origin: location.hash, originScroll: window.scrollY
      }, node);
      break;
    }
    case 'roam-read-current': {
      if (S.gridQuery !== mediaQuery().toString()) break;
      const source = {
        ids: S.items.map(row => row.id), index: 0, label: $('#page-title').textContent,
        page: S.page, total: S.total, spec: S.spec, sort: S.sort, origin: location.hash,
        originScroll: window.scrollY
      };
      await reader.open(source, node);
      break;
    }

    case 'logs-view':
      await showLogs();
      break;
    case 'logs-refresh': {
      const data = await api('/api/logs');
      $('#diagnostic-log').textContent = data.text || '暂无日志';
      break;
    }
    case 'logs-clear':
      if (await askConfirmation('清除全部运行日志？')) {
        await api('/api/logs/clear', {});
        if (S.route === 'settings') pollSettings?.('library');
        if ($('#diagnostic-log')) $('#diagnostic-log').textContent = '暂无日志';
        toast('日志已清除');
      }
      break;

    case 'capture-open': {
      const pending = S.pendingCapture;
      if (pending && !editor.active && await clean()) await claimCapture(pending);
      break;
    }
    case 'bridge-retry':
      if (desktopPage) window.open('/connect-chrome#retry', '_blank', 'noopener');
      else {
        window.postMessage({type: 'mfm-discover', retry: true}, location.origin);
        toast('正在重新查找Chrome扩展');
      }
      break;
    case 'icons-failed':
    case 'icons-all':
      await api('/api/icons/refresh', {all: key === 'icons-all'});
      pollSettings?.('icons');
      toast('正在后台获取网站图标');
      break;

    case 'import':
      importDialog();
      break;
    case 'pick-files':
      $('#file-picker').click();
      break;
    case 'pick-folder':
      $('#folder-picker').click();
      break;
    case 'less-words':
      return navigate(S.route, {...S.spec, keyword:reducedQuery(S.spec.keyword)});
    case 'only-words':
      return navigate(S.route, {keyword:S.spec.keyword});
    case 'clear-filters':
      navigate(S.route);
      break;
    case 'refresh':
      if (await clean()) {
        S.dirty = false;
        await refreshed('已刷新');
      }
      break;
    case 'media-page': {
      const page = Number(node.dataset.page);
      if (page !== S.page && await navigate(S.route, S.spec, page) !== false) window.scrollTo(0, 0);
      break;
    }

    case 'detail-close':
      if (await clean()) {
        S.dirty = false;
        const group = groupBrowser.id;
        if (group) {
          $('#detail').close();
          $('#detail-content').innerHTML = '';
          S.detail = null;
        }
        if (group || !reader.dismissItem()) navigate(S.route, S.spec, S.page, group);
      }
      break;
    case 'detail-prev':
    case 'detail-next': {
      const id = adjacentDetailId(key === 'detail-prev' ? -1 : 1);
      if (id) openItem(id);
      break;
    }
    case 'edit-detail':
      await batchEdit([S.detail.id]);
      break;
    case 'phone-share':
      $('#detail .detail-preview :is(video,audio)')?.pause();
      await phoneShare(S.detail);
      break;
    case 'phone-save': {
      const {scope} = await api('/phone/state');
      const key = S.detail.media_type === 'group' ? 'groups' : 'items';
      const id = S.detail.id;
      if (!(scope[key] ||= []).includes(id)) scope[key].push(id);
      (scope.names ||= {})[key+id] = S.detail.alias || S.detail.original_name;
      await api('/phone/scope',scope);
      toast('已加入离线保存范围。可在「本机」查看进度。');
      break;
    }
    case 'phone-inbox':
      await closeModal(false);
      if (!await clean()) return;
      await importEditor.flush();
      location.href='/phone.html#inbox';
      break;
    case 'phone-album':
    case 'phone-files':
      await closeModal(false);
      await api('/phone/pick', {album:key==='phone-album'});
      break;
    case 'reveal-file': {
      node.disabled = true;
      try {
        await api('/api/reveal-file', {id: S.detail.id});
      } finally {
        node.disabled = false;
      }
      break;
    }
    case 'remove-detail':
      remove([S.detail.id]);
      break;
    case 'save-detail': {
      const patch = {}, expected = {};
      for (const field of ['notes', 'alias']) {
        const before = S.detail[field] || '', value = $('#detail-' + field).value;
        if (value !== before) {
          patch[field] = value;
          expected[field] = before;
        }
      }
      if (Object.keys(patch).length) await api('/api/annotations', {ids: [S.detail.id], ...patch, expected});
      S.dirty = false;
      const id = S.detail.id;
      S.detail = null;
      await openDetail(id);
      await refreshed();
      break;
    }
    case 'rename':
      renameDialog();
      break;
    case 'cover':
      coverDialog();
      break;
    case 'cover-page':
      S.coverPage = Number(node.dataset.page);
      await renderCoverPicker();
      break;
    case 'cover-clear':
      S.coverSelection = null;
      S.modalDirty = true;
      await renderCoverPicker();
      break;
    case 'convert':
      await api('/api/convert', {id: S.detail.id, format: $('#convert-format').value});
      toast('转换已加入后台队列');
      await pollTasks();
      break;
    case 'rename-group':
      renameGroupDialog();
      break;

    case 'theme':
      await toggleTheme();
      break;
    case 'new-author':
      await editManaged('author');
      break;
    case 'edit-author':
      await editManaged('author', Number(node.dataset.id));
      break;
    case 'authors-prev':
      S.authorPage--;
      await renderOther();
      break;
    case 'authors-next':
      S.authorPage++;
      await renderOther();
      break;

    case 'archives-page':
      S.archivePage = Number(node.dataset.page);
      await renderOther();
      break;
    case 'restore':
      await api('/api/restore', {id: Number(node.dataset.id)});
      await refreshed('记录已恢复');
      break;

    case 'scan':
      await api('/api/scan', {});
      toast('已开始后台检索');
      await pollTasks();
      break;
    case 'work-result':
      await navigate(node.dataset.tool, {task:node.dataset.id});
      break;
    case 'pixel-results':
    case 'similar-results':
      await navigate('duplicates', {method:key === 'pixel-results' ? 'pixels' : 'similar', task:node.dataset.id});
      break;
    case 'rebuild-thumbs':
      await api('/api/rebuild-thumbs', {});
      toast('已加入后台队列');
      await pollTasks();
      break;
    case 'retry-task':
      await api('/api/task/retry', {id: node.dataset.id});
      toast('已重新加入队列');
      await pollTasks();
      break;
    case 'cancel-task':
      await api('/api/task/cancel', {id: node.dataset.id});
      toast('已请求取消，将在安全边界停止');
      break;
    case 'batch':
      collection('batch:' + node.dataset.id);
      break;

    case 'export-config':
    case 'export-json':
      await api('/api/export', {kind: key === 'export-config' ? 'config' : 'json'});
      toast('正在后台准备导出');
      await pollTasks();
      break;
    case 'export-media':
      exportMediaDialog();
      break;
    case 'config-import':
      $('#config-picker').click();
      break;
    case 'shutdown': {
      const {pending_count} = await api('/api/capture/status?closing=service');
      const warning = pending_count ? `还有 ${pending_count} 批导入未完成。已接收的文件和保存的草稿会保留在本机，下次可继续导入。` : '';
      if (await askConfirmation(warning + '确认退出本地服务？运行中的后台任务会先请求取消。')) {
        await importEditor.flush();
        await api('/api/shutdown', {});
        clearTimeout(pollTimer);
        $('#main').innerHTML = empty('library', '本地服务已退出', '关闭此网页即可。下次运行 app/main.py 继续使用。');
      }
      break;
    }
  }
}


function setupCoverPicker(current, imagesOnly) {
  S.coverSelection = current;
  S.coverPage = 0;
  S.coverKeyword = '';
  S.coverImagesOnly = imagesOnly;
  $('#cover-picker').innerHTML = '<div class="search-row"><input id="cover-search" type="search" placeholder="搜索图片或动图" aria-label="搜索封面"><button class="button" type="button" data-action="cover-clear">取消封面</button></div><p id="cover-status" class="hint"></p><div id="cover-candidates" class="cover-candidates"></div><div id="cover-pagination" class="pagination"></div>';
  $('#cover-status').textContent = current ? '保留现有封面' : '未选择封面';
  $('#cover-search').oninput = e => {
    clearTimeout(S.coverTimer);
    S.coverKeyword = e.target.value;
    S.coverTimer = setTimeout(() => {
      S.coverPage = 0;
      renderCoverPicker().catch(er => toast(er.message, true));
    }, 300);
  };
  renderCoverPicker().catch(e => toast(e.message, true));
}

async function renderCoverPicker() {
  const list = $('#cover-candidates');
  const page = S.coverPage, keyword = S.coverKeyword;
  const query = new URLSearchParams({keyword, offset: page * 60, images_only: S.coverImagesOnly ? '1' : '0'});
  const data = await api('/api/cover-candidates?' + query);
  if (!list?.isConnected || page !== S.coverPage || keyword !== S.coverKeyword) return;
  const pages = Math.ceil(data.total / 60);
  if (page > Math.max(0, pages - 1)) {
    S.coverPage = Math.max(0, pages - 1);
    return renderCoverPicker();
  }
  list.innerHTML = data.items.map(r => `<button type="button" class="cover-option ${r.id === S.coverSelection ? 'chosen' : ''}" data-cover="${r.id}" data-cover-name="${esc(title(r))}" title="${esc(title(r))}"><img src="/thumb/${r.id}" loading="lazy" alt=""><span>${esc(title(r))}</span></button>`).join('') || '<p class="hint">没有匹配的封面</p>';
  if (!S.coverSelection) $('#cover-status').textContent = '未选择封面';
  $('#cover-pagination').innerHTML = pagination(page, pages, 'data-action="cover-page"', '封面候选') + `<span>${data.total} 项</span>`;
}

let settingsWrites = Promise.resolve();

function saveSettings(changes) {
  const write = settingsWrites.then(async () => {
    const expected = Object.fromEntries(Object.keys(changes).filter(k => k in S.meta.settings).map(k => [k, S.meta.settings[k]]));
    const saved = await api('/api/settings', {...changes, expected});
    Object.assign(S.meta.settings, saved);
    return saved;
  });
  settingsWrites = write.catch(() => {});
  return write;
}

async function toggleTheme() {
  const theme = document.body.classList.contains('dark') ? 'light' : 'dark';
  await saveSettings({theme});
  applyTheme(theme);
  const control = $('[data-action=theme]');
  if (control) control.textContent = theme === 'dark' ? '切换浅色外观' : '切换深色外观';
}

document.addEventListener('click', event => {
  (async () => {
    const node = event.target.closest('button,a,input[data-select],[data-lightbox]');
    if (!node) return;
    if (node.dataset.route === 'roam') {
      navigate('roam', {}, 0, null, {sort: 'newest'});
      return;
    }
    if (node.dataset.route) {
      navigate(node.dataset.route);
      return;
    }
    if (node.dataset.collection) {
      collection(node.dataset.collection);
      return;
    }
    if (node.dataset.saved) {
      const row = S.meta.collections.find(r => r.id === Number(node.dataset.saved));
      if (row) navigate('library', JSON.parse(row.spec));
      return;
    }
    if (node.dataset.deleteCollection) {
      if (await askConfirmation('删除此智能集合？媒体文件和标记会保留。')) {
        await api('/api/collection', {id: Number(node.dataset.deleteCollection), delete: true});
        await refreshed('已删除集合');
      }
      return;
    }
    if (node.dataset.type !== undefined) {
      const spec = {...S.spec};
      if (node.dataset.type) spec.media_type = node.dataset.type;
      else delete spec.media_type;
      navigate(S.route, spec);
      return;
    }
    if (node.dataset.author) {
      navigate('authors', {author_id: Number(node.dataset.author)});
      return;
    }
    if (node.dataset.tag) {
      navigate('library', {tag_ids: [Number(node.dataset.tag)]});
      return;
    }
    if (node.dataset.select) {
      select(Number(node.dataset.select), event.shiftKey);
      return;
    }
    if (node.dataset.favorite) {
      if (S.dirty) {
        if (!await clean()) return;
        S.dirty = false;
      }
      await favorite(Number(node.dataset.favorite));
      return;
    }
    if (node.dataset.open) {
      const id = Number(node.dataset.open);
      if (event.ctrlKey || event.metaKey || event.shiftKey ||
          (androidPage && S.selected.size && node.closest('#media-grid'))) {select(id, event.shiftKey);} else {
        if ($('#modal').open && !await closeModal()) return;
        openItem(id);
      }
      return;
    }
    if (node.hasAttribute('data-lightbox')) {
      const image = node.querySelector('img');
      if (image) openImage(image);
      return;
    }
    if (node.dataset.cover) {
      S.coverSelection = Number(node.dataset.cover);
      S.modalDirty = true;
      for (const item of $$('[data-cover]'))
        item.classList.toggle('chosen', Number(item.dataset.cover) === S.coverSelection);
      $('#cover-status').textContent = node.dataset.coverName;
      return;
    }
    if (node.dataset.action) await action(node.dataset.action, node);
  })().catch(error => toast(error.message, true));
});
$('#modal-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (!modalSave) return;
  const submit = $('#modal-submit');
  submit.disabled = true;
  try {await modalSave();} catch (error) {
    $('#modal-error').textContent = error.message;
  } finally {submit.disabled = false;}
});
$('#modal-form').addEventListener('input', event => {
  if (!event.target.closest('[data-ui-filter]')) S.modalDirty = true;
});
$('#modal-close').onclick = $('#modal-cancel').onclick = () => closeModal();
$('#modal').addEventListener('cancel', event => {
  event.preventDefault();
  closeModal();
});
bindDetailDismiss($('#detail'), () => action('detail-close').catch(e => toast(e.message, true)));
const openImage = createImageViewer($('#lightbox'));
$('#import').onclick = importDialog;
$('#refresh').onclick = async () => {
  if(S.route==='board'&&S.dirty){
    if(!await clean())return;
    S.dirty=false;
  }
  await refreshed('已刷新').catch(e => toast(e.message, true));
};
$('#theme-toggle').onclick = () => toggleTheme().catch(e => toast(e.message, true));
$('.skip-link').onclick = event => {
  event.preventDefault();
  $('#main').focus();
};
$('#search-icon').innerHTML = icon('search');
$('#filters-toggle').insertAdjacentHTML('afterbegin', icon('filter'));
$('#import').insertAdjacentHTML('afterbegin', icon('add'));
$('#help').innerHTML = icon('help');
$('#refresh').innerHTML = icon('refresh');
$('#grid-view').innerHTML = icon('library');
$('#list-view').innerHTML = icon('list');
let lastInputAt = -Infinity;
function queueLookup(event) {
  clearTimeout(searchTimer);
  if (event.isComposing) return;
  const now = performance.now(), gap = now - lastInputAt;
  lastInputAt = now;
  const quick = !event.target.value.trim() || event.inputType === 'insertFromPaste';
  const delay = quick ? 0 : gap < 120 ? 200 : gap < 230 ? 150 : 95;
  gridRequests.cancel();
  searchTimer = setTimeout(filterChanged, delay);
}
$('#search').addEventListener('compositionstart', () => clearTimeout(searchTimer));
$('#search').addEventListener('compositionend', queueLookup);
$('#search').addEventListener('input', queueLookup);
$('#search').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.isComposing) {
    clearTimeout(searchTimer);
    filterChanged();
  }
});
$('#filters-toggle').onclick = () => {
  const hidden = !$('#filters').hidden;
  $('#filters').hidden = hidden;
  $('#filters-toggle').setAttribute('aria-expanded', !hidden);
};
$('#filters').onchange = filterChanged;
$('#clear-filters').onclick = () => navigate(S.route, {}, 0, null, {sort:'newest'});
$('#sort').onchange = () => {
  S.sort = $('#sort').value;
  navigate(S.route, S.spec);
};
$('#select-all').onchange = e => {
  S.selected = new Set(e.target.checked ? S.items.map(r => r.id) : []);
  updateSelection();
};
$('#clear-selection').onclick = () => {
  S.selected.clear();
  updateSelection();
};
$('#batch-ai').onclick = () => {
  if (S.selected.size) openDraftPage('batch-ai', {ids: [...S.selected].join(',')});
};
$('#batch-edit').onclick = () => batchEdit([...S.selected]).catch(e => toast(e.message, true));
$('#group-selected').onclick = groupSelected;
$('#add-to-group').onclick = () => addSelectedToGroup().catch(e => toast(e.message, true));
$('#favorite-selected').onclick = () => api('/api/annotations', {ids: [...S.selected], favorite: true}).then(() => refreshed('已加入收藏')).catch(e => toast(e.message, true));
$('#remove-selected').onclick = () => remove([...S.selected]);
for (const view of ['grid', 'list'])
  $('#' + view + '-view').onclick = () => {
    S.view = view;
    for (const option of $$('.view-switch button')) {
      const active = option.id === view + '-view';
      option.classList.toggle('active', active);
      option.setAttribute('aria-pressed', String(active));
    }
    loadMedia().catch(e => toast(e.message, true));
  };
for (const [id, config] of [['file-picker', false], ['folder-picker', false], ['config-picker', true]])
  $('#' + id).onchange = e => {
    const files = [...e.target.files];
    e.target.value = '';
    upload(files, config).catch(error => toast(error.message, true));
  };
$('#save-collection').onclick = () => modal(
  '保存当前筛选为智能集合',
  '<p class="hint">保存搜索、类型、标签和发布者等筛选条件，之后一键回到此媒体。</p><label class="field">集合名称<input id="collection-name" required maxlength="100"></label>',
  async () => {
    await api('/api/collection', {name: $('#collection-name').value, spec: S.spec});
    S.modalDirty = false;
    closeModal(false);
    await refreshed('集合已保存');
  }
);

async function applyEditHistory(direction) {
  if (!S.meta || replayingEdit || !await clean()) return;
  replayingEdit = true;
  try {
    const {applied} = await api('/api/' + direction, {});
    if (applied === false) return;
    S.dirty = false;
    await refreshed('');
    if (S.detail) {
      const id = S.detail.id;
      S.detail = null;
      await openDetail(id);
    }
    toast(direction === 'undo' ? '已撤销' : '已重做');
  } catch (error) {
    toast(error.message, true);
  } finally {
    replayingEdit = false;
  }
}

document.addEventListener('input', e => {
  if (e.target.id === 'author-search') {
    clearTimeout(S.authorTimer);
    const position = e.target.selectionStart;
    S.authorKeyword = e.target.value;
    S.authorTimer = setTimeout(async () => {
      S.authorPage = 0;
      await renderOther();
      $('#author-search')?.focus();
      $('#author-search')?.setSelectionRange(position, position);
    }, 300);
  }
  if (e.target.id === 'manage-search') {
    clearTimeout(S.manageTimer);
    const position = e.target.selectionStart;
    S.manageKeyword = e.target.value;
    S.manageTimer = setTimeout(async () => {
      S.managePage = 0;
      await renderOther();
      $('#manage-search')?.focus();
      $('#manage-search')?.setSelectionRange(position, position);
    }, 300);
  }
});
const retriedStagedVideos = new WeakSet();
// Media elements hide the server's JSON error. Retrieve it only for an opened preview.

async function previewFailure(node) {
  const src = node.currentSrc || node.getAttribute('src');
  if (!src) return;
  const url = new URL(src, location.href);
  if (url.origin !== location.origin || url.protocol === 'blob:') return;
  const error = node.error, code = error?.code;
  // Chromium can report a failed first request as "source not supported".
  if (node.matches('.editor-preview video') && url.pathname.startsWith('/staged/') &&
    (code === MediaError.MEDIA_ERR_NETWORK || code === MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED) &&
    !retriedStagedVideos.has(node)) {
    retriedStagedVideos.add(node);
    setTimeout(() => {
      if (node.isConnected && node.src === url.href && node.error === error) node.load();
    }, 300);
    return;
  }
  let detail = error?.message || ('浏览器未能载入 ' + url.pathname);
  try {
    const response = await fetch(url, {headers: {Range: 'bytes=0-0'}});
    if (!response.ok) await readResponse(response);
    else await response.body?.cancel();
  } catch (failure) {
    detail = failure.message;
  }
  if (node.isConnected && node.error === error) toast('媒体预览失败：' + detail, true);
}

document.addEventListener('error', event => {
  const node = event.target;
  if (node.matches?.('img,video,audio') && node.closest('.editor-preview,#lightbox,#detail .detail-preview,.batch-player')) {
    void previewFailure(node);
  } else if (node.tagName === 'IMG' && !node.hasAttribute('data-roam-poster') && !node.closest('#roam-reader,#roam-home,.source-player')) node.remove();
}, true);
document.addEventListener('keydown', event => {
  if ($('#action-confirm')) return;
  const shortcut = event.ctrlKey || event.metaKey;
  const key = event.key.toLowerCase();
  if (sourceSearch.acceptsInput) {
    if (shortcut && key === 'f') {
      event.preventDefault();
      sourceSearch.focus();
    }
    if (sourceSearch.dialogOpen || key === 'f') return;
  }
  if (editor.active) {
    if (key === 'f2' && !shortcut && !event.altKey && !event.shiftKey && !event.repeat &&
        !event.isComposing && event.keyCode !== 229 && !document.querySelector('dialog[open]')) {
      event.preventDefault();
      editor.showQuickTags();
      return;
    }
    if (shortcut && key === 's') {
      event.preventDefault();
      if (!document.querySelector('dialog[open]')) editor.save().catch(error => toast(error.message, true));
    }
    return;
  }
  if (reader.active && !$('#detail').open) return;
  if (shortcut && !document.querySelector('dialog[open]')) {
    if (key==='f' && (workshop || S.route==='tools')) {
      event.preventDefault();
      if (workshop) workshop.search();
      else $('.tool-top input').focus();
      return;
    }
    if (key==='o' && workshop) {
      event.preventDefault();
      workshop.pick();
      return;
    }
  }
  if (shortcut && key === 'f' && !$('#modal').open && !$('#detail').open) {
    event.preventDefault();
    if (S.route === 'roam') {
      roamHome.focusSearch();
      return;
    }
    if (!['library', 'browse'].includes(S.route)) navigate('library');
    setTimeout(() => $('#search').focus(), 30);
  }
  if (shortcut && key === 'o') {
    event.preventDefault();
    if (androidPage) return importDialog();
    (event.shiftKey ? $('#folder-picker') : $('#file-picker')).click();
  }
  if (shortcut && key === 'z' && !$('#modal').open && !event.isComposing) {
    const field = document.activeElement;
    if (field.matches('input,textarea,select') || field.isContentEditable) return;
    event.preventDefault();
    applyEditHistory(event.shiftKey ? 'redo' : 'undo');
  }
  if (shortcut && key === 's' && $('#detail').open) {
    event.preventDefault();
    action('save-detail').catch(error => toast(error.message, true));
  }
  if (event.key === 'Escape' && !$('#detail').open && !$('#modal').open) {
    S.selected.clear();
    updateSelection();
  }
});
let dragDepth = 0;
document.addEventListener('dragenter', e => {
  if (e.dataTransfer.types.includes('Files')) {
    e.preventDefault();
    if (sourceSearch.acceptsInput || workshop) return;
    dragDepth++;
    $('#dropzone').hidden = false;
  }
});
document.addEventListener('dragleave', () => {
  if (--dragDepth <= 0) {
    dragDepth = 0;
    $('#dropzone').hidden = true;
  }
});
document.addEventListener('dragover', e => {
  if (e.dataTransfer.types.includes('Files')) e.preventDefault();
});
document.addEventListener('drop', e => {
  if (!e.dataTransfer.types.includes('Files')) return;
  e.preventDefault();
  dragDepth = 0;
  $('#dropzone').hidden = true;
  if (sourceSearch.acceptsInput) sourceSearch.useFile(e.dataTransfer.files[0]);
  else if (workshop) workshop.add(e.dataTransfer.files);
  else if (androidPage) importDialog();
  else upload(e.dataTransfer.files).catch(error => toast(error.message, true));
});
document.addEventListener('paste', event => {
  if (workshop && !sourceSearch.acceptsInput && event.clipboardData?.files.length && !document.querySelector('dialog[open]')) {
    event.preventDefault();
    workshop.add(event.clipboardData.files);
    return;
  }
  if (!sourceSearch.acceptsInput || !event.clipboardData?.files.length) return;
  event.preventDefault();
  sourceSearch.useFile(event.clipboardData.files[0]);
});
window.addEventListener('pagehide', () => importEditor.flush(true).catch(() => {}));
window.addEventListener('beforeunload', e => {
  importEditor.flush(true).catch(() => {});
  if (S.dirty || S.modalDirty || importEditor.active || (!desktopPage && S.pendingCapture)) {
    e.preventDefault();
    e.returnValue = '';
  }
});
window.addEventListener('hashchange', () => routePage().catch(e => toast(e.message, true)));

async function appendCaptures(drafts) {
  for (const entry of drafts) {
    if (!importEditor.active) break;
    if (entry.manual || importEditor.ids.includes(entry.id)) continue;
    const {claimed} = await api('/api/capture/ack', {upload_id: entry.id, append: true});
    if (claimed && importEditor.active) importEditor.add([entry]);
  }
}

async function claimCapture([{id: uid}, ...rest], automatic = false) {
  const {claimed} = await api('/api/capture/ack', {upload_id: uid});
  if (!claimed || editor.active) return;
  if (automatic && (document.hidden || S.dirty || S.modalDirty || document.querySelector('dialog[open]'))) return;
  S.pendingCapture = null;
  $('#capture-banner').hidden = true;
  if (await openEditor({upload: uid}, true) && rest.length) {
    // Open the current batch before attaching its siblings, without waiting for another poll.
    await routePage();
    await appendCaptures(rest);
  }
}

function renderImportLink({count, visible = false, running = false, notice = ''}) {
  const link = $('#import-link');
  link.hidden = visible || !count;
  link.setAttribute('aria-busy', String(running));
  link.textContent = '待处理导入 · ' + count + ' 批' + (running ? ' · 打标中' : notice ? ' · ' + notice : '');
}

function updateCaptureStatus(status) {
  if (status.icon_revision !== S.iconRevision) {
    S.iconRevision = status.icon_revision;
    if (S.route === 'settings') pollSettings?.('icons');
    for (const node of $$('[data-site-host]')) {
      node.querySelector('img')?.remove();
      const img = document.createElement('img');
      img.alt = '';
      img.src = '/site-icon/' + encodeURIComponent(node.dataset.siteHost) + '?v=' + status.icon_revision;
      node.append(img);
    }
  }
  const connection = status.connection || {};
  S.localBridgeDiagnostic = {...connection, phase: status.connected ? 'connected' : connection.phase === 'error' ? 'error' : 'waiting'};
  renderBridgeStatus();
  if (status.errors?.length) toast([...new Set(status.errors)].join('\n'), true);
  S.captureErrorRevision = status.error_revision;
}

function rememberDesktopRequests(status) {
  if (status.requested_item) {
    S.requestedItem = status.requested_item;
    if (editor.active || S.dirty || S.modalDirty || document.querySelector('dialog[open]'))
      toast('结束当前编辑或关闭详情后，将打开所选作品。');
  }
  // The service hands each explicit desktop request to this page once.
  // A second capture may have auto_open disabled while a dialog is open.
  if (status.requested) S.requestedDraft = status.requested;
  if (S.requestedDraft && !importEditor.ids.includes(S.requestedDraft) &&
    !status.drafts?.some(entry => entry.id === S.requestedDraft)) S.requestedDraft = null;
}

async function poll() {
  if (document.body.dataset.page === 'settings' && !document.hidden) pollSettings?.();
  await pollTasks();
  try {
    if (androidPage) {
      const {text} = await api('/phone/progress',{});
      $('#capture-banner').hidden = !text;
      $('#capture-banner').textContent = text || '';
      const remote=importEditor.ids.filter(id=>id.startsWith('pc-'));
      if(remote.length && (!S.renewAt || Date.now()>=S.renewAt)){
        await api('/api/phone/renew',{ids:remote});
        S.renewAt=Date.now()+25000;
      }
      pollTimer = setTimeout(poll, 1500);
      return;
    }
    const query = new URLSearchParams();
    if (S.captureErrorRevision !== undefined) query.set('after_error', S.captureErrorRevision);
    for (const id of importEditor.ids) query.append('editing', id);
    const status = await api('/api/capture/status?' + query);
    pollErrors.delete('capture');
    updateCaptureStatus(status);
    rememberDesktopRequests(status);
    const available = status.drafts || [];
    // Never let a batch released to the phone take priority over incoming transfers.
    const incoming = available.filter(entry => !entry.manual);
    const drafts = incoming.length ? incoming : available;
    const restored = drafts[0]?.restored;
    // Until the user opens a restored batch it remains available to other pages.
    // Once claimed, the workspace owns the link, including AI progress and notices.
    if (!importEditor.active) {
      const count = restored && !reviewBusy() ? drafts.length : 0;
      if (count || !$('#import-link').hidden) renderImportLink({count});
    }
    if (S.requestedItem && !editor.active && !S.dirty && !S.modalDirty && !reviewBusy() &&
      !navigationBusy() && !document.querySelector('dialog[open]')) {
      const item = S.requestedItem;
      S.requestedItem = null;
      if (location.hash === '#library?item=' + item) await openDetail(item);
      else location.hash = '#library?item=' + encodeURIComponent(item);
    } else if (S.requestedDraft && !reviewBusy() && !document.querySelector('dialog[open]') &&
      (!editor.active || editor === importEditor) && (!S.dirty || editor === importEditor) && !S.modalDirty && !navigationBusy()) {
      const upload = S.requestedDraft;
      if ((editor === importEditor && importEditor.currentId === upload) || await openEditor({upload}))
        S.requestedDraft = null;
    } else if (status.upload_id && !reviewBusy()) {
      S.pendingCapture = drafts.length ? drafts : [{id: status.upload_id}];
      if (importEditor.active && !document.hidden) {
        await appendCaptures(drafts);
        $('#capture-banner').hidden = true;
      } else if (restored) {
        $('#capture-banner').hidden = true;
      } else if (editor.active) {
        $('#capture-banner').hidden = false;
        $('#capture-banner').textContent = '已获取作品，可在结束当前编辑后处理导入。';
      } else if (drafts[0]?.auto_open !== false && !editor.busy && !document.hidden && !S.dirty && !S.modalDirty && !document.querySelector('dialog[open]')) {
        await claimCapture(S.pendingCapture, true);
      } else {
        $('#capture-banner').hidden = false;
        $('#capture-banner').innerHTML = `有 ${drafts.length || 1} 批待处理导入。 ${button('打开编辑页', 'capture-open')}`;
      }
    } else {
      S.pendingCapture = null;
      $('#capture-banner').hidden = true;
    }
  } catch (error) {
    pollFailure('capture', error);
    if ($('#bridge-problem'))
      $('#bridge-problem').textContent = '无法访问本地服务：' + error.message + '。请确认媒体管理器仍在运行。';
  }
  pollTimer = setTimeout(poll, 2000);
}

function removeAuthor(id, name) {
  modal(
    '删除发布者',
    `<p>将永久删除发布者「${esc(name)}」的资料。</p>`,
    async () => {
      await api('/api/manage', {kind: 'author', action: 'delete_empty', id, expected: {name}});
      closeModal(false);
      if (S.route === 'authors' && S.spec.author_id === id) {
        S.meta = await api('/api/bootstrap');
        if (authorOrigins.at(-1)?.hash.split('?')[0] === '#authors') backFromAuthor();
        else navigate('authors');
        toast('已删除发布者');
      } else await refreshed('已删除发布者');
    },
    '确认删除发布者'
  );
}

const authorBrowser = createAuthorBrowser({
  host: $('#other-view'), api, esc, title, size, icon,
  navigate: (spec, page = 0) => navigate('authors', spec, page), back: backFromAuthor,
  open: openItem, edit: id => editManaged('author', id), remove: removeAuthor,
  add: () => editManaged('author'), loaded: items => S.items = items,
  fail: error => toast(error.message, true)
});
const tagManager = createTagManager({
  openTagReview, host: $('#other-view'), api, meta: () => S.meta, modal, closeModal,
  refreshed, dirty: value => S.dirty = value, esc,
  mediaEditor: id => openEditor({ids: id, tool: 'ai'}),
  authorEditor: id => openEditor(id ? {author: id} : {"new-author": 1}),
  fail: error => toast(error.message, true)
});
const reading=createReading({api,meta:()=>S.meta,esc,hint,toast,navigate});
const groupBrowser = createGroupBrowser({
  reading,
  share: androidPage ? phoneShare : null,
  api, esc, title, size, icon, hint, openMember: openItem,
  editInfo: id => openDetail(id, true),
  close: () => {
    if (!reader.dismissItem()) navigate(S.route, S.spec, S.page);
  },
  changed: () => refreshed(''), fail: error => toast(error.message, true)
});
const roamHome = createRoamHome({
  reading,
  host: $('#roam-home'), api, meta: () => S.meta, esc, title, icon, hint,
  reportRoamFailure,
  navigate: (spec, page) => navigate('roam', spec, page, null, {sort: 'newest'}),
  read: (source, node) => reader.open(source, node), resume: () => reader.position(),
  fail: error => toast(error.message, true),
});
const sourceSearch = createSourceSearch({
  api, esc, icon, hint, title, androidPage, meta: () => S.meta
});
const reader = createRoamReader({
  reading,
  share: androidPage ? phoneShare : null,
  dialog: $('#roam-reader'), api, meta: () => S.meta, esc, title, icon, openItem,
  reportRoamFailure,
  fail: error => toast(error.message, true),
  changed: (favorite, returning, row, modified) => {
    if (favorite) {
      roamHome.syncFavorite(row.id, row.favorite);
      return;
    }
    roamHome.showResume(reader.position());
    if (returning && modified && S.route === 'roam') roamHome.refreshMembership();
    if (returning && (S.route === 'browse' || (S.route === 'library' && modified))) void loadMedia(true, false, true);
  },
});
const draftOptions = {
  api, meta: () => S.meta, esc, dirty: value => S.dirty = value, modal, closeModal,
  finish: finishEditor, fail: error => toast(error.message, true)
};
// The editor rebuilds its columns when the selected member or open tool changes.
const scrollEditor = $('#editor-page');
const scrollRegions = '.editor-items,.editor-options,#ai-editor,.ai-picker-list,.editor-bulk-actions,.import-batch-ai,.import-batch-list,.import-batch-options';

function markScrollEdges(node) {
  node.toggleAttribute('data-more-above', node.scrollTop > 1);
  node.toggleAttribute('data-more-below', node.scrollHeight - node.clientHeight - node.scrollTop > 1);
}

function markEditorPageEdges() {
  if (scrollEditor.hidden) return;
  const heading = scrollEditor.querySelector('.editor-heading');
  const page = document.scrollingElement;
  scrollEditor.toggleAttribute('data-heading-pinned', !!heading && page.scrollTop > 1 && heading.getBoundingClientRect().top <= 1);
  scrollEditor.toggleAttribute('data-page-below', page.scrollHeight - page.clientHeight - page.scrollTop > 1);
}

const regionSizes = new ResizeObserver(entries => {
  for (const {target} of entries) if (target !== scrollEditor) markScrollEdges(target);
  markEditorPageEdges();
});
let edgeFrame = 0;

function watchScrollRegions() {
  if (edgeFrame) return;
  edgeFrame = requestAnimationFrame(() => {
    edgeFrame = 0;
    regionSizes.disconnect();
    regionSizes.observe(scrollEditor);
    for (const node of scrollEditor.querySelectorAll(scrollRegions)) {
      regionSizes.observe(node);
      markScrollEdges(node);
    }
  });
}

new MutationObserver(watchScrollRegions).observe(scrollEditor, {childList: true, subtree: true});
scrollEditor.addEventListener('scroll', event => {
  if (event.target.matches(scrollRegions)) markScrollEdges(event.target);
}, true);
scrollEditor.addEventListener('toggle', watchScrollRegions, true);
window.addEventListener('scroll', markEditorPageEdges, {passive: true});
window.addEventListener('resize', markEditorPageEdges);
const ordinaryHost = document.createElement('div');
const ordinaryEditor = createEditor({...draftOptions, host: ordinaryHost});
const importHost = document.createElement('div');
const importEditor = createImportWorkspace({
  ...draftOptions, host: importHost,
  dirty: value => {if (editor === importEditor) S.dirty = value;},
  suspendImport: () => {
    if (!importEditor.canSuspend) return;
    const origin = editorOrigin();
    location.hash = /^#(?:edit|batch-ai)\?/.test(origin.hash) ? '#library' : origin.hash;
  },
  activity: renderImportLink,
  notify: toast
}, (id, multiple) => {
  if (editor !== importEditor || !location.hash.startsWith('#edit?') || !new URLSearchParams(location.hash.split('?')[1]).has('upload')) return;
  const hash = '#edit?' + new URLSearchParams({upload: id});
  history.replaceState({...history.state, multipleImports: multiple}, '', hash);
  lastHash = hash;
}, async (tagMap, authorMap, message) => {
  S.editorOrigin = editorOrigin(tagMap, authorMap);
  sessionStorage.setItem('mfm-editor-origin', JSON.stringify(S.editorOrigin));
  S.meta = await api('/api/bootstrap');
  toast(message || '本次导入已保存');
});
const batchTagger = createEditor({...draftOptions, host: $('#batch-ai-page'), batchMode: true});
let editor = ordinaryEditor;
$('#import-link').onclick = () => {
  if (editor !== importEditor && editor.active) {
    toast('请先结束当前编辑，再返回导入。');
    return;
  }
  if (importEditor.currentId) openEditor({upload: importEditor.currentId});
  else action('capture-open').catch(error => toast(error.message, true));
};
document.addEventListener('change', async event => {
  if (event.target.id === 'floating-enabled') {
    const values = {floating_enabled: event.target.checked};
    try {await saveSettings(values);} catch (error) {
      toast(error.message, true);
      if (S.route === 'settings') await renderOther();
    }
  }
});
let bridgeReport = Promise.resolve();

function renderBridgeStatus() {
  const status = $('#bridge-status'), connection = S.localBridgeDiagnostic;
  if (!status || !connection) return;
  const {phase, extension_version, message} = connection;
  const titles = {connected: 'Chrome扩展已自动连接', connecting: '正在连接Chrome扩展', error: 'Chrome扩展连接失败'};
  status.textContent = (titles[phase] || 'Chrome扩展未连接') + (phase === 'connected' && extension_version ? ' · ' + extension_version : '');
  $('#bridge-problem').textContent = phase === 'connected' ? '连接信息会自动更新。' : message || '等待 Chrome 采集扩展自动检测网页版和桌面版。';
}

window.addEventListener('message', event => {
  if (event.source !== window || event.origin !== location.origin || event.data?.type !== 'mfm-extension-status') return;
  const {phase, message, version} = event.data;
  S.localBridgeDiagnostic = {phase, message, extension_version: version};
  renderBridgeStatus();
  if (S.meta && ['waiting', 'connecting', 'error'].includes(phase))
    bridgeReport = bridgeReport.catch(() => {}).then(() => api('/api/bridge/report', {phase, message, version}));
});
staticHelp();
observeControls();
observeCategoryColors();
observeHelpTips();
(async () => {
  try {
    S.meta = await api('/api/bootstrap?initial=1');
    if (desktopPage) installDesktopPlayback(S.meta.token, message => toast(message, true));
    remoteReviewBusy = !!S.meta.tag_review_busy;
    updateReviewLink();
    S.taskSignature = taskSignature(S.meta.task_states || []);
    applyTheme(S.meta.settings.theme);
    if (!androidPage) window.postMessage({type: 'mfm-discover'}, location.origin);
    await routePage();
    await poll();
    if (!S.meta.integrity_ok) toast('检测到库损坏，原数据库已备份，当前为空库。', true);
  } catch (error) {
    $('#media-grid').innerHTML = empty('library', '连接失败', error.message, button('重新加载', 'refresh'));
    toast(error.message, true);
  }
})();


const pollErrors = new Map();

function pollFailure(source, error) {
  if (pollErrors.get(source) !== error.message) toast(error.message, true);
  pollErrors.set(source, error.message);
}

function reportUIError(error) {
  toast(String(error?.message || error), true);
  if (S.meta?.token)
    api('/api/logs/event', {events: [{phase: 'ui.error', site: 'ui', error: String(error?.message || error).slice(0, 1000)}]}).catch(() => {});
}

window.addEventListener('error', event => reportUIError(event.error || event.message));
window.addEventListener('unhandledrejection', event => reportUIError(event.reason));
