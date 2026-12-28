import {
  tagMark, categoryMark, publishedInput, publishedText, findTagForCategory,
  tagAliasPlan, tagMergeDialog, helpTip, HELP
} from '/media-meta.js';
import {categoryInput, pagination, setOptionSource} from '/controls.js';
import {addPlaybackOptions, previewMarkup} from '/playback.js';
import {reloadMedia} from '/desktop-playback.js';
import {linkFields, readLinks, wireLinks, linkList} from '/links.js';

import {learnAssignments,learnMerges,publisherHints} from '/habits.js';
import {createAIEditor} from '/ai-editor.js';
import {openQuickTags} from '/quick-tags.js';
import {foldTagQuery, searchTags} from '/tag-search.js';
import {createBatchTagPage} from '/batch-tag-page.js';
import {ImportReviewPaused, saveImport, tagVersions} from '/import-tag-review.js';

export function createEditor({
  host, api, meta, esc, dirty, modal, closeModal, finish, fail, suspendImport,
  onTagging, onPending, importSession, batchMode = false, afterRender = () => {},
  workspaceLocked = () => false
}) {
  let rows = [], baseline = [], tags = [], authors = [], index = 0, tagPage = 0, authorPage = 0, listPage = 0, uid = null, aid = null, busy = false, active = false;
  let subdir = '', tagQuery = '', authorQuery = '', category = null, folder = '/', taxonomy = new Map(), sequence = 0;
  const phone = document.documentElement.classList.contains('android');
  const localPhoneDraft = () => phone && uid && !uid.startsWith('pc-');
  const handoffLabel = () => !phone ? '交给手机' : localPhoneDraft() ? '传到电脑待导入' : '交回电脑';
  let settingsTagKey = null, quickTags;
  const tagDragType = 'application/x-mfm-tag-' + crypto.randomUUID();
  let groupMode = 'individual', groupName = '', includeExisting = false;
  let originalTags = new Map();
  // Group pages can display staged merges before save. Compare writes with the IDs actually read from the library.
  const loadedTagIds = new WeakMap();
  const approvedImportTags = new WeakMap();
  const aiMemberGroups = new WeakMap();
  let batchRows = null, openVersion = 0;
  let group = null, groupLoading = false, captured = false;
  let draftTimer, draftWrite, draftPending = false, incomplete = false;
  const workbench = batchMode ? createBatchTagPage({
    host, api, esc, hint: (...args) => hint(...args), fail, redraw: () => ai.draw(),
    resolveDraft: id => rows.find(r => r.id === id),
    resolveTags: row => row.tags.map(value => typeof value === 'string' ? tags.find(t => t.key === value) : tags.find(t => t.id === value.id || t.merge_ids?.includes(value.id)))
      .filter(Boolean).map(t => ({...t, category_color: meta().categories.find(c => c.name === t.category_name)?.color}))
  }) : null;
  const ai = createAIEditor({
    host, api, esc, modal, closeModal, workbench, onTagging, onPending,
    hint: (...args) => hint(...args), changed, renderMembers: renderList,
    locked: () => busy || groupLoading || (!ai.streaming && workspaceLocked()),
    context: () => ({
      rows, uid, group, batchRows, libraryId: meta().library_id,
      current: workbench?.current ? (rows.find(r => r.id === workbench.current.id) || workbench.current) : current(),
      captured, stagedGroup: uid && groupMode === 'group', tags, categories: meta().categories,
      currentTags: row => row.tags.map(t => typeof t === 'string' ? tags.find(v => v.key === t) : tags.find(v => v.id === t.id) || t).filter(Boolean)
    }),
    apply: applyAISuggestion,
    refreshDraft: () => {
      if (workbench)
        workbench.setHasChanges(taxonomy.size > 0 || rows.some((r, i) => JSON.stringify(r.tags) !== JSON.stringify(baseline[i].tags)));
      else {
        renderTags();
        renderSelected();
        renderList();
      }
    }
  });
  const clone = v => JSON.parse(JSON.stringify(v));
  const fold = v => v.trim().toLowerCase().replaceAll('ß', 'ss').replaceAll('ς', 'σ');
  const tagMatches = (t, name) => [t.name, ...(t.aliases || [])].some(v => fold(v) === fold(name));
  const inTagCategory = (tag, name) => name === null || (tag.category_name || '') === name;
  const hint = (label, topic, text) => helpTip(label, topic, esc, text);
  const actionHelp = {'suspend': 'suspendImport', 'handoff':'phoneHandoff', 'bulk-notes': 'bulkNotes', 'bulk-favorite': 'bulkFavorite'};
  const b = (text, action, extra = '') => {
    const button = `<button type="button" class="button" data-editor="${action}" ${extra}>${text}</button>`;
    return actionHelp[action] ? `<span class="feature-help">${button}${hint(text, actionHelp[action])}</span>` : button;
  };
  const key = (kind, row) => row.id ? kind + row.id : kind + 'n' + (++sequence);
  const inFolder = r => folder === '/' || (r.file || '').split('/').slice(0, -1).join('/') === folder;
  const affected = () => rows.filter(r => group ? group.pageIds.includes(r.id) : inFolder(r));

  function changed() {
    dirty(true);
    if (uid && rows.length) {
      draftPending = true;
      draftTimer ??= setTimeout(() => flush().catch(fail), 180);
    }
  }

  function importBody() {
    return {
      upload_id: uid, items: rows.map(saveRow), subdir, group_mode: groupMode, group_name: groupName,
      ...(groupMode === 'group' && includeExisting ? {include_existing_ungrouped: true} : {}),
      taxonomy: [...taxonomy.values()].map(change => ({...change, expected: originalTags.get(change.id)}))
    };
  }

  // One write at a time so an older response cannot replace the latest edit.
  async function flush(leaving = false) {
    clearTimeout(draftTimer);
    draftTimer = null;
    while (draftWrite) await draftWrite;
    if (!draftPending || !uid || !rows.length) return;
    const body = importBody();
    body.position = index;
    body.reviews = ai.draftReviews();
    body.import_tag_versions = tagVersions(body, originalTags);
    draftPending = false;
    draftWrite = api('/api/editor/draft', body, {keepalive: leaving});
    try {
      await draftWrite;
    } catch (error) {
      draftPending = true;
      throw new Error('导入草稿未能保存到本机。' + error.message);
    } finally {
      draftWrite = null;
    }
  }

  function restoreDraft(draft) {
    const items = new Map(draft.items.map(item => [item.file, item]));
    for (const [id, expected] of Object.entries(draft.import_tag_versions || {}))
      if (expected) originalTags.set(Number(id), expected);
    for (const {expected, ...change} of draft.taxonomy || []) {
      if (expected) originalTags.set(change.id, expected);
      taxonomy.set(change.id, change);
      const tag = tags.find(t => t.id === change.id);
      if (tag) Object.assign(tag, change, {aliasesEdited: !!change.aliases});
    }
    tags = tags.filter(t => !taxonomy.get(t.id)?.delete);
    function reference(value, kind, pool) {
      if (Number.isInteger(value)) {
        if (!pool.some(t => t.id === value))
          pool.push({id: value, key: kind + value, name: originalTags.get(value)?.name || ('#' + value)});
        return kind + value;
      }
      const k = normalized(value, kind, pool);
      const target = pool.find(t => t.key === k);
      if (kind === 't' && !target.id) Object.assign(target, value, {aliasesEdited: !!value.aliases});
      return k;
    }
    for (const row of rows) {
      const item = items.get(row.file);
      if (!item) continue;
      for (const name of ['alias', 'notes', 'description', 'original_name', 'favorite', 'published_at', 'links'])
        if (name in item) row[name] = item[name];
      row.tags = (item.tags || []).map(t => reference(t, 't', tags));
      row.authors = (item.authors || []).map(a => reference(a, 'a', authors));
      if (item.reviewed_add || item.reviewed_remove) approvedImportTags.set(row, {
        add: new Set((item.reviewed_add || []).map(i => row.tags[i])), remove: new Set(item.reviewed_remove || [])
      });
    }
    subdir = draft.subdir || '';
    groupMode = rows.length > 1 ? draft.group_mode || groupMode : 'individual';
    groupName = draft.group_name ?? groupName;
    if (groupMode === 'group') includeExisting = !!draft.include_existing_ungrouped;
    index = rows[draft.position] ? draft.position : 0;
    listPage = Math.floor(index / 30);
  }

  function normalized(row, kind, pool) {
    const existing = row.id ? pool.find(v => v.id === row.id) : pool.find(v => kind === 't' ? tagMatches(v, row.name) : [v.name, ...(v.aliases || [])].some(n => fold(n) === fold(row.name)));
    if (existing) {
      if (kind === 'a' && row.links) {
        existing.links = row.links;
        existing.platforms = row.platforms;
        existing.avatar_preview = row.avatar_preview;
        existing.captured = true;
      }
      return existing.key;
    }
    const item = {...row, key: key(kind, row)};
    pool.push(item);
    return item.key;
  }

  function outTag(k) {
    const t = tags.find(t => t.key === k);
    return t.id ? t.id : {
      name: t.name, category_name: t.category_name || '',
      ...(t.aliasesEdited ? {aliases: t.aliases, merge_ids: t.merge_ids || []} : {})
    };
  }

  function outAuthor(k) {
    const a = authors.find(a => a.key === k);
    return a.id && !a.captured ? a.id : {name: a.name, links: a.links || [], platforms: a.platforms || []};
  }

  function saveRow(r, before) {
    const value = uid ? {...r} : Object.fromEntries(Object.entries(r).filter(([field, v]) => field === 'id' || JSON.stringify(v) !== JSON.stringify(before[field])));
    if (uid) {
      delete value.in_library;
      const approved = approvedImportTags.get(r);
      if (approved) {
        value.reviewed_add = r.tags.flatMap((k, i) => approved.add.has(k) ? [i] : []);
        value.reviewed_remove = [...approved.remove].filter(id => !r.tags.includes('t' + id));
      }
    }
    if (!uid) {
      const expected = {};
      for (const field of Object.keys(value)) {
        if (field === 'id' || field === 'remove_from_group') continue;
        if (field === 'tags') expected.tags = loadedTagIds.get(r);
        else if (field === 'authors') expected.authors = before.authors.map(k => Number(k.slice(1)));
        else expected[field] = before[field];
      }
      value.expected = expected;
    }
    if (!uid && group && r.id !== group.id && 'tags' in value) value.expected_group_id = group.id;
    if (aiMemberGroups.has(r) && 'tags' in value) value.expected_group_id = aiMemberGroups.get(r);
    if ('tags' in value) value.tags = value.tags.map(outTag);
    if ('authors' in value) value.authors = value.authors.map(outAuthor);
    return value;
  }

  function current() {
    return rows[index];
  }

  async function applyAISuggestion(id, suggestion, valid, groupId) {
    let row = rows.find(r => (r.file ?? r.id) === id);
    if (!row && groupId) {
      const raw = await api('/api/detail?id=' + id);
      if (!valid() || raw.group_id !== groupId) throw new Error('组成员已变化，请重新核对');
      row = normalizeMedia(raw);
      rows.push(row);
      baseline.push(clone(row));
    }
    if (!row || !valid()) throw new Error('该媒体已离开编辑草稿');
    if (groupId) aiMemberGroups.set(row, groupId);
    collect();
    let name = suggestion.name.trim();
    if (!name || name.length > 300) throw new Error('请填写有效标签名称');
    if (suggestion.action === 'move') {
      const tag = tags.find(t => t.key === suggestion.targetKey);
      if (!tag || tag.name !== name || ![suggestion.fromCategory, suggestion.category].includes(tag.category_name || '')) throw new Error('标签或原分类已变化，请重新打标。');
      if (tags.some(t => t !== tag && t.name === name && t.category_name === suggestion.category)) throw new Error('目标分类中已有同名标签，请编辑分类建议或先合并标签。');
      tag.reviewedCategory = suggestion.category;
      moveTags(new Set([tag.key]), suggestion.category);
      return;
    }
    let approved = approvedImportTags.get(row);
    if (uid && !approved) {
      approved = {add: new Set(), remove: new Set()};
      approvedImportTags.set(row, approved);
    }
    const matches = value => tags.filter(t => tagMatches(t, value));
    if (suggestion.action === 'remove') {
      const keys = new Set(row.tags);
      const attached = tags.filter(t => keys.has(t.key));
      if (suggestion.target && !attached.some(t => t.name === suggestion.target)) throw new Error('准备保留的标签已从本件作品移除，请重新核对建议。');
      const exact = attached.filter(t => t.name === name);
      const selected = exact.length || suggestion.target ? exact : attached.filter(t => tagMatches(t, name));
      if (selected.length !== 1) throw new Error('请核对要移除的当前标记');
      row.tags = row.tags.filter(k => k !== selected[0].key);
      approved?.add.delete(selected[0].key);
      if (selected[0].id) approved?.remove.add(selected[0].id);
    } else {
      let target;
      if (suggestion.action === 'alias' || suggestion.action === 'primary') {
        const found = matches(suggestion.target).filter(t => t.id && (!suggestion.targetKey || suggestion.targetKey === t.key));
        if (found.length !== 1) throw new Error('主标签必须唯一对应一个已有标签');
        target = found[0];
        if (suggestion.action === 'primary' && name !== target.name) {
          if (target.name !== suggestion.target) throw new Error('已有标签的主名称已变化，请编辑建议并重新选择。');
          const plan = tagAliasPlan(tags.filter(t => t !== target), {name}, [target.name, ...(target.aliases || [])]);
          applyTagPlan(target, plan, name);
        } else if (!tagMatches(target, name)) applyTagPlan(target, aliasPlan(target, [...(target.aliases || []), name]));
      } else {
        let found = matches(name);
        if (suggestion.targetKey) {
          found = found.filter(t => t.key === suggestion.targetKey);
          if (found.length !== 1) throw new Error('已有标签已变化，请编辑建议并重新核对。');
        }
        if (!found.length) {
          name = name.toLowerCase().replace(/\s+/g, '_');
          if (/^[-~]|^[a-z_]+:/.test(name)) throw new Error('请填写标签本身，移除操作和搜索条件不能作为标签');
          found = matches(name);
        }
        if (found.length > 1) throw new Error('该名称对应多个标签，请在右侧按分类选择');
        target = found[0];
        if (!target) {
          target = {name, category_name: suggestion.category || 'general', key: key('t', {})};
          tags.push(target);
        }
      }
      if (!row.tags.includes(target.key)) row.tags.push(target.key);
      approved?.add.add(target.key);
      approved?.remove.delete(target.id);
    }
    changed();
  }

  function normalizeMedia(r) {
    if (r.id) loadedTagIds.set(r, r.tags.map(tag => tag.id));
    for (const field of ['alias', 'notes', 'description']) r[field] ??= '';
    for (const field of ['favorite', 'cover_hidden']) r[field] = Boolean(r[field]);
    r.tags = [...new Set(r.tags.filter(t => !taxonomy.get(t.id)?.delete).map(t => tags.find(v => v.merge_ids?.includes(t.id))?.key || normalized(t, 't', tags)))];
    r.authors = r.authors.map(a => normalized(a, 'a', authors));
    r.links ??= [];
    return r;
  }

  async function loadGroupPage(page, focus = null, initial = false) {
    if (groupLoading) return;
    const context = group;
    groupLoading = true;
    if (!initial) {
      collect();
      renderList();
    }
    try {
      const query = new URLSearchParams({id: context.id, offset: Math.max(0, page) * 30, limit: 30, details: 1});
      if (focus && focus !== context.id) query.set('focus', focus);
      let data = await api('/api/members?' + query);
      if (!active || group !== context) return;
      if (data.offset >= data.total && data.offset) {
        query.delete('focus');
        query.set('offset', Math.max(0, Math.floor((data.total - 1) / 30)) * 30);
        data = await api('/api/members?' + query);
        if (!active || group !== context) return;
      }
      if (!initial) collect();
      const pageIds = data.items.map(r => r.id), previous = new Map(rows.map((r, i) => [r.id, {row: r, base: baseline[i]}]));
      const kept = [...previous.values()].filter(v => v.row.id === context.id || pageIds.includes(v.row.id) || JSON.stringify(v.row) !== JSON.stringify(v.base));
      for (const r of data.items)
        if (!previous.has(r.id)) {
          const row = normalizeMedia(r);
          kept.push({row, base: clone(row)});
        }
      rows = kept.map(v => v.row);
      baseline = kept.map(v => v.base);
      context.pageIds = pageIds;
      context.total = data.total;
      listPage = Math.floor(data.offset / 30);
      index = rows.findIndex(r => r.id === (focus || (initial ? context.id : pageIds[0]) || context.id));
      if (index < 0) index = 0;
    } finally {
      if (group === context) groupLoading = false;
      if (!initial && active && group === context) render();
    }
  }

  function collect() {
    if (batchMode || !active || !current()) return;
    const r = current();
    const directory = host.querySelector('#editor-subdir');
    if (directory) subdir = directory.value;
    const mode = host.querySelector('#editor-group-mode');
    if (mode) groupMode = mode.value;
    const group = host.querySelector('#editor-group-name');
    if (group) groupName = group.value;
    for (const name of ['alias', 'description', 'notes', 'original_name', 'introduction', 'name']) {
      const input = host.querySelector(`[data-field="${name}"]`);
      if (input) r[name] = input.value;
    }
    const aliases = host.querySelector('[data-field=aliases]');
    if (aliases) r.aliases = aliases.value.split(/[\n,，]/).map(v => v.trim()).filter(Boolean);
    const published = host.querySelector('[data-field=published_at]');
    if (published && published.value !== publishedInput(r.published_at))
      r.published_at = published.value ? new Date(published.value).toISOString() : null;
    const favorite = host.querySelector('[data-field="favorite"]');
    if (favorite) r.favorite = favorite.checked;
    const links = host.querySelector('#editor-links');
    if (links) r.links = readLinks(links);
    const platforms = host.querySelector('[data-field="platforms"]');
    if (platforms) r.platforms = platforms.value.split(/[,，]/).map(v => v.trim()).filter(Boolean);
    const hidden = host.querySelector('[data-field="cover_hidden"]');
    if (hidden) r.cover_hidden = hidden.checked;
  }

  async function open(params) {
    const version = ++openVersion;
    let draft;
    active = true;
    uid = params.get('upload');
    aid = Number(params.get('author')) || null;
    if (batchMode && (uid || aid || params.has('new-author'))) throw new Error('请从媒体库选择作品后打标。');
    group = null;
    batchRows = null;
    groupLoading = false;
    captured = false;
    ai.reset();
    settingsTagKey = null;
    index = tagPage = authorPage = listPage = 0;
    subdir = tagQuery = authorQuery = '';
    folder = '/';
    category = null;
    taxonomy = new Map();
    groupMode = 'individual';
    groupName = '';
    tags = meta().tags.map(t => ({...t, key: 't' + t.id}));
    authors = meta().authors.map(a => ({...a, key: 'a' + a.id}));
    originalTags = new Map(tags.map(t => [t.id, {name: t.name, category_name: t.category_name || '', aliases: [...(t.aliases || [])]}]));
    if (aid) {
      const profile = await api('/api/author-profile?id=' + aid);
      rows = [{...profile, platforms: profile.platforms.map(v => v.name)}];
    }
    else if (params.has('new-author')) {
      aid = -1;
      rows = [{name: '', introduction: '', links: [], platforms: [], aliases: [], cover_media_id: null}];
    }
    else if (uid) {
      const data = await api('/api/editor/upload', {upload_id: uid});
      draft = data.draft;
      incomplete = !!data.incomplete;
      rows = data.items;
      captured = data.captured;
      groupMode = data.group_mode;
      groupName = data.group_name;
      includeExisting = !data.captured;
    }
    else {
      const ids = (params.get('ids') || '').split(',').map(Number).filter(Boolean);
      const data = await api('/api/selection', {ids});
      if (version !== openVersion) return;
      rows = data.items;
    }
    if (!uid && !rows.length) throw new Error('没有可编辑媒体');
    if (!aid) for (const r of rows) normalizeMedia(r);
    if (!batchMode && !aid && !uid && rows.length === 1) {
      const selected = rows[0], gid = Number(params.get('group')) || (selected.media_type === 'group' ? selected.id : selected.group_id);
      if (gid) {
        const root = selected.id === gid ? selected : normalizeMedia(await api('/api/detail?id=' + gid));
        group = {id: gid, total: root.member_count, pageIds: []};
        rows = selected.id === gid ? [root] : [root, selected];
        baseline = clone(rows);
        await loadGroupPage(0, selected.id, true);
      }
    }
    if (version !== openVersion) return;
    if (batchMode) batchRows = rows.slice();
    baseline = clone(rows);
    if (draft) restoreDraft(draft);
    dirty((!!uid && rows.length > 0) || aid === -1);
    if (!aid) ai.startSession(batchRows ? 'batch' : 'current');
    if (draft?.reviews) ai.restoreReviews(draft.reviews);
    if (workbench) {
      await workbench.open(batchRows);
      return;
    }
    render(params.get('tool') === 'ai' ? 'editor-ai-tool' : null);
  }

  function categories() {
    return [...new Set([...meta().categories.map(c => c.name), ...tags.map(t => t.category_name || '')])].filter(Boolean).sort((a, b) => a.localeCompare(b));
  }

  function fitSidebar() {
    if (!active || aid || !host.isConnected) return;
    const layout = host.querySelector('.media-editor-layout');
    if (!layout) return;
    // Measure the grid's normal position. The sticky sidebar can sit lower as the page scrolls.
    const top = Math.max(0, Math.ceil(layout.getBoundingClientRect().top));
    layout.style.setProperty('--editor-grid-top', top + 'px');
    const heading = host.querySelector('.editor-heading');
    if (heading)
      layout.style.setProperty('--editor-sticky-top', (heading.offsetHeight + 8) + 'px');
  }

  const headingObserver = new ResizeObserver(fitSidebar);
  window.addEventListener('resize', fitSidebar);
  window.addEventListener('scroll', fitSidebar, {passive: true});

  function bindPreview(preview) {
    addPlaybackOptions(preview, fail);
    const video = uid && preview?.querySelector('video');
    if (!video) return;
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.className = 'import-video-retry';
    retry.title = '重试视频预览';
    retry.setAttribute('aria-label', retry.title);
    retry.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 5v5h-5M20 10a8 8 0 1 0 .2 4"/></svg>';
    retry.onclick = () => reloadMedia(video);

    function updateRetry() {
      const ready = !video.error && video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA;
      if (ready && document.activeElement === retry) video.focus({preventScroll: true});
      retry.hidden = ready;
    }

    for (const event of ['loadstart', 'emptied', 'loadeddata', 'error'])
      video.addEventListener(event, updateRetry);
    updateRetry();
    preview.append(retry);
  }

  function render(openTool = host.querySelector('.editor-tools > details[id][open]')?.id) {
    headingObserver.disconnect();
    host.hidden = false;
    if (uid && !rows.length) {
      host.innerHTML = `<div class="editor-heading"><h2>没有待导入的媒体</h2><span class="toolbar-spacer"></span>${b('暂时离开', 'suspend')}${b('返回', 'cancel')}</div><p class="hint">返回后可以重新选择文件。</p>`;
      afterRender();
      host.querySelector('[data-editor=cancel]').focus({preventScroll: true});
      return;
    }
    const actions = b(uid ? '取消本次导入' : '取消并返回', 'cancel') +
      b(uid ? '确认导入' : '保存修改', 'save', aid ? 'id="editor-save"' : 'id="editor-save" data-tag-write');
    const toolbar = uid ? b('暂时离开', 'suspend') + b(handoffLabel(), 'handoff') +
      `<div class="import-decisions">${actions}</div>` : actions;
    host.innerHTML = `<div class="editor-heading"><h2>${aid ? '发布者资料' : uid ? '导入媒体' : group ? '编辑组与成员' : '编辑媒体'}${group ? ' · ' + group.total + ' 项成员' : rows.length > 1 ? ' · ' + rows.length + ' 项' : ''}</h2><span class="toolbar-spacer"></span>${toolbar}</div>${aid ? authorForm() : mediaLayout()}`;
    if (uid && incomplete)
      host.querySelector('.editor-heading').insertAdjacentHTML('afterend',
        '<p role="status">上次上传中断，只恢复了已接收的文件。请核对列表，缺少的文件需另行导入。</p>');
    if (uid && rows.length > 1)
      host.querySelector('.editor-items[data-page-region]').insertAdjacentHTML(
        'afterbegin',
        `<label class="field"><span class="help-label">保存方式 ${hint("保存方式", "saveMode")}</span><select id="editor-group-mode" aria-label="保存方式"><option value="individual" ${groupMode === 'individual' ? 'selected' : ''}>作为独立媒体</option><option value="group" ${groupMode === 'group' ? 'selected' : ''}>组成一个组</option></select></label><label id="editor-group-name-field" class="field" ${groupMode === 'group' ? '' : 'hidden'}>组名称（选填）<input id="editor-group-name" maxlength="300" value="${esc(groupName)}"></label>`
      );
    if (!aid) {
      if (openTool) host.querySelector('.editor-tools > #' + openTool)?.setAttribute('open', '');
      ai.draw();
    }
    wireLinks(host.querySelector('#editor-links'), esc, () => {collect(); changed();});
    bindPreview(host.querySelector('.editor-preview'));
    if (!aid) {
      renderList();
      renderTags();
      renderAuthors();
      renderSelected();
      categoryInput(host.querySelector('#editor-new-category'), () => categories().map(name => ({name, color: meta().categories.find(c => c.name === name)?.color})));
    }
    afterRender();
    host.querySelector('[data-field]')?.focus({preventScroll: true});
    if (!aid) {
      for (const heading of document.querySelectorAll('.topbar,.page-heading,.editor-heading')) {
        headingObserver.observe(heading);
      }
      fitSidebar();
    }
  }

  function bulkPanel() {
    if (rows.length < 2) return '';
    const scope = group ? '仅作用于当前页成员，不含组本身。' : '作用于本次编辑的全部媒体；筛选文件夹后仅作用于该文件夹，不限于当前页。';
    return `<details class="editor-bulk" id="editor-bulk-tool" name="editor-tools"><summary><span class="editor-tool-title">批量整理</span> ${hint('批量整理', 'bulk', scope + HELP.bulk)}</summary>
      <div class="editor-bulk-actions">${b('追加当前标签', 'bulk-tags')}${b('移除当前标签', 'bulk-remove-tags')}${b('追加当前发布者', 'bulk-authors')}${b('移除当前发布者', 'bulk-remove-authors')}${b('应用当前备注', 'bulk-notes')}${b('应用当前收藏状态', 'bulk-favorite')}</div></details>`;
  }

  function editorTools() {
    if (localPhoneDraft())
      return '<div class="editor-tools"><p class="hint">文件暂存在手机。传到电脑待导入后，可接手草稿使用 AI 打标。</p>'+bulkPanel()+'</div>';
    return `<div class="editor-tools"><details id="editor-ai-tool" name="editor-tools"><summary><span class="editor-tool-title">AI 打标</span> ${hint('AI 打标', 'aiTagging', '选择模型和打标范围，审核建议后保存。图片和视频发送缩小预览，音频依据文字资料。')}<span class="ai-tool-status" hidden></span></summary><div id="ai-editor"></div></details>${bulkPanel()}</div>`;
  }

  function folderPicker(folders) {
    if (folders.length <= 1) return '';
    const options = folders.map(path =>
      `<option value="${esc(path)}" ${path === folder ? 'selected' : ''}>${esc(path || '根目录')}</option>`
    ).join('');
    return `<label class="field">文件夹<select id="editor-folder">` +
      `<option value="/" ${folder === '/' ? 'selected' : ''}>全部文件夹</option>${options}</select></label>`;
  }

  function editorSidebar(folders) {
    const heading = uid
      ? `<label class="field"><span class="help-label">库内目标子目录 ${hint("库内目标子目录", "subdir")}</span>` +
        `<input id="editor-subdir" value="${esc(subdir)}" placeholder="可留空"></label>`
      : `<label class="field">正在编辑<span>${group ? `组信息及 ${group.total} 项成员` : index + 1 + ' / ' + rows.length}</span></label>`;
    const picker = folderPicker(folders);
    const importHeading = uid
      ? `<div class="member-list-heading"><span class="help-label">导入列表 ${hint("导入列表", "importMembers")}</span>` +
        `<span>${index + 1} / ${rows.length}</span></div>`
      : '';
    return `<aside class="editor-sidebar"><div class="editor-items" data-page-region>` +
      heading + picker + importHeading +
      `<div id="member-selection" hidden>` +
      `<button class="button" type="button" data-editor="choose-members" aria-controls="editor-item-list">选择成员</button><small></small></div>` +
      `<div id="editor-item-list"></div><div id="editor-list-pages" class="compact-toolbar"></div></div>` +
      `${editorTools()}</aside>`;
  }

  function mediaCoverFields(r) {
    return `<details class="editor-cover"><summary>媒体封面</summary>` +
      `<div id="editor-cover-current">${r.cover_media_id ? '已选择封面 #' + r.cover_media_id : '使用默认封面'}</div>` +
      `<div class="compact-toolbar">` +
      `<input id="editor-cover-query" placeholder="搜索图片或动图" aria-label="搜索封面">` +
      `${b('查找', 'cover-search')}${b('清除封面', 'cover-clear')}</div>` +
      `<label class="check-label"><input type="checkbox" data-field="cover_hidden" ${r.cover_hidden ? 'checked' : ''}>在媒体库中隐藏封面条目 ${hint("隐藏封面图片", "hideCover")}</label>` +
      `<div id="editor-cover-results"></div></details>`;
  }

  function mediaFields(r, previewPanel) {
    return `<section class="editor-content">${previewPanel}` +
      `<label class="field">显示别名<input data-field="alias" maxlength="300" value="${esc(r.alias || '')}"></label>` +
      `<label class="field"><span class="help-label">文件显示名称 ${hint("文件显示名称", "emptyTitle")}</span>` +
      `<input data-field="original_name" maxlength="300" value="${esc(r.original_name || '')}"></label>` +
      `<label class="field"><span class="help-label">上传时间 ${hint("上传时间", "publishedAt")}</span>` +
      `<input type="datetime-local" data-field="published_at" value="${publishedInput(r.published_at)}"><small>${esc(publishedText(r.published_at))}</small></label>` +
      `<label class="field"><span class="help-label">作品简介 ${hint("作品简介", "description")}</span>` +
      `<textarea data-field="description" rows="7" maxlength="100000">${esc(r.description || '')}</textarea></label>` +
      `<label class="field"><span class="help-label">个人备注 ${hint("个人备注", "notes")}</span>` +
      `<textarea data-field="notes" rows="4" maxlength="100000">${esc(r.notes || '')}</textarea></label>` +
      `<label class="check-label"><input type="checkbox" data-field="favorite" ${r.favorite ? 'checked' : ''}>收藏</label>` +
      `<h3>媒体来源链接</h3><div id="editor-links">${linkFields(r.links, esc)}</div>` +
      (uid ? '' : mediaCoverFields(r)) +
      `<div id="editor-current-tags"></div><div id="editor-current-authors"></div></section>`;
  }

  function editorOptions() {
    return `<aside class="editor-options"><section data-page-region>
      <div class="quick-tag-heading"><h3>标签</h3><span class="feature-help">
        ${b(phone?'快速打标':'快速打标 <kbd>F2</kbd>', 'quick-tags', 'aria-keyshortcuts="F2"')}
        ${hint('快速打标','quickTags','可用名称、拼音或首字母搜索。按 ↑ ↓ 选择，回车或点候选即可为当前媒体添加或移除标签，保存后生效。')}</span></div>
      <p class="hint">拖动标签边缘到目标分类即可移动。按住 Shift 拖动已选标签，可以一起移动当前媒体的全部标签。保存后，分类变更会影响所有使用这些标签的媒体。</p>
      <input id="editor-tag-query" type="search" value="${esc(tagQuery)}" placeholder="搜索已有标签，支持拼音和首字母" aria-label="搜索已有标签">
      <div id="editor-categories"></div><div id="editor-tags"></div><div id="editor-tag-pages" class="compact-toolbar"></div><details class="editor-tag-settings"><summary>标签设置 ${hint("标签设置", "tagSettings", "重命名、分类、同类名称、合并和删除操作会影响所有使用该标签的作品，保存编辑页后生效。")}</summary><label class="field"><span class="help-label">选择要设置的标签 ${hint("选择要设置的标签", "tagSettings", "列表跟随上方的搜索结果；清空搜索后显示所选分类的标签。可在列表里按标签名、同类名称、拼音或首字母继续查找。")}</span><select id="editor-setting-tag" data-search-placeholder="搜索标签" aria-label="选择要设置的标签"></select></label><div class="compact-toolbar">${b("重命名", "tag-rename")}${b("合并标签", "tag-merge")}${b("同类名称", "tag-aliases")}${b("删除标签", "tag-delete")}</div></details>
      <div class="compact-toolbar"><input id="editor-new-tag" placeholder="新标签名称" aria-label="新标签名称" maxlength="300"></div>
      <div class="compact-toolbar"><input id="editor-new-category" placeholder="选择或输入分类，留空为未分类" aria-label="新标签分类" maxlength="300">${b('添加', 'new-tag')}</div>
      <span class="hint" id="editor-tag-status" role="status"></span></section>` +
      `<section data-page-region><h3>发布者</h3>` +
      `<input id="editor-author-query" type="search" value="${esc(authorQuery)}" placeholder="搜索已有发布者" aria-label="搜索已有发布者">` +
      `<div id="editor-authors"></div><div id="editor-author-pages" class="compact-toolbar"></div>` +
      `<div class="compact-toolbar"><input id="editor-new-author" placeholder="新发布者名称" maxlength="300">${b('添加', 'new-author')}</div></section></aside>`;
  }

  function mediaLayout() {
    const r = current();
    const source = uid ? '/staged/' + uid + '/' + r.file.split('/').map(encodeURIComponent).join('/') : '/media/' + r.id;
    const preview = r.missing ? '<p class="hint">原文件待重新定位</p>' : previewMarkup(r, source, esc(r.alias || r.original_name)) || '<p class="hint">组信息 · 在左侧选择成员可逐项编辑</p>';
    // A background batch needs its tags before the user opens its local preview.
    const previewMedia = `<div class="editor-preview">${uid && !host.isConnected ? '<template>' + preview + '</template>' : preview}</div>`;
    const removeControl = uid ? b('从本次导入移除', 'remove-item')
      : `<div class="feature-help">${b(r.remove_from_group ? '撤销移出' : '从组中移出', 'detach-member')}${hint('从组中移出', 'editGroupMembers')}</div>`;
    const previewPanel = uid || r.group_id
      ? `<div class="import-preview-header"><span title="${esc(r.file || r.original_name)}">${esc(uid ? r.file.split('/').pop() : r.original_name)}</span>${removeControl}</div>${previewMedia}${r.width ? `<p class="hint">${r.width} × ${r.height}</p>` : ''}`
      : `${previewMedia}<p class="hint">${[r.width && `${r.width} × ${r.height}`, esc(r.original_name || '')].filter(Boolean).join(' · ')}</p>`;
    const folders = [...new Set(rows.map(r => (r.file || '').split('/').slice(0, -1).join('/')))];
    return `<div class="media-editor-layout">` +
      editorSidebar(folders) +
      mediaFields(r, previewPanel) +
      editorOptions() +
      `</div>`;
  }

  function authorForm() {
    const r = current();
    return `<div class="author-editor-form">` +
      `${r.has_avatar ? `<img class="editor-author-avatar" src="/author-avatar/${r.id}" alt="发布者头像">` : ""}` +
      `<label class="field">发布者名称<input data-field="name" value="${esc(r.name)}" maxlength="300" required></label>` +
      `<label class="field"><span class="help-label">发布者别名 ${hint("发布者别名", "authorAliases")}</span>` +
      `<textarea data-field="aliases" rows="4" maxlength="100000">${esc((r.aliases || []).join('\n'))}</textarea></label>` +
      `<label class="field">发布者介绍<textarea data-field="introduction" rows="8">${esc(r.introduction || '')}</textarea></label>` +
      `<label class="field">活跃网站 / 平台（逗号分隔）<input data-field="platforms" value="${esc(r.platforms.join(', '))}"></label>` +
      `<h3>发布者主页 / 作品展示链接</h3><div id="editor-links">${linkFields(r.links, esc)}</div>` +
      `<details class="editor-cover"><summary>发布者展示封面</summary>` +
      `<div id="editor-cover-current">${r.cover_media_id ? '已选择封面 #' + r.cover_media_id : '自动使用发布者作品'}</div>` +
      `<div class="compact-toolbar">` +
      `<input id="editor-cover-query" placeholder="搜索图片或动图" aria-label="搜索封面">` +
      `${b('查找', 'cover-search')}${b('清除封面', 'cover-clear')}</div>` +
      `<div id="editor-cover-results"></div></details></div>`;
  }

  function showListPage(page) {
    collect();
    listPage = page;
    if (uid) {
      const visible = affected().slice(page * 30, page * 30 + 30);
      if (visible.length && !visible.includes(current())) {
        index = rows.indexOf(visible[0]);
        render();
        return;
      }
    }
    renderList();
  }

  function renderList() {
    const filtered = group ? [rows.find(r => r.id === group.id), ...group.pageIds.map(id => rows.find(r => r.id === id)).filter(Boolean)] : affected();
    const count = group ? group.total : filtered.length;
    if (!group) listPage = Math.max(0, Math.min(listPage, Math.ceil(count / 30) - 1));
    const visible = group ? filtered : filtered.slice(listPage * 30, listPage * 30 + 30);
    const canChoose = group || uid && groupMode === 'group' && !localPhoneDraft();
    const mode = host.querySelector('#member-selection');
    mode.hidden = !canChoose;
    mode.querySelector('button').textContent = ai.choosingMembers ? '完成选择' : '选择成员';
    mode.querySelector('button').setAttribute('aria-pressed', String(ai.choosingMembers));
    mode.querySelector('small').textContent = ai.selectedCount ? '已选 ' + ai.selectedCount + ' 项' : '';
    host.querySelector('#editor-item-list').innerHTML = visible.map(r => {
      const position = rows.indexOf(r), selected = r === current();
      const name = esc(r.alias || r.original_name);
      const thumb = !uid && r.media_type !== 'group' ? `<img src="/thumb/${r.id}" alt="" loading="lazy">` : '';
      const selectable = canChoose && ai.choosingMembers && r.media_type !== 'group';
      const check = selectable ? `<div class="ai-member"><input type="checkbox" data-ai-member="${position}" aria-label="勾选 ${name || `第 ${position + 1} 项`} 打标" ${ai.isSelected(r) ? 'checked' : ''}>` : '';
      return `${check}<button type="button" class="editor-item${selected ? ' active' : ''}" data-editor="item" data-index="${position}" data-media-id="${r.id || ''}" aria-current="${selected}" aria-label="${name || `第 ${position + 1} 项`}" title="${name}">
          ${uid ? `<small class="member-number">${position + 1}</small>` : thumb}
          <span class="member-copy"><span class="member-name">${group && r.id === group.id ? (name ? '组信息 · ' : '组信息') : ''}${name}</span>
            ${uid && r.alias && r.alias !== r.original_name ? `<small class="member-filename">${esc(r.original_name)}</small>` : ''}
            ${uid && r.in_library ? '<strong class="member-existing">库中已有</strong>' : ''}</span>
          ${r.remove_from_group ? '<small class="member-pending">待移出</small>' : ''}
        </button>${selectable ? '</div>' : ''}`;
    }).join('');
    host.querySelector('#editor-list-pages').innerHTML = pagination(listPage, Math.ceil(count / 30), 'data-editor="list-page"', group ? '组成员' : '编辑列表', groupLoading);
  }

  function settingOption(tag) {
    const categoryName = tag.category_name || '';
    const option = new Option(tag.name, tag.key);
    option.title = categoryName || '未分类';
    option.dataset.categoryName = categoryName;
    option.dataset.categoryColor = meta().categories.find(c => c.name === categoryName)?.color || '';
    return option;
  }

  function settingTagOptions(candidates, keyword, selectedKey) {
    const matches = searchTags(candidates, foldTagQuery(keyword));
    return {
      count: matches.length,
      optionAt: index => settingOption(matches[index]),
      selectedIndex: selectedKey ? matches.findIndex(tag => tag.key === selectedKey) : -1,
    };
  }

  function renderTags() {
    host.querySelector('#editor-tag-status').textContent = '';
    const cats = categories();
    host.querySelector('#editor-categories').innerHTML = [[null, '全部'], ['', '未分类'], ...cats.map(c => [c, c])].map(([value, label]) => `<button type="button" class="category-drop ${category === value ? 'active' : ''}" data-category-filter ${value !== null ? `data-drop-category="${esc(value)}"` : ''}>${value === null ? '' : categoryMark(value, meta().categories.find(c => c.name === value)?.color, esc)}${esc(label)} <small>${tags.filter(t => inTagCategory(t, value)).length}</small></button>`).join('');
    const candidates = category === null ? tags : tags.filter(t => inTagCategory(t, category));
    const filtered = searchTags(candidates, foldTagQuery(tagQuery));
    tagPage = Math.max(0, Math.min(tagPage, Math.ceil(filtered.length / 60) - 1));
    const visible = filtered.slice(tagPage * 60, tagPage * 60 + 60);
    host.querySelector('#editor-tags').innerHTML = visible.map(t => `<button type="button" class="tag-chip draggable-tag ${current().tags.includes(t.key) ? 'selected' : ''}" draggable="true" data-pick-tag="${t.key}" aria-pressed="${current().tags.includes(t.key)}" title="${esc([t.category_name || '未分类', ...(t.aliases || [])].join(' · '))}">${tagMark({...t, category_color: meta().categories.find(c => c.name === t.category_name)?.color}, esc)}<span class="editor-tag-name" draggable="false">${esc(t.name)}</span></button>`).join('') || '<p class="hint">没有匹配的标签</p>';
    const setting = host.querySelector('#editor-setting-tag');
    const settingsTag = filtered.find(tag => tag.key === settingsTagKey);
    settingsTagKey = settingsTag?.key ?? null;
    const selected = settingsTag || visible.find(tag => tag.key === setting.value) || visible[0];
    setting.replaceChildren(...(selected ? [settingOption(selected)] : []));
    setOptionSource(setting, (keyword, selectedKey) => settingTagOptions(filtered, keyword, selectedKey));
    for (const button of host.querySelectorAll('.editor-tag-settings [data-editor]'))
      button.disabled = !selected;
    host.querySelector('#editor-tag-pages').innerHTML = pagination(tagPage, Math.ceil(filtered.length / 60), 'data-editor="tags-page"', '标签候选') + `<span>${filtered.length} 项</span>`;
  }

  function renderAuthors() {
    const filtered = authors.filter(a => [a.name, ...(a.aliases || [])].some(n => fold(n).includes(fold(authorQuery))));
    authorPage = Math.max(0, Math.min(authorPage, Math.ceil(filtered.length / 60) - 1));
    host.querySelector('#editor-authors').innerHTML = filtered.slice(authorPage * 60, authorPage * 60 + 60).map(a => `<button type="button" class="tag-chip ${current().authors.includes(a.key) ? 'selected' : ''}" data-pick-author="${a.key}" aria-pressed="${current().authors.includes(a.key)}">${esc(a.name)}</button>`).join('') || '<p class="hint">没有匹配的发布者</p>';
    host.querySelector('#editor-author-pages').innerHTML = pagination(authorPage, Math.ceil(filtered.length / 60), 'data-editor="authors-page"', '发布者候选') + `<span>${filtered.length} 项</span>`;
  }

  function renderSelected() {
    host.querySelector('#editor-current-tags').innerHTML = '<h3>当前标签</h3>' + current().tags.map(k => `<button class="tag-chip selected draggable-tag" draggable="true" type="button" data-pick-tag="${k}">${tagMark({
      ...tags.find(t => t.key === k),
      category_color: meta().categories.find(c => c.name === tags.find(t => t.key === k)?.category_name)?.color
    }, esc)}<span class="editor-tag-name" draggable="false">${esc(tags.find(t => t.key === k)?.name)}</span> ×</button>`).join('');
    const suggested=host.querySelector('#editor-current-tags');
    suggested.parentElement.querySelector('[data-publisher-hints]')?.remove();
    const advice=publisherHints(meta().library_id,current(),tags,authors,esc);
    if(advice)suggested.insertAdjacentHTML('afterend','<div data-publisher-hints>'+advice+'</div>');
    host.querySelector('#editor-current-authors').innerHTML = '<h3>当前发布者</h3>' + current().authors.map(k => {
      const a = authors.find(a => a.key === k);
      return `${a?.avatar_preview ? `<img class="editor-author-avatar" src="${esc(a.avatar_preview)}" alt="发布者头像">` : ""}<button class="tag-chip selected" type="button" data-pick-author="${k}">${esc(a?.name)} ×</button>${a?.platforms?.length ? `<span class="tag-chip">${esc(a.platforms.join("、"))}</span>` : ""}${linkList(a?.links, esc)}`;
    }).join('');
  }

  function stageTag(tag) {
    if (!tag.id) return;
    const old = originalTags.get(tag.id) || meta().tags.find(t => t.id === tag.id), change = {id: tag.id};
    if (!old) throw new Error('库中已找不到标签「' + tag.name + '」，请核对后再编辑。');
    if (old.name !== tag.name) change.name = tag.name;
    if ((old.category_name || '') !== (tag.category_name || '')) change.category_name = tag.category_name || '';
    if (change.category_name && tag.reviewedCategory === change.category_name) change.reviewed_move = true;
    if (tag.aliasesEdited && (change.name || JSON.stringify(old.aliases || []) !== JSON.stringify(tag.aliases || []))) change.aliases = tag.aliases || [];
    if (tag.merge_ids?.length) {
      change.merge_ids = tag.merge_ids;
      change.aliases = tag.aliases || [];
    }
    if (Object.keys(change).length > 1) taxonomy.set(tag.id, change);
    else taxonomy.delete(tag.id);
  }

  function moveTags(keys, target) {
    const moving = tags.filter(tag => keys.has(tag.key) && (tag.category_name || '') !== target);
    if (!moving.length) return;
    for (const tag of moving) {
      tag.category_name = target;
      stageTag(tag);
    }
    changed();
    if (!ai.applying) {
      if (!batchMode) {
        renderTags();
        renderSelected();
      }
      ai.draw();
    }
  }

  function addTag() {
    const input = host.querySelector('#editor-new-tag');
    const status = host.querySelector('#editor-tag-status');
    const name = input.value.trim();
    if (!name) {
      status.textContent = '请先填写标签名称。';
      input.focus();
      return;
    }
    const categoryName = host.querySelector('#editor-new-category').value.trim();
    let tag = findTagForCategory(tags, name, categoryName);
    if (!tag) {
      tag = {name, category_name: categoryName, key: key('t', {})};
      tags.push(tag);
    }
    const label = '“' + tag.name + '”（' + (tag.category_name || '未分类') + '）';
    if (current().tags.includes(tag.key)) {
      status.textContent = label + '已在当前标签中。';
    } else {
      current().tags.push(tag.key);
      changed();
      renderTags();
      renderSelected();
      status.textContent = '已添加' + label + '，保存后生效。';
    }
    input.value = '';
    input.focus({preventScroll: true});
  }

  function renameTag(tag) {
    if (!tag) throw new Error('请先选择标签');
    const ruleNote = tag.has_alias_rule ? '原名称会保留为同类名称。' : '';
    modal(
      '重命名标签',
      `<p>当前标签：<strong>${esc(tag.name)}</strong>（${esc(tag.category_name || '未分类')}）</p><label class="field">新名称<input id="editor-rename-tag" required maxlength="300" value="${esc(tag.name)}"></label><p>保存编辑页后，所有使用这个标签的作品都会显示新名称。${ruleNote}</p>`,
      () => {
        const name = document.querySelector('#editor-rename-tag').value.trim();
        if (!name || name.length > 300) throw new Error('标签名称不能为空且不能超过300字符');
        if (name === tag.name) {
          closeModal(false);
          return;
        }
        const conflict = tags.some(t => t !== tag && ((t.name === name && inTagCategory(t, tag.category_name || '')) ||
          (t.has_alias_rule && tagMatches(t, name)) || (tag.has_alias_rule && fold(t.name) === fold(name))));
        if (conflict) throw new Error('新名称已被占用，作品保留原有标签。请换一个名称，或使用「合并标签」。');
        if (tag.has_alias_rule) {
          // Only names that were part of the rule before this draft rename become aliases.
          const names = tag.namesBeforeRename || [...(tag.aliases || []), tag.name];
          const aliases = names.filter(n => fold(n) !== fold(name));
          if (aliases.length > 1000) throw new Error('改名后同类名称超过1000项，请先移除部分名称');
          tag.namesBeforeRename = names;
          tag.aliases = aliases;
        }
        collect();
        tag.name = name;
        settingsTagKey = tag.key;
        stageTag(tag);
        changed();
        closeModal(false);
        renderTags();
        renderSelected();
        ai.draw();
      },
      '应用到编辑页',
      null,
      {topic: 'tagRename', text: '重命名会更新所有关联作品上的标签名称。点击「应用到编辑页」后，还需保存编辑页才生效。'}
    );
    document.querySelector('#editor-rename-tag').select();
  }

  function deleteTag(tag) {
    if (!tag) throw new Error('请先选择标签');
    modal(
      '确认删除标签',
      `<p>删除共享标签“${esc(tag.name)}”及其同类名称规则，会从所有使用它的媒体中移除该标签，不会删除媒体文件。</p><p>${tag.id ? `当前关联 ${Number(tag.usage_count) || 0} 份媒体。` : ''}确认后先记入草稿，保存编辑页后生效；取消编辑不会删除。</p>`,
      () => {
        collect();
        for (const id of [...(tag.id ? [tag.id] : []), ...(tag.merge_ids || [])])
          taxonomy.set(id, {id, delete: true});
        tags = tags.filter(t => t !== tag);
        for (const r of rows) r.tags = r.tags.filter(k => k !== tag.key);
        changed();
        closeModal(false);
        renderTags();
        renderSelected();
      },
      '确认删除标签',
      null,
      {topic: 'tagDelete', text: HELP.tagDelete + ' 确认后先记入草稿，保存编辑页才生效。'}
    );
  }

  function aliasPlan(tag, values) {
    return tagAliasPlan(tags, tag, values);
  }

  function applyTagPlan(tag, plan, name = tag.name) {
    if (plan.names.length > 1000) throw new Error('合并后的同类名称超过1000项');
    for (const change of taxonomy.values())
      if (change.delete && [meta().tags.find(t => t.id === change.id)?.name].some(n => n && [name, ...plan.names].some(v => fold(v) === fold(n)))) throw new Error('该名称对应的标签已在草稿中删除，请取消编辑后重新整理');
    collect();
    delete tag.namesBeforeRename;
    tag.name = name;
    tag.aliases = plan.names;
    tag.aliasesEdited = true;
    tag.has_alias_rule = plan.names.length > 0;
    tag.merge_ids = [...new Set([...(tag.merge_ids || []), ...plan.sources.flatMap(t => [...(t.id ? [t.id] : []), ...(t.merge_ids || [])])])];
    const keys = new Set(plan.sources.map(t => t.key));
    for (const r of rows) {
      r.tags = [...new Set(r.tags.map(k => keys.has(k) ? tag.key : k))];
      const approved = approvedImportTags.get(r);
      if (approved)
        for (const k of keys)
          if (approved.add.delete(k)) approved.add.add(tag.key);
    }
    if (group && tag.id)
      for (const r of baseline) r.tags = [...new Set(r.tags.map(k => keys.has(k) ? tag.key : k))];
    for (const t of plan.sources) if (t.id) taxonomy.delete(t.id);
    tags = tags.filter(t => !plan.sources.includes(t));
    if (!tag.id && !rows.some(r => r.tags.includes(tag.key))) current().tags.push(tag.key);
    stageTag(tag);
    changed();
    if (!ai.applying) closeModal(false);
    if (!batchMode) {
      renderTags();
      renderSelected();
    }
  }

  function editAliases(tag) {
    if (!tag) throw new Error('请先选择标签');
    const read = () => document.querySelector('#editor-tag-aliases').value.split(/[\n,，]/).map(v => v.trim()).filter(Boolean);
    modal(
      '设置同类名称',
      `<p>统一使用主标签：<strong>${esc(tag.name)}</strong>（${esc(tag.category_name || '未分类')}）</p><label class="field">同类名称<textarea id="editor-tag-aliases" rows="6" maxlength="100000">${esc((tag.aliases || []).join('\n'))}</textarea></label><p id="editor-alias-preview"></p>`,
      () => {
        const values = read();
        if (values.some(v => v.length > 300) || values.length > 1000) throw new Error('同类名称最多1000个，每个不超过300字符');
        const plan = aliasPlan(tag, values);
        if (plan.names.length > 1000) throw new Error('合并后的同类名称超过1000项');
        applyTagPlan(tag, plan);
      },
      '确认同类名称',
      null,
      {topic: 'aliases', text: HELP.aliases + ' 修改随编辑页保存生效。'}
    );
    const preview = () => {
      const plan = aliasPlan(tag, read());
      document.querySelector('#editor-alias-preview').textContent = plan.sources.length ? '将合并标签：' + plan.sources.map(t => t.name + '（' + (t.category_name || '未分类') + '）').join('、') : '没有需要合并的已有标签。';
    };
    document.querySelector('#editor-tag-aliases').addEventListener('input', preview);
    preview();
  }

  function comparison() {
    const names = {
      name: '发布者名称', aliases: '发布者别名（已有同名发布者将合并）', introduction: '发布者介绍', platforms: '活跃平台',
      alias: '显示别名', original_name: '文件显示名称', description: '作品简介', published_at: '上传时间',
      notes: '个人备注', favorite: '收藏', tags: '标签', authors: '发布者', links: '链接',
      cover_media_id: '封面', cover_hidden: '隐藏封面'
    };
    const show = (field, value) => {
      if (field === 'tags')
        return (value || []).map(k => tags.find(t => t.key === k)?.name || meta().tags.find(t => 't' + t.id === k)?.name || '（草稿标签）').join('、');
      if (field === 'authors')
        return (value || []).map(k => {
          const a = authors.find(a => a.key === k);
          return a?.name + (a?.platforms?.length ? ' · ' + a.platforms.join('、') : '') + (a?.links?.length ? '\n' + a.links.map(v => (v.alias || '主页') + '：' + v.url).join('\n') : '');
        }).join('\n');
      if (field === 'links') return (value || []).map(v => (v.alias ? v.alias + '：' : '') + v.url).join('\n');
      if (typeof value === 'boolean' || field === 'favorite') return value ? '是' : '否';
      return Array.isArray(value) ? value.join('、') : String(value ?? '');
    };
    let changes = [];
    for (const r of rows.filter(r => r.remove_from_group)) {
      changes.push(`<tr><th>${esc(r.alias || r.original_name)}</th><td>组成员</td><td>从组中移出，保留为独立媒体</td></tr>`);
    }
    if (uid && rows.length > 1)
      changes.push(`<tr><th>保存方式</th><td>尚未导入</td><td>${groupMode === 'group' ? `组成一个组${groupName.trim() ? '：' + esc(groupName.trim()) : ''}<br>按左侧顺序排列，相同内容只占一页。创建新组需要至少两份尚未分组的不同媒体。
      <label class="check-label"><input type="checkbox" id="editor-include-existing" ${includeExisting ? 'checked' : ''}>把库中已有的独立媒体也加入本组</label>` : '作为独立媒体，不创建组'}</td></tr>`);
    for (let i = 0; i < rows.length; i++)
      for (const field of Object.keys(names)) {
        if (!(field in rows[i])) continue;
        const before = uid || aid === -1 ? undefined : baseline[i][field], after = rows[i][field];
        if (JSON.stringify(before) === JSON.stringify(after)) continue;
        changes.push(`<tr><th>${esc(rows.length > 1 ? (rows[i].alias || rows[i].original_name || `第 ${i + 1} 项`) + ' · ' : '')}${names[field]}</th><td><pre>${esc(show(field, before) || '（空）')}</pre></td><td><pre>${esc(show(field, after) || '（空）')}</pre></td></tr>`);
      }
    for (const change of taxonomy.values()) {
      const old = originalTags.get(change.id) || meta().tags.find(t => t.id === change.id) || {name: '#' + change.id};
      if ('name' in change)
        changes.push(`<tr><th>全库标签名称</th><td>${esc(old.name)}</td><td>${esc(change.name)}</td></tr>`);
      if (change.delete)
        changes.push(`<tr><th>删除共享标签</th><td>${esc(old.name)}</td><td>从全部媒体移除，并删除同类名称规则</td></tr>`);
      if ('category_name' in change)
        changes.push(`<tr><th>全库标签分类：${esc(old.name)}</th><td>${esc(old.category_name || '未分类')}</td><td>${esc(change.category_name || '未分类')}</td></tr>`);
      if ('aliases' in change)
        changes.push(`<tr><th>同类名称：${esc(old.name)}</th><td>${esc((old.aliases || []).join('、') || '（空）')}</td><td>${esc(change.aliases.join('、') || '（空）')}${change.merge_ids?.length ? `<br>合并：${esc(change.merge_ids.map(id => meta().tags.find(t => t.id === id)?.name || '#' + id).join('、'))}` : ''}<br>全部关联媒体统一使用“${esc(change.name || old.name)}”</td></tr>`);
    }
    const newTags = tags.filter(t => !t.id && rows.some(r => r.tags?.includes(t.key)));
    for (const t of newTags.filter(t => t.aliasesEdited))
      changes.push(`<tr><th>同类名称：${esc(t.name)}</th><td>新标签</td><td>${esc(t.aliases.join('、') || '（空）')}<br>全部关联媒体统一使用“${esc(t.name)}”</td></tr>`);
    const newAuthors = authors.filter(a => !a.id && rows.some(r => r.authors?.includes(a.key)));
    const newCats = [...new Set([...newTags.map(t => t.category_name), ...taxonomy.values()].map(v => typeof v === 'string' ? v : v?.category_name))].filter(v => v && !meta().categories.some(c => c.name === v));
    return {
      count: changes.length,
      html: `${uid ? `<p>将导入 ${rows.length} 份媒体。内容重复时保留原有整理资料，本次明确接受的 AI 标签增减会应用到已有媒体。</p>` : ''}${newCats.length ? `<p>将新建分类：${esc(newCats.join('、'))}</p>` : ''}${newTags.length ? `<p>将新建标签：${esc(newTags.map(t => t.name + '（' + (t.category_name || '未分类') + '）').join('、'))}</p>` : ''}${newAuthors.length ? `<p>将新建发布者：${esc(newAuthors.map(a => a.name).join('、'))}</p>` : ''}${newAuthors.some(a => a.platforms?.length) ? `<p>发布者活跃平台：${esc([...new Set(newAuthors.flatMap(a => a.platforms || []))].join('、'))}</p>` : ''}<div class="edit-diff-scroll"><table class="data-table edit-diff"><thead><tr><th>修改内容</th><th>修改前</th><th>修改后</th></tr></thead><tbody>${changes.join('')}</tbody></table></div>`
    };
  }

  async function submitEdits(body) {
    const submit = document.querySelector('#modal-submit');
    const onPhone = localPhoneDraft();
    const original = submit?.textContent;
    let timer, result;
    if (onPhone && submit) {
      submit.textContent = '正在连接电脑…';
      timer = setInterval(async () => {
        try {
          const {text} = await api('/phone/progress',{});
          if (timer && text) submit.textContent = text;
        } catch {}
      }, 600);
    }
    try {result = await api('/api/editor/save', body);}
    finally {
      if (timer) {
        clearInterval(timer);
        timer = null;
        submit.textContent = original;
      }
    }
    if (result.tag_conflicts) return result;
    for (; ;) {
      const task = result.finished || (await api('/api/tasks?id=' + encodeURIComponent(result.task_id))).items[0];
      if (!task) throw new Error('任务记录不可用，请在任务中心检查');
      if (task.recheck_import_tags && task.status === 'failed') return {recheck_import_tags: true};
      if (task.import_tag_overlap && task.status === 'failed') return {import_tag_overlap: task.import_tag_overlap};
      if (['failed', 'cancelled'].includes(task.status)) throw new Error(task.message);
      if (task.status === 'completed') {
        if (task.result?.failed?.length)
          throw new Error('部分文件导入失败，请返回检查并重试：' + task.result.failed.map(v => v.join('：')).join('；'));
        return task.result || {};
      }
      await new Promise(resolve => setTimeout(resolve, 250));
    }
  }

  async function commit() {
    if (busy) return;
    busy = true;
    host.setAttribute('aria-busy', 'true');
    let tagMap = {}, authorMap = {}, saveMessage = '';
    try {
      if (aid) {
        const r = current(), fields = ['name', 'introduction', 'cover_media_id', 'platforms', 'aliases', 'links'];
        const changed = fields.filter(k => JSON.stringify(r[k]) !== JSON.stringify(baseline[0][k]));
        const delta = Object.fromEntries(changed.map(k => [k, r[k]]));
        const expected = Object.fromEntries(changed.map(k => [k, baseline[0][k]]));
        const result = await api('/api/manage', {kind: 'author', id: aid > 0 ? aid : null, ...(aid > 0 ? {...delta, expected} : r)});
        authorMap = result.author_map || {};
      }
      else {
        if (uid) await flush();
        const body = uid ? importBody() : {
          items: rows.flatMap((row, i) => JSON.stringify(row) === JSON.stringify(baseline[i]) ? [] : [saveRow(row, baseline[i])]),
          taxonomy: [...taxonomy.values()].map(change => ({...change, expected: originalTags.get(change.id)}))
        };
        if (!body.items.length) body.items.push({id: rows[0].id});
        const result = uid ? await saveImport(body, originalTags, importSession, submitEdits, esc) : await submitEdits(body);
        tagMap = result.tag_map || {};
        learnAssignments(meta(),rows,baseline,tags,authors,!!uid);
        learnMerges(meta(),tagMap);
        saveMessage = result.group_message || '';
      }
      dirty(false);
      uid = null;
      return [tagMap, authorMap, saveMessage];
    } finally {
      busy = false;
      host.removeAttribute('aria-busy');
    }
  }

  async function save() {
    if (workspaceLocked() || busy || ai.applying || groupLoading || !rows.length || (batchMode && host.querySelector('#editor-save')?.disabled)) return;
    collect();
    const diff = comparison();
    if (!diff.count && !uid) {
      dirty(false);
      await finish(true);
      return;
    }
    const remaining = batchMode && ai.pendingCount;
    modal('确认保存修改', (remaining ? '<p>仅保存已接受的改动。返回媒体库后，剩余 ' + remaining + ' 条待审核建议将被丢弃。</p>' : '') + diff.html, async () => {
      if (busy) return;
      let result;
      try {result = await commit();}
      catch (error) {
        if (error instanceof ImportReviewPaused) {
          closeModal(false);
          return;
        }
        throw error;
      }
      closeModal(false);
      await finish(true, ...result);
    }, uid ? '确认导入' : '确认保存');
    document.querySelector('#editor-include-existing')?.addEventListener('change', event => {includeExisting = event.target.checked; changed();});
  }

  host.addEventListener('input', event => {
    if (batchMode || event.target.closest('#ai-editor,[data-ai-member]')) return;
    if (event.target.id === 'editor-tag-query') {
      tagQuery = event.target.value;
      tagPage = 0;
      renderTags();
      return;
    }
    if (event.target.id === 'editor-author-query') {
      authorQuery = event.target.value;
      authorPage = 0;
      renderAuthors();
      return;
    }
    if (event.target.id === 'editor-cover-query') return;
    collect();
    changed();
  });
  host.addEventListener('change', event => {
    if (batchMode || event.target.closest('#ai-editor,[data-ai-member]')) return;
    if (event.target.id === 'editor-setting-tag') {
      settingsTagKey = event.target.value;
      return;
    }
    if (event.target.id === 'editor-folder') {
      folder = event.target.value;
      showListPage(0);
      return;
    }
    collect();
    if (event.target.id === 'editor-group-mode') {
      host.querySelector('#editor-group-name-field').hidden = groupMode !== 'group';
      renderList();
      ai.draw();
    }
    changed();
  });
  host.addEventListener('pointerdown', event => {
    const node = event.target.closest('[data-pick-tag]');
    if (!node) return;
    const text = event.target.closest('.editor-tag-name');
    if (node.classList.contains('draggable-tag')) node.draggable = !text;
    if (text) node.focus({preventScroll: true});
  });
  host.addEventListener('keydown', event => {
    if (event.target.id === 'editor-new-tag' && event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      if (!busy && !groupLoading) addTag();
    }
  });

  function removeImportedRow(position, removed) {
    collect();
    const listScroll = host.querySelector('.editor-items[data-page-region]').scrollTop;
    ai.forget(removed);
    rows.splice(position, 1);
    baseline.splice(position, 1);
    let remaining = affected();
    if (!remaining.length) {
      folder = '/';
      remaining = rows;
    }
    // Pick the next member in the visible folder, falling back to the previous one.
    const next = rows.slice(position).find(inFolder) || remaining.at(-1);
    index = next ? rows.indexOf(next) : 0;
    listPage = Math.max(0, Math.floor(remaining.indexOf(next) / 30));
    if (rows.length < 2) groupMode = 'individual';
    dirty(rows.length > 0);
    if (rows.length) changed();
    render();
    const list = host.querySelector('.editor-items[data-page-region]');
    if (list) {
      list.scrollTop = listScroll;
      const target = list.querySelector('.editor-item.active') || list.querySelector('.editor-item');
      target?.focus({preventScroll: true});
    }
  }

  function mergeTagFromSettings() {
    tagMergeDialog({
      tags,
      source: tags.find(t => t.key === host.querySelector('#editor-setting-tag')?.value),
      modal, esc, staged: true,
      categories: () => categories().map(name => ({name})), categoryInput,
      onMerge: (target, plan) => {
        if (!target.key) {
          target.key = key('t', target);
          tags.push(target);
        }
        applyTagPlan(target, plan);
      }
    });
  }

  function selectMember(node) {
    collect();
    const listScroll = host.querySelector('.editor-items[data-page-region]').scrollTop;
    const subdir = host.querySelector('#editor-subdir')?.value;
    index = Number(node.dataset.index);
    if (uid) changed();
    render();
    host.querySelector('.editor-items[data-page-region]').scrollTop = listScroll;
    if (subdir !== undefined) host.querySelector('#editor-subdir').value = subdir;
  }

  function applyBulkAction(action) {
    collect();
    const field = action.replace('bulk-remove-', '').replace('bulk-', '');
    const value = clone(current()[field]);
    for (const r of affected()) {
      if (['tags', 'authors'].includes(field))
        r[field] = action.startsWith('bulk-remove-')
          ? r[field].filter(k => !value.includes(k))
          : [...new Set([...r[field], ...value])];
      else
        r[field] = value;
    }
    changed();
    renderList();
  }

  function addAuthor() {
    const input = host.querySelector('#editor-new-author');
    if (!input.value.trim()) return;
    const k = normalized({name: input.value.trim()}, 'a', authors);
    current().authors = [...new Set([...current().authors, k])];
    input.value = '';
    changed();
    renderAuthors();
    renderSelected();
  }

  function toggleTag(key) {
    if (busy || groupLoading || ai.applying || !active || !host.isConnected) return false;
    const row = current();
    row.tags = row.tags.includes(key) ? row.tags.filter(k => k !== key) : [...row.tags,key];
    changed();
    renderTags();
    renderSelected();
    return true;
  }

  function showQuickTags() {
    if (busy || groupLoading || ai.applying || !active || aid || batchMode || !rows.length ||
        !host.isConnected || document.querySelector('dialog[open]')) return;
    quickTags = openQuickTags({tags, row:current(), esc, toggle:toggleTag});
  }

  async function handleEditorClick(node) {
    if (busy || ai.applying || groupLoading) return;
    const selection = window.getSelection();
    if (node.dataset.pickTag && selection && !selection.isCollapsed && (node.contains(selection.anchorNode) || node.contains(selection.focusNode))) return;
    if (node.hasAttribute('data-category-filter')) {
      category = node.dataset.dropCategory ?? null;
      tagPage = 0;
      renderTags();
      return;
    }
    if (node.dataset.editor === 'quick-tags') return showQuickTags();
    if (node.dataset.pickTag) return toggleTag(node.dataset.pickTag);
    if (node.dataset.pickAuthor) {
      const k = node.dataset.pickAuthor, values = current().authors;
      current().authors = values.includes(k) ? values.filter(v => v !== k) : [...values, k];
      changed();
      renderAuthors();
      renderSelected();
      return;
    }
    if (node.dataset.coverId) {
      current().cover_media_id = Number(node.dataset.coverId);
      host.querySelector('#editor-cover-current').textContent = '已选择：' + node.dataset.coverName;
      changed();
      return;
    }

    const action = node.dataset.editor;
    if (!action) return;
    if (action === 'choose-members') {
      if (!ai.choosingMembers) host.querySelector('#editor-ai-tool').open = true;
      ai.chooseMembers(!ai.choosingMembers);
      return;
    }
    if (action === 'save') {
      await save();
      return;
    }
    if (action === 'handoff' && uid && !busy && !workspaceLocked()) {
      if (ai.running) throw new Error('请等待当前打标结束，或先停止打标再交接。');
      collect();
      const detail = localPhoneDraft()
        ? '把本批文件和编辑内容传到电脑待导入。电脑确认接收后，清理手机应用暂存，相册和文件原件不变。'
        : phone ? '保存当前草稿并交回电脑。可在电脑的待导入提示中继续。'
          : '保存当前草稿并释放编辑权。已配对手机可在「本机 → 电脑待导入」接手，电脑仍保留文件。';
      modal(handoffLabel(), '<p>'+detail+'</p><p>本次操作不会确认入库。</p>', async()=>{
        if(busy || workspaceLocked())return;
        busy=true;
        host.setAttribute('aria-busy','true');
        let result;
        try {
          draftPending=true;
          await flush();
          result=await api('/api/editor/handoff',{upload_id:uid});
          if(!result.pending && !result.finished)throw new Error('电脑尚未确认接收，请重试。');
          dirty(false);
          uid=null;
        } finally {
          busy=false;
          host.removeAttribute('aria-busy');
        }
        closeModal(false);
        await finish(true, {}, {}, result.finished ? '电脑已完成此前提交的导入。' :
          phone ? '已交给电脑，等待确认导入。' : '草稿已保存，可在手机「本机」接手。');
      },handoffLabel());
      return;
    }
    if (action === 'suspend') {
      await suspendImport();
      return;
    }
    if (action === 'cancel') {
      if (!workspaceLocked()) await finish(false);
      return;
    }

    if (action === 'detach-member' && !uid && current().group_id) {
      const r = current();
      if (r.remove_from_group) delete r.remove_from_group;
      else r.remove_from_group = r.group_id;
      node.textContent = r.remove_from_group ? '撤销移出' : '从组中移出';
      changed();
      renderList();
      return;
    }
    if (action === 'remove-item' && uid) {
      if (workspaceLocked()) return;
      const position = index, removed = current();
      busy = true;
      try {
        await flush();
        await api('/api/editor/remove-item', {upload_id: uid, file: removed.file});
        removeImportedRow(position, removed);
      } finally {
        busy = false;
      }
      return;
    }

    if (action === 'tag-rename') {
      renameTag(tags.find(t => t.key === host.querySelector('#editor-setting-tag')?.value));
      return;
    }
    if (action === 'tag-delete') {
      deleteTag(tags.find(t => t.key === (node.dataset.key || host.querySelector('#editor-setting-tag')?.value)));
      return;
    }
    if (action === 'tag-merge') {
      mergeTagFromSettings();
      return;
    }
    if (action === 'tag-aliases') {
      editAliases(tags.find(t => t.key === (node.dataset.key || host.querySelector('#editor-setting-tag')?.value)));
      return;
    }

    if (action === 'item') {
      selectMember(node);
      return;
    }
    if (action.startsWith('bulk-')) {
      applyBulkAction(action);
      return;
    }
    if (action === 'new-tag') {
      addTag();
      return;
    }
    if (action === 'new-author') {
      addAuthor();
      return;
    }

    if (action === 'cover-clear') {
      current().cover_media_id = null;
      host.querySelector('#editor-cover-current').textContent = '使用默认封面';
      changed();
      return;
    }
    if (action === 'cover-search') {
      const data = await api('/api/cover-candidates?' + new URLSearchParams({keyword: host.querySelector('#editor-cover-query').value, images_only: '1'}));
      host.querySelector('#editor-cover-results').innerHTML = data.items.map(r => `<button type="button" class="cover-option" data-cover-id="${r.id}" data-cover-name="${esc(r.alias || r.original_name)}"><img src="/thumb/${r.id}" alt="" loading="lazy">${esc(r.alias || r.original_name)}</button>`).join('') || '<p class="hint">没有匹配的封面</p>';
      return;
    }

    const page = Number(node.dataset.page);
    if (action === 'tags-page') {
      tagPage = page;
      renderTags();
    }
    if (action === 'authors-page') {
      authorPage = page;
      renderAuthors();
    }
    if (action === 'list-page') {
      if (group) await loadGroupPage(page);
      else showListPage(page);
    }
  }

  host.addEventListener('click', event => {
    const node = event.target.closest('button');
    if (!node || node.hasAttribute('data-lightbox')) return;
    event.stopPropagation();
    handleEditorClick(node).catch(fail);
  });
  host.addEventListener('dragstart', event => {
    const node = event.target.closest('[data-pick-tag]');
    if (!node || !node.draggable || event.target.closest('.editor-tag-name')) return;
    event.dataTransfer.setData(tagDragType, node.dataset.pickTag);
    event.dataTransfer.effectAllowed = 'move';
  });
  const dropTarget = '[data-drop-category], #editor-new-category';
  host.addEventListener('dragover', event => {
    if (event.target.closest(dropTarget) && event.dataTransfer.types.includes(tagDragType)) {
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
    }
  });
  host.addEventListener('drop', event => {
    const node = event.target.closest(dropTarget);
    if (!node || busy || groupLoading) return;
    const key = event.dataTransfer.getData(tagDragType);
    if (!tags.some(tag => tag.key === key)) return;
    event.preventDefault();
    event.stopPropagation();
    const keys = event.shiftKey && current().tags.includes(key) ? current().tags : [key];
    moveTags(new Set(keys), node.dataset.dropCategory ?? node.value.trim());
  });

  async function hide(discard = false) {
    quickTags?.close();
    openVersion++;
    clearTimeout(draftTimer);
    draftPending = false;
    workbench?.reset();
    if (discard && uid) await api('/api/upload/discard', {upload_id: uid});
    ai.reset();
    headingObserver.disconnect();
    active = false;
    group = batchRows = null;
    rows = [];
    baseline = [];
    tags = [];
    authors = [];
    taxonomy.clear();
    originalTags.clear();
    host.hidden = true;
    host.replaceChildren();
  }

  return {
    open, save, hide, fitSidebar, collect, flush, showQuickTags,
    closeQuickTags() {quickTags?.close();},
    importReview() {
      collect();
      return comparison().html;
    },
    includeExisting(value) {includeExisting = value; changed();},
    async commitImport() {
      if (!uid || busy || !rows.length) throw new Error('当前批次没有可导入的媒体。');
      collect();
      return commit();
    },
    showPreview() {
      const preview = host.querySelector('.editor-preview'), deferred = preview?.querySelector('template');
      if (deferred) {
        deferred.replaceWith(deferred.content);
        bindPreview(preview);
      }
      else {
        const video = preview?.querySelector('video');
        if (video?.error) reloadMedia(video);
      }
    },
    get name() {return rows[0]?.alias || rows[0]?.original_name || '';},
    get configuration() {return ai.configuration;},
    prepareImport: (configuration,controller,estimate) => rows.length ? ai.prepareImport(configuration,controller,estimate) : null,
    dispose() {
      headingObserver.disconnect();
      window.removeEventListener('resize', fitSidebar);
      window.removeEventListener('scroll', fitSidebar);
    },
    get active() {return active;}, get busy() {return busy || ai.applying;}
  };
}
