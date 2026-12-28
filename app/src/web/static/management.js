import {modelLabel} from '/ai-settings.js';
import {autoEfforts, effortLabel} from '/ai-rules.js';
import {askConfirmation} from '/dialog.js';
import {categoryMark, tagMark, findTagForCategory, tagAliasPlan, tagMergeDialog, helpTip} from "/media-meta.js";
import {categoryInput, enhanceControls, pagination} from "/controls.js";
import {foldTagQuery, searchTags, tagMatch, tagNameRank} from '/tag-search.js';

import {learnMerges,rules} from '/habits.js';

export function createTagManager({
  host, api, meta, modal, closeModal, refreshed, dirty, esc, authorEditor,
  mediaEditor, openTagReview, fail
}) {
  let category = "all", keyword = "", page = 0, editing = null;
  const selected = new Set();
  let visibleTagIds = [];
  const hint = (label, topic, text) => helpTip(label, topic, esc, text);
  const actionHelp = {merge: 'merge', aliases: 'aliases', move: 'categoryMove'};
  const b = (label, action, extra = '') => {
    const button = `<button type="button" class="button" data-tag-action="${action}" ${extra}>${label}</button>`;
    return actionHelp[action] ? `<span class="feature-help">${button}${hint(label, actionHelp[action])}</span>` : button;
  };
  const colorFields = (prefix, color) => `<label class="category-color-field">颜色<input type="color" id="${prefix}-color" value="${/^#[0-9a-f]{6}$/i.test(color || '') ? color : '#6b9a85'}" aria-label="分类颜色"></label><label class="check-label"><input type="checkbox" id="${prefix}-default" ${color ? '' : 'checked'}>默认颜色</label>`;
  const readColor = prefix => document.querySelector('#' + prefix + '-default').checked ? null : document.querySelector('#' + prefix + '-color').value;

  function wireColor(prefix) {
    document.querySelector('#' + prefix + '-color').oninput = () => {
      document.querySelector('#' + prefix + '-default').checked = false;
    };
  }

  function categoryName() {
    return meta().categories.find(c => String(c.id) === category)?.name || "";
  }

  function updateSearchResults(markup, selector) {
    const template = document.createElement('template');
    template.innerHTML = markup;
    const section = host.querySelector('.taxonomy-table'), input = host.querySelector(selector);
    for (const [index, node] of [...section.children].entries()) {
      if (!node.contains(input))
        node.replaceWith(template.content.querySelector('.taxonomy-table').children[index].cloneNode(true));
    }
  }

  function search(input, refresh) {
    let composing = false;
    const apply = async () => {
      if (input.value === keyword) return;
      const value = input.value;
      if (editing && !await cancelInline()) return;
      keyword = value;
      page = 0;
      refresh(true);
    };
    input.addEventListener('compositionstart', () => {composing = true;});
    input.addEventListener('compositionend', () => {
      composing = false;
      apply();
    });
    input.oninput = event => {if (!composing && !event.isComposing) apply();};
  }

  function render(keepSearch = false) {
    editing = null;
    const data = meta();
    const currentIds = new Set(data.tags.map(t => t.id));
    for (const id of selected) if (!currentIds.has(id)) selected.delete(id);
    const categoryCounts = new Map(data.categories.map(c => [String(c.id), c.tag_count]));
    if (category === 'authors') {
      renderAuthors();
      return;
    }
    const query = foldTagQuery(keyword);
    const candidates = category === "all" ? data.tags : data.tags.filter(tag =>
      category === "none" ? tag.category_id == null : String(tag.category_id) === category);
    const filtered = searchTags(candidates, query, tag => {
      if (tagNameRank(tag.category_name || "", query)) return true;
      // Keep literal searches spanning the name, aliases and category.
      return query.includes(" ") && foldTagQuery(`${tag.name} ${(tag.aliases || []).join(" ")} ${tag.category_name || ""}`).includes(query);
    });
    page = Math.min(page, Math.max(0, Math.ceil(filtered.length / 60) - 1));
    const rows = filtered.slice(page * 60, (page + 1) * 60);
    visibleTagIds = rows.map(t => t.id);
    const directions=rules(data.library_id,'merge').filter(r=>tagNameRank(r.when,query)||tagNameRank(r.value,query)).slice(0,3);
    const entry = (id, label, count) => `<button type="button" class="category-entry ${category === id ? "active" : ""}" data-category="${id}"><span>${["all", "authors"].includes(id) ? "" : categoryMark(id === "none" ? "" : label, data.categories.find(c => String(c.id) === id)?.color, esc)}${esc(label)}</span><span>${count}</span></button>`;
    const markup = `<div class="taxonomy-layout">
      <aside class="taxonomy-categories" aria-label="标签分类">
        <div class="compact-toolbar"><strong>分类</strong>${b("＋", "new-category", 'aria-label="新建分类"')}</div>
        <input id="category-search" type="search" placeholder="查找分类" aria-label="查找分类">
        <div id="category-tree">${entry("authors", "发布者", data.authors.length)}${entry("all", "全部标签", data.tags.length)}${entry("none", "未分类", data.tags.filter(t => t.category_id == null).length)}${data.categories.map(c => entry(String(c.id), c.name, categoryCounts.get(String(c.id)) || 0)).join("")}</div>
      </aside>
      <section class="taxonomy-table" aria-label="标签管理">
        <div class="compact-toolbar"><strong>${esc(category === "all" ? "全部标签" : category === "none" ? "未分类" : categoryName())}</strong><span class="muted">${filtered.length} 个标签</span><span class="toolbar-spacer"></span>${category !== "all" && category !== "none" ? b("编辑分类", "rename-category") + b("删除分类", "delete-category") : ""}${b("为作品打标", "ai-media")}${b("AI 整理标签", "ai-organize", data.tags.length ? "" : "disabled")}${b("新建标签", "new-tag")}</div>
        <div class="compact-toolbar"><span class="feature-help"><input id="tag-search" type="search" value="${esc(keyword)}" placeholder="名称、分类、拼音或首字母" aria-label="搜索标签、同类名称或分类">${hint('搜索标签','tagSearch')}</span><span id="tag-selection-count">已选 ${selected.size}</span>${b("合并标签", "merge", selected.size ? '' : 'disabled')}${b("同类名称", "aliases", `${selected.size === 1 ? '' : 'disabled'}`)}${b("移动到分类", "move", selected.size ? "" : "disabled")}${b("清除选择", "clear", selected.size ? "" : "disabled")}</div>
        <div class="compact-toolbar" data-merge-hints ${directions.length?'':'hidden'}>
          ${directions.length?'<span>常用合并方向 · '+directions.map(r=>esc(r.when)+' → '+esc(r.value)).join('，')+'</span><button type="button" class="button" data-route="organize">管理本机建议</button>':''}
        </div>
        <div class="compact-toolbar"><label class="check-label"><input id="tags-select-page" type="checkbox" aria-label="选择当前页标签" ${rows.length && rows.every(r => selected.has(r.id)) ? 'checked' : ''}>选择当前页</label></div>
        <div class="table-scroll"><div class="taxonomy-columns ${category === 'all' ? 'all-tags' : 'single-category'}">${Array.from({length: category === 'all' ? 2 : 3}, (_, i) => {
      const columns = category === 'all' ? 2 : 3, count = Math.ceil(rows.length / columns), part = rows.slice(i * count, (i + 1) * count);
      return `<table class="data-table taxonomy-grid-table"><colgroup><col class="tag-check"><col>${category === 'all' ? '<col class="tag-category">' : ''}<col class="tag-count"><col class="tag-actions"></colgroup><thead><tr><th></th><th>标签</th>${category === 'all' ? '<th>所属分类</th>' : ''}<th class="number">媒体</th><th class="table-actions">操作</th></tr></thead><tbody>${part.map(r => `<tr data-tag-row="${r.id}"><td><input type="checkbox" data-select-tag="${r.id}" aria-label="选择标签 ${esc(r.name)}" ${selected.has(r.id) ? 'checked' : ''}></td><td class="tag-name-cell"><button type="button" class="text-button" data-edit-tag="${r.id}" title="${esc(r.name)}">${tagMark(r, esc)}${esc(r.name)}</button></td>${category === 'all' ? `<td class="tag-category-cell">${esc(r.category_name || '未分类')}</td>` : ''}<td class="number">${r.usage_count}</td><td class="table-actions">${b('编辑', 'edit', `data-id="${r.id}"`)}${b('删除', 'delete', `data-id="${r.id}"`)}</td></tr>`).join('')}</tbody></table>`;
    }).join('')}${rows.length ? '' : '<p class="table-empty">没有匹配的标签</p>'}</div></div>
        <div class="compact-toolbar table-pagination">${pagination(page, Math.ceil(filtered.length / 60), 'data-tag-action="page"', '标签')}</div>
      </section></div>`;
    if (keepSearch) updateSearchResults(markup, '#tag-search');
    else host.innerHTML = markup;
    for (const tag of rows)
      host.querySelector(`[data-edit-tag="${tag.id}"]`).title = tag.name + '（' + (tag.category_name || '未分类') + '）' + (tag.aliases?.length ? '\n同类名称：' + tag.aliases.join('、') : '');
    if (!keepSearch) search(host.querySelector('#tag-search'), render);
    host.querySelector("#category-search").oninput = event => {
      const query = foldTagQuery(event.target.value);
      for (const item of host.querySelectorAll("[data-category]"))
        item.hidden = !tagNameRank(item.firstElementChild.textContent, query);
    };
    host.querySelector("#tags-select-page").onchange = async event => {
      if (editing && !await cancelInline()) return;
      for (const row of rows)
        event.target.checked ? selected.add(row.id) : selected.delete(row.id);
      render();
    };
  }

  function authorRow(author) {
    const id = `data-id="${author.id}"`;
    return `<div class="compact-author-row"><span title="${esc(author.name)}">${esc(author.name)}</span><div>` +
      b('编辑', 'edit-author', id) + b('资料', 'author-profile', id) + b('删除', 'delete-author', id) +
      `</div></div>`;
  }

  function renderAuthors(keepSearch = false) {
    const authors = meta().authors.filter(a => [a.name, ...(a.aliases || [])].some(n => n.toLocaleLowerCase().includes(keyword.toLocaleLowerCase())));
    page = Math.min(page, Math.max(0, Math.ceil(authors.length / 60) - 1));
    const markup = `<div class="taxonomy-layout"><aside class="taxonomy-categories">` +
      `<div class="compact-toolbar"><strong>管理</strong></div>` +
      `<div id="category-tree">` +
      `<button class="category-entry active" data-category="authors">发布者</button>` +
      `<button class="category-entry" data-category="all">全部标签</button>` +
      `${meta().categories.map(c => `<button class="category-entry" data-category="${c.id}">${esc(c.name)}</button>`).join('')}</div></aside>` +
      `<section class="taxonomy-table">` +
      `<div class="compact-toolbar"><strong>发布者</strong><span>${authors.length} 位</span><span class="toolbar-spacer"></span>${b('新建发布者', 'new-author')}</div>` +
      `<div class="compact-toolbar"><input id="author-manager-search" type="search" placeholder="搜索发布者" value="${esc(keyword)}"></div>` +
      `<div class="table-scroll"><div class="compact-author-grid">` +
      `${authors.slice(page * 60, page * 60 + 60).map(authorRow).join('') || '<p class="hint">没有匹配的发布者</p>'}</div></div>` +
      `<div class="compact-toolbar table-pagination">${pagination(page, Math.ceil(authors.length / 60), 'data-tag-action="page"', '发布者管理')}</div></section></div>`;
    if (keepSearch) updateSearchResults(markup, '#author-manager-search');
    else host.innerHTML = markup;
    if (!keepSearch) search(host.querySelector('#author-manager-search'), renderAuthors);
  }

  async function cancelInline() {
    if (editing && editing.dirty && !await askConfirmation('放弃当前未保存的编辑？')) return false;
    editing = null;
    dirty(false);
    render();
    return true;
  }

  const aliasValues = () => document.querySelector('#manage-tag-aliases').value.split(/[\n,，]/).map(v => v.trim()).filter(Boolean);

  function readAliases() {
    const values = aliasValues();
    if (values.length > 1000 || values.some(v => v.length > 300)) throw new Error('同类名称最多1000个，每个不超过300字符');
    return values;
  }

  function aliasFields(tag) {
    return `<label class="field"><span class="help-label">同类名称 ${hint("同类名称", "aliases")}</span><textarea id="manage-tag-aliases" rows="6" maxlength="100000">${esc((tag.aliases || []).join('\n'))}</textarea></label><p id="manage-alias-preview" class="inline-change-summary"></p>`;
  }

  function wireAliasPreview(getTag, isNew = false) {
    const preview = () => {
      const tag = getTag(), values = aliasValues();
      const plan = tagAliasPlan(meta().tags, tag, isNew && !values.length ? (tag.aliases || []) : values);
      document.querySelector('#manage-alias-preview').textContent = `${tag.id ? '主标签：' : '新标签：'}${tag.name || '（待填写）'}（${tag.category_name || '未分类'}）\n修改前同类名称：${(tag.aliases || []).join('、') || '（空）'}\n保存后同类名称：${plan.names.join('、') || '（空）'}\n` + (plan.sources.length ? '将合并标签：' + plan.sources.map(t => t.name + '（' + (t.category_name || '未分类') + '，' + t.usage_count + ' 份媒体）').join('、') : '没有需要合并的已有标签。');
    };
    document.querySelector('#manage-tag-aliases').addEventListener('input', preview);
    preview();
    return preview;
  }

  function remapSelection(result) {
    learnMerges(meta(),result.tag_map);
    const values = [...selected].map(id => Object.hasOwn(result.tag_map || {}, id) ? result.tag_map[id] : id);
    selected.clear();
    for (const id of values) if (id != null) selected.add(id);
  }

  async function savedTag(result) {
    remapSelection(result);
    dirty(false);
    closeModal(false);
    await refreshed();
  }

  function aliasEditor(tag) {
    if (!tag) throw new Error('请先选择一个标签');
    modal(
      '设置同类名称',
      `<p>统一使用主标签：<strong>${esc(tag.name)}</strong>（${esc(tag.category_name || '未分类')}），当前关联 ${Number(tag.usage_count) || 0} 份媒体。修改影响所有关联媒体。</p>${aliasFields(tag)}`,
      async () => {
        const aliases = readAliases();
        if (tagAliasPlan(meta().tags, tag, aliases).names.length > 1000) throw new Error('合并后的同类名称超过1000项');
        await savedTag(await api('/api/manage', {
          kind: 'tag', id: tag.id, name: tag.name, category_name: tag.category_name || '', aliases,
          expected: {name: tag.name, category_name: tag.category_name || '', aliases: tag.aliases || []}
        }));
      },
      '确认保存'
    );
    wireAliasPreview(() => tag);
  }

  async function tagEditor(id = null) {
    if (id) {
      if (editing && !await cancelInline()) return;
      const tag = meta().tags.find(t => t.id === id);
      if (!tag) return;
      const row = host.querySelector(`[data-edit-tag="${id}"]`)?.closest('tr');
      if (!row) return;
      editing = {id, tag, dirty: false};
      row.innerHTML = `<td><input type="checkbox" disabled aria-label="正在编辑的标签"></td><td class="taxonomy-edit-cell"><input id="inline-tag-name" maxlength="300" value="${esc(tag.name)}" aria-label="标签名称"></td>${category === 'all' ? `<td class="taxonomy-edit-cell"><input id="inline-tag-category" maxlength="300" value="${esc(tag.category_name || '')}" aria-label="标签所属分类"></td>` : ''}<td class="number">${tag.usage_count}</td><td class="table-actions taxonomy-edit-actions">${b('保存', 'inline-save')}${b('取消', 'inline-cancel')}</td>`;
      if (category === 'all')
        categoryInput(host.querySelector('#inline-tag-category'), meta().categories);
      row.oninput = () => {
        editing.dirty = true;
        dirty(true);
      };
      host.querySelector('#inline-tag-name').focus({preventScroll: true});
      return;
    }
    const tag = meta().tags.find(t => t.id === id) || {};
    modal(
      "新建标签",
      `<label class="field">标签名称<input id="manage-name" required maxlength="300" value="${esc(tag.name || "")}"></label><label class="field"><span class="help-label">所属分类 ${hint("所属分类", "categoryMove", "选择已有分类，或输入新分类名。新分类在确认保存时创建；留空表示未分类。")}</span><input id="manage-category" maxlength="300" value="${esc(tag.category_name ?? categoryName())}" placeholder="输入查找；留空为未分类"></label>${aliasFields({})}`,
      async () => {
        const aliases = readAliases();
        await savedTag(await api("/api/manage", {
          kind: "tag", id,
          name: document.querySelector("#manage-name").value,
          category_name: document.querySelector("#manage-category").value,
          ...(aliases.length ? {aliases} : {})
        }));
      },
      '确认保存'
    );
    categoryInput(document.querySelector("#manage-category"), meta().categories);
    const preview = wireAliasPreview(() => {
      const name = document.querySelector('#manage-name').value.trim(), category_name = document.querySelector('#manage-category').value.trim();
      return findTagForCategory(meta().tags, name, category_name) || {name, category_name};
    }, true);
    for (const id of ['manage-name', 'manage-category'])
      document.getElementById(id).addEventListener('input', preview);
  }

  async function organizeTags() {
    if (!document.querySelector('#review-link').hidden) {
      openTagReview();
      return;
    }
    const local = selected.size ? [...selected] : visibleTagIds.slice();
    const library = meta().tags;
    if (!library.length) throw new Error('当前没有可整理的标签');
    const localOption = local.length ? '<option value="local">' + (selected.size ? '勾选的标签' : '当前页') + '（' + local.length + '）</option>' : '';
    const defaultAll = !selected.size && category === 'all' && !keyword;
    let active = true;
    if (!modal('AI 整理标签', '<label class="field">整理范围<select id="tag-ai-scope">' + localOption + '<option value="all" ' + (defaultAll ? 'selected' : '') + '>全库（' + library.length + '）</option></select></label>' +
      '<p>优先复用相同输入的本地结果。需要请求模型时，只发送所选标签、同类名称和分类文字。</p>' +
      '<div class="ai-rule-row"><label class="field">思考强度<select id="tag-ai-effort"></select></label>'+
      '<label class="field">规则模式<select id="tag-ai-rule"></select></label></div>'+
      '<label class="check-label"><input type="checkbox" id="tag-ai-compact" checked>节省用量格式</label>' +
      '<p class="hint">格式和思考强度可自由组合。只发送所选模式的命名规则、标签页整理规则和通用补充。可在设置中编辑。</p>'+
      '<label><input type="checkbox" id="tag-ai-force"> 跳过本地缓存，重新请求模型</label>' +
      '<label class="field">连接<select id="tag-ai-profile" disabled></select></label><label class="field">模型<select id="tag-ai-model" disabled></select></label><button type="button" class="button" id="tag-ai-refresh" disabled>刷新模型</button><p id="tag-ai-status" role="status">正在读取连接…</p>', async () => {
        const profile = profiles.find(p => p.id === document.querySelector('#tag-ai-profile').value);
        if (!profile) throw new Error('请先在设置中添加 AI 连接。');
        const all = document.querySelector('#tag-ai-scope').value === 'all';
        const model = document.querySelector('#tag-ai-model').value;
        if (!model) throw new Error('请选择模型');
        try {localStorage.setItem(prefKey(profile), model);} catch {}
        const request = {profile_id: profile.id, expected_base: profile.base, expected_format: profile.format, model,
          effort: document.querySelector('#tag-ai-effort').value,
          compact:document.querySelector('#tag-ai-compact').checked,rule_id:document.querySelector('#tag-ai-rule').value,
          reuse: document.querySelector('#tag-ai-force').checked ? 'refresh' : 'auto'};
        request.rule_version=ruleModes.find(m=>m.id===request.rule_id).version;
        try{localStorage.setItem(prefKey(profile)+'-'+model,JSON.stringify({effort:request.effort,compact:request.compact,rule:request.rule_id}));}catch{}
        const scopeLabel = document.querySelector('#tag-ai-scope').selectedOptions[0].textContent;
        closeModal(false);
        openTagReview({
          request: {...request, ...(all ? {scope: 'all'} : {ids: local})}, token: meta().token,
          profile: profile.name + ' · ' + model, scopeLabel
        });
      }, '生成建议', () => {active = false;}, {topic: 'aiTagOrganize', text: '节省用量格式用编号和分组缩短回复。取消后逐条返回完整字段。思考强度另选，刷新模型可获取具体档位。确认保存后生效。'})) return;
    let profiles = [], ruleModes=[];
    const prefKey = p => 'mfm-tag-model-' + JSON.stringify([meta().library_id, p.id, p.format, p.base]);
    const submit = document.querySelector('#modal-submit');
    submit.disabled = true;
    try {
      ({profiles,rule_modes:ruleModes} = await api('/api/ai/profiles', {}));
      if (!active) return;
      const picker = document.querySelector('#tag-ai-profile');
      const models = document.querySelector('#tag-ai-model'), refresh = document.querySelector('#tag-ai-refresh');
      const note = document.querySelector('#tag-ai-status');
      picker.replaceChildren(...profiles.map(p => new Option(p.name, p.id)));
      const catalogs = new Map();
      const effort=document.querySelector('#tag-ai-effort'), rule=document.querySelector('#tag-ai-rule'), compact=document.querySelector('#tag-ai-compact');
      rule.replaceChildren(...ruleModes.map(m=>new Option(m.name,m.id)));
      async function showOptions(keep=false){
        const profile=profiles.find(p=>p.id===picker.value),model=models.value;
        let saved;
        try{saved=JSON.parse(localStorage.getItem(prefKey(profile)+'-'+model));}catch{}
        const choice=keep?effort.value:saved?.effort??'auto_min';
        if(!keep){
          rule.value=ruleModes.some(m=>m.id===saved?.rule)?saved.rule:ruleModes[0].id;
          compact.checked=saved?.compact!==false;
        }
        const setLevels=(levels,value)=>{
          const options=[...new Set(['auto_min',...autoEfforts,'',...levels])];
          effort.replaceChildren(...options.map(v=>new Option(effortLabel(v),v)));
          effort.value=options.includes(value)?value:'';
        };
        setLevels([choice],choice);
        try{
          const data=await api('/api/ai/models',{id:profile.id,expected_base:profile.base,expected_format:profile.format,
            usage_model:model,cached_only:true});
          if(!active||picker.value!==profile.id||models.value!==model||data.model!==model||data.discovered===false)return;
          if(data.notice)note.textContent=data.notice;
          else if(data.efforts)setLevels(data.efforts,effort.value);
        }catch(error){if(active&&picker.value===profile.id)note.textContent=error.message;}
      }
      models.onchange=()=>showOptions();

      function showModels(previous) {
        const profile = profiles.find(p => p.id === picker.value);
        if (!profile) return;
        let preferred;
        try {preferred = localStorage.getItem(prefKey(profile));} catch {}
        const names = catalogs.get(profile.id) || [...new Set([profile.model, ...Object.keys(profile.model_tests || {}), preferred].filter(Boolean))];
        models.replaceChildren(...names.map(m => new Option(modelLabel(m, profile.model_tests), m)));
        models.value = names.includes(preferred) ? preferred : names.includes(profile.model) ? profile.model : names[0];
        if(names.includes(previous))models.value=previous;
        showOptions(models.value===previous);
        submit.disabled = models.disabled = refresh.disabled = false;
        note.textContent = '';
      }

      picker.onchange = showModels;
      refresh.onclick = async () => {
        const profile = profiles.find(p => p.id === picker.value), previous = models.value;
        refresh.disabled = true;
        note.textContent = '正在读取模型目录…';
        try {
          const reply = await api('/api/ai/models', {id: profile.id, expected_base: profile.base, expected_format: profile.format,usage_model:previous});
          catalogs.set(profile.id, reply.models);
          if (active && picker.value === profile.id) {
            showModels(previous);
          }
        } catch (error) {
          if (active && picker.value === profile.id) note.textContent = error.message;
        }
        finally {
          if (active && picker.value === profile.id) refresh.disabled = false;
        }
      };
      picker.disabled = !profiles.length;
      if (profiles.length) showModels();
      else note.textContent = '请先在「设置 → AI 连接」添加连接。';
    } catch (error) {
      if (active) document.querySelector('#tag-ai-status').textContent = error.message;
    }
  }

  async function categoryEditor(id = null) {
    if (id) {
      if (editing && !await cancelInline()) return;
      const row = meta().categories.find(c => c.id === id);
      if (!row) return;
      const heading = host.querySelector('.taxonomy-table > .compact-toolbar');
      editing = {kind: 'category', id, row, dirty: false};
      heading.innerHTML = `<input id="inline-category-name" maxlength="300" value="${esc(row.name)}" aria-label="分类名称">${colorFields("inline-category", row.color)}${b('保存', 'inline-save')}${b('取消', 'inline-cancel')}`;
      wireColor('inline-category');
      heading.oninput = () => {
        editing.dirty = true;
        dirty(true);
      };
      host.querySelector('#inline-category-name').focus({preventScroll: true});
      return;
    }
    const row = meta().categories.find(c => c.id === id);
    modal(
      id ? "重命名分类" : "新建分类",
      `<label class="field">分类名称<input id="category-name" required maxlength="300" value="${esc(row?.name || "")}"></label><div class="compact-toolbar">${colorFields("category", row?.color)}</div>`,
      async () => {
        const result = await api("/api/manage", {
          kind: "category", id,
          name: document.querySelector("#category-name").value, color: readColor("category")
        });
        category = String(result.id);
        dirty(false);
        closeModal(false);
        await refreshed();
      }
    );
    wireColor("category");
  }

  function move() {
    modal(
      `移动 ${selected.size} 个标签`,
      '<label class="field">目标分类<input id="move-category" maxlength="300" placeholder="输入查找；留空移到未分类"></label><p class="hint">不存在的分类将在确认后创建。同名冲突时整批保持原分类。</p>',
      async () => {
        await api("/api/tags/move", {ids: [...selected], category_name: document.querySelector("#move-category").value});
        selected.clear();
        dirty(false);
        closeModal(false);
        await refreshed();
      },
      "确认移动"
    );
    categoryInput(document.querySelector("#move-category"), meta().categories);
  }

  host.addEventListener("change", async event => {
    const id = Number(event.target.dataset.selectTag);
    if (!id) return;
    if (editing && !await cancelInline()) return;
    event.target.checked ? selected.add(id) : selected.delete(id);
    render();
  });
  host.addEventListener("click", event => {
    const node = event.target.closest("button");
    if (!node) return;
    if (!node.dataset.tagAction && !node.dataset.category && !node.dataset.editTag) return;
    event.stopPropagation();
    (async () => {
      if (editing && !['inline-save', 'inline-cancel', 'save-author'].includes(node.dataset.tagAction) && !await cancelInline()) return;
      if (node.dataset.category) {
        if (editing && !await cancelInline()) return;
        if (category === 'authors' || node.dataset.category === 'authors') keyword = '';
        category = node.dataset.category;
        page = 0;
        selected.clear();
        render();
        return;
      }
      if (node.dataset.editTag) {
        await tagEditor(Number(node.dataset.editTag));
        return;
      }
      if (selected.size > 60 && ['ai-media', 'merge', 'move'].includes(node.dataset.tagAction)) {
        throw new Error('此操作一次最多使用 60 个标签，请减少勾选项。');
      }
      switch (node.dataset.tagAction) {
        case 'ai-organize':
          await organizeTags();
          break;
        case 'inline-cancel':
          cancelInline();
          break;
        case 'inline-save': {
          const e = editing;
          if (!e) return;
          const categoryEdit = e.kind === 'category';
          const label = host.querySelector(categoryEdit ? '#inline-category-name' : '#inline-tag-name').value.trim();
          const target = categoryEdit ? '' : (host.querySelector('#inline-tag-category')?.value ?? e.tag.category_name ?? '').trim();
          const before = categoryEdit ? e.row.name : e.tag.name;
          const color = categoryEdit ? readColor('inline-category') : null;
          if (!label) throw new Error('名称不能为空');
          if (label === before && (categoryEdit ? (color || '') === (e.row.color || '') : target === (e.tag.category_name || ''))) {
            editing = null;
            dirty(false);
            render();
            return;
          }
          const extra = !categoryEdit && target && !meta().categories.some(c => c.name === target) ? `<p>将新建分类：${esc(target)}</p>` : '';
          modal(
            '确认保存修改',
            `${extra}<table class="data-table edit-diff"><thead><tr><th>内容</th><th>修改前</th><th>修改后</th></tr></thead><tbody><tr><th>名称</th><td>${esc(before)}</td><td>${esc(label)}</td></tr>${categoryEdit ? `<tr><th>颜色</th><td>${esc(e.row.color || '默认')}</td><td>${esc(color || '默认')}</td></tr>` : `<tr><th>所属分类</th><td>${esc(e.tag.category_name || '未分类')}</td><td>${esc(target || '未分类')}</td></tr>`}</tbody></table>`,
            async () => {
              await api('/api/manage', {
                kind: categoryEdit ? 'category' : 'tag', id: e.id, name: label,
                expected: categoryEdit ? {name: before, color: e.row.color} : {name: before, category_name: e.tag.category_name || ''},
                ...(categoryEdit ? {color} : {category_name: target})
              });
              editing = null;
              dirty(false);
              closeModal(false);
              await refreshed();
            },
            '确认保存'
          );
          break;
        }
        case 'new-author':
          authorEditor();
          break;
        case 'author-profile':
          authorEditor(Number(node.dataset.id));
          break;
        case 'edit-author': {
          const id = Number(node.dataset.id), author = meta().authors.find(a => a.id === id), row = node.closest('.compact-author-row');
          editing = {id, kind: 'author', tag: author, dirty: false};
          row.querySelector('span').outerHTML = `<input id="inline-author-name" aria-label="发布者名称" maxlength="300" value="${esc(author.name)}">`;
          row.querySelector('div').innerHTML = b('保存', 'save-author') + b('取消', 'inline-cancel');
          row.oninput = () => {
            editing.dirty = true;
            dirty(true);
          };
          break;
        }
        case 'save-author': {
          const e = editing, label = host.querySelector('#inline-author-name').value.trim();
          if (!label) throw new Error('发布者名称不能为空');
          if (label === e.tag.name) {
            editing = null;
            dirty(false);
            render();
            break;
          }
          modal(
            '确认修改发布者',
            `<p>${esc(e.tag.name)} → ${esc(label)}</p>`,
            async () => {
              await api('/api/manage', {kind: 'author', id: e.id, name: label, expected: {name: e.tag.name}});
              editing = null;
              dirty(false);
              closeModal(false);
              await refreshed();
            },
            '确认保存'
          );
          break;
        }
        case 'delete-author': {
          const id = Number(node.dataset.id), author = meta().authors.find(a => a.id === id);
          modal(
            '确认删除发布者',
            `<p>删除发布者“${esc(author.name)}”及其作品关联？媒体文件保留。</p>`,
            async () => {
              await api('/api/manage', {kind: 'author', action: 'delete', id});
              closeModal(false);
              await refreshed();
            },
            '确认删除'
          );
          break;
        }
        case "ai-media": {
          modal(
            '选择要打标的作品',
            '<p class="hint">选好作品后，在编辑页按 F2 或点「快速打标」即可手动增减标签，也可展开 AI 打标。</p><label class="field">搜索作品<input id="ai-find" type="search"></label><div id="ai-matches" class="ai-picker-list"></div>',
            null
          );
          const input = document.querySelector('#ai-find'), list = document.querySelector('#ai-matches');
          let revision = 0;

          async function find(offset = 0) {
            const tick = ++revision;
            const data = await api('/api/media?' + new URLSearchParams({spec: JSON.stringify({keyword: input.value, tag_ids: [...selected]}), offset}));
            if (tick !== revision || !list.isConnected) return;
            list.innerHTML = data.items.map(row => {
              const name = row.alias || row.original_name;
              const content = name ? esc(name) : `<img src="/thumb/${row.id}" width="48" height="48" loading="lazy" alt="作品 ${row.id}">`;
              return `<button class="ai-model" data-mid="${row.id}">${content}</button>`;
            }).join('') || '<p>没有匹配作品</p>';
            list.insertAdjacentHTML('beforeend', pagination(Math.floor(offset / 60), Math.ceil(data.total / 60), 'data-ai-find-page', '作品'));
          }

          input.oninput = () => find().catch(fail);
          list.onclick = e => {
            const b = e.target.closest('button');
            if (b?.dataset.mid) {
              closeModal(false);
              mediaEditor(Number(b.dataset.mid));
            }
            else if (b?.hasAttribute('data-ai-find-page')) find(Number(b.dataset.page) * 60).catch(fail);
          };
          await find();
          break;
        }
        case "new-tag":
          await tagEditor();
          break;
        case "edit":
          await tagEditor(Number(node.dataset.id));
          break;
        case "new-category":
          categoryEditor();
          break;
        case "rename-category":
          categoryEditor(Number(category));
          break;
        case "move":
          move();
          break;
        case "merge":
          tagMergeDialog({
            tags: meta().tags,
            sources: meta().tags.filter(t => selected.has(t.id)), modal, esc,
            categories: meta().categories, categoryInput,
            onMerge: async (target, plan) => {
              await savedTag(await api('/api/manage', {
                kind: 'tag', id: target.id, name: target.name, category_name: target.category_name || '',
                aliases: plan.names,
                expected: {name: target.name, category_name: target.category_name || '', aliases: target.aliases || []}
              }));
            }
          });
          break;
        case "aliases":
          aliasEditor(meta().tags.find(t => t.id === [...selected][0]));
          break;
        case "clear":
          selected.clear();
          render();
          break;
        case "page":
          page = Number(node.dataset.page);
          render();
          break;

        case "authors":
          category = "authors";
          page = 0;
          keyword = "";
          render();
          break;
        case "delete": {
          const id = Number(node.dataset.id), tag = meta().tags.find(t => t.id === id);
          modal(
            '确认删除标签',
            `<p>删除共享标签“${esc(tag.name)}”及其同类名称规则，会从所有使用它的媒体中移除该标签，不会删除媒体文件。</p><p>当前关联 ${Number(tag.usage_count) || 0} 份媒体。确认删除后生效。</p>`,
            async () => {
              await api('/api/manage', {kind: 'tag', action: 'delete', id});
              selected.delete(id);
              dirty(false);
              closeModal(false);
              await refreshed('已删除标签');
            },
            '确认删除'
          );
          break;
        }
        case "delete-category":
          if (await askConfirmation("删除分类后，其中的标签将移到未分类；同名未分类标签会合并，媒体关联会保留。")) {
            await api("/api/manage", {kind: "category", action: "delete", id: Number(category)});
            category = "all";
            await refreshed("已删除分类");
          }
          break;
      }
    })().catch(fail);
  });
  return {render, tagEditor, categoryEditor, remapSelection};
}

export function annotationPicker(host, {rows, categories = [], counts, total, label, esc, changed}) {
  let keyword = "", category = "all", page = 0;
  const modifications = new Map();
  host.innerHTML = `<div class="annotation-filters" data-ui-filter><input type="search" aria-label="搜索${label}" placeholder="搜索${label}">${categories.length ? `<select aria-label="按分类筛选${label}"><option value="all">全部分类</option><option value="none">未分类</option>${categories.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select>` : ""}</div><div class="annotation-options"></div><div class="annotation-pages"></div>`;

  function draw() {
    const query = foldTagQuery(keyword);
    const filtered = rows.filter(r => (categories.length || label === '标签' ? tagMatch(r, query).rank : r.name.toLowerCase().includes(query)) &&
      (category === "all" || (category === "none" ? r.category_id == null : String(r.category_id) === category)));
    page = Math.min(page, Math.max(0, Math.ceil(filtered.length / 60) - 1));
    const shown = filtered.slice(page * 60, (page + 1) * 60);
    const list = host.querySelector(".annotation-options");
    list.innerHTML = shown.map(r => `<label><input type="checkbox" data-annotation-id="${r.id}" ${modifications.has(r.id) ? modifications.get(r.id) ? "checked" : "" : counts[r.id] === total ? "checked" : ""}><span>${categories.length ? tagMark(r, esc) : ""}${esc(r.name)}</span>${categories.length ? `<small>${esc(r.category_name || "未分类")}</small>` : ""}</label>`).join("") || '<p class="hint">没有匹配项</p>';
    for (const input of list.querySelectorAll("input")) {
      const id = Number(input.dataset.annotationId);
      input.indeterminate = !modifications.has(id) && counts[id] > 0 && counts[id] < total;
    }
    host.querySelector(".annotation-pages").innerHTML = pagination(page, Math.ceil(filtered.length / 60), 'data-picker-page', '标注候选') + `<span>${filtered.length} 项</span>`;
  }

  host.querySelector("input[type=search]").oninput = event => {
    keyword = event.target.value;
    page = 0;
    draw();
  };
  const select = host.querySelector("select");
  if (select) select.onchange = () => {
    category = select.value;
    page = 0;
    draw();
  };
  host.addEventListener("change", async event => {
    const id = Number(event.target.dataset.annotationId);
    if (!id) return;
    modifications.set(id, event.target.checked);
    changed();
  });
  host.addEventListener("click", event => {
    const node = event.target.closest("[data-picker-page]");
    if (!node) return;
    event.stopPropagation();
    page = Number(node.dataset.page);
    draw();
  });
  enhanceControls(host);
  draw();
  return {
    changes: () => ({
      add: [...modifications].filter(([, value]) => value).map(([id]) => id),
      remove: [...modifications].filter(([, value]) => !value).map(([id]) => id)
    }),
    update: next => {
      rows = next;
      draw();
    },
    select: id => {
      modifications.set(id, true);
      changed();
      draw();
    }
  };
}
