import {bindTagSearch} from '/tag-search.js';

export const HELP = Object.freeze({
  tagSearch: '输入拼音或首字母即可查找标签和同类名称。例如 bkm 可找到「宝可梦」，lo 可找到「look_outside」。',
  wordSearch: '用空格分开几个词，作品需全部符合。词前加 - 排除，用英文双引号保留短语。例如 海边 帆船 -夜景。支持标签、发布者和别名。',
  merge: '合并所有作品上的标签并去重。旧名称保留为同类名称，仍可用于搜索和导入。',
  aliases: '同一标签的别名，不区分大小写。每行一个或用逗号分隔。已有同名标签会合并，清空别名仅停止后续匹配。',
  categoryMove: '移动分类会影响所有使用该标签的作品。在编辑页保存或在标签页确认后生效。',
  tagDelete: '从全部作品移除此标签，并删除它的同类名称规则。标签上的“×”仅移除当前作品的标记。',
  emptyTitle: '网页优先显示别名，其次显示文件显示名称。两项都清空并保存后，标题留白，磁盘上的文件仍保留名称。',
  publishedAt: '作品在原网站的发布时间，未知可留空。',
  description: '作品的原始简介或来源网站的正文。',
  notes: '你为这份作品写的整理笔记。',
  hideCover: '隐藏用作封面的图片或动图在媒体库中的独立条目。作品仍使用这张封面。',
  authorAliases: '同一发布者的其它名称，每行一个或用逗号分隔。已有同名发布者的作品、平台和主页会合并，优先保留主发布者资料。清空别名仅停止后续匹配。',
  bulk: '标签和发布者支持批量追加或移除。备注和收藏需点击各自的应用按钮。',
  bulkNotes: '用当前媒体的个人备注替换当前批量范围内媒体的备注，保存编辑页后生效。',
  bulkFavorite: '把当前媒体的收藏状态应用到当前批量范围内的媒体，保存编辑页后生效。',
  suspendImport: '点顶部的「待处理导入」即可回来，暂时离开时 AI 打标会继续。草稿自动保存在本机，重启同一端后也从这个入口返回。',
  phoneHandoff: '保存这批草稿并让另一端接手。媒体仍待确认，已配对手机可在本机页面继续编辑。',
  importMembers: '“库中已有”表示库里已存有相同内容。选中成员后，点预览上方的“从本次导入移除”可跳过这一份，源文件和库内记录都会保留。',
  editGroupMembers: '点击后成员会标为“待移出”，可点“撤销移出”保留。确认保存后它会成为独立媒体，文件和原有标记都保留。',
  saveMode: '组成一个组后，媒体库显示一张组卡片。内容相同的文件只占一页。确认时可勾选把库中已有的独立媒体也加入本组。已有组成员保留在原组。',
  subdir: '可留空。填写「旅行」时，图片、动图、音频和视频在各自的类型目录下保留「旅行」子目录，例如 audio/旅行/。组内作品留在组文件夹，浏览器导入会保留源文件。',
  includeTags: '按“匹配方式”筛选带有所选标签的作品。',
  excludeTags: '隐藏带有任一所选排除标签的作品。',
  tagMode: '“全部”匹配所有包含标签，“任一”匹配至少一个。',
  smartCollection: '保存当前筛选条件。每次打开时显示符合条件的最新结果。',
  backupConfig: '备份整理记录、设置和缩略图，不包含原媒体文件。请单独备份原件。',
  restoreConfig: '从配置 ZIP 合并或覆盖整理记录。选择覆盖时，工具会先备份当前配置。',
  exportMedia: '导出带有任一所选标签的媒体，留空则导出全部。已做有损压缩的文件会导出压缩版。完成后到任务中心下载 ZIP。',
  exportJSON: '将标签、发布者、简介和链接等整理信息导出为 JSON。',
  pathScan: '重新定位库内移动的文件，标记丢失的原件并保留整理记录。',
  similar: '按图像指纹查找相似图片，供人工比较。',
  threshold: '阈值越低，图像指纹必须越接近。提高阈值可扩大查找范围。',
  thumbnails: '从原件或封面补建缺失的缩略图。',
  recovery: '恢复已移除记录的标签、发布者和分组关系。回收的文件还原到原位置后会自动核对并恢复。仅移除记录的项目可在此手动恢复。',
  physicalRename: '勾选后同步修改库内文件名。导入前的源文件保留原名。'
});

export const matchLabels = {
  notes:'个人备注', description:'作品简介', url:'来源网址', link_alias:'链接名称',
  alias:'显示别名', original_name:'文件名', file_name:'磁盘文件名', tag:'标签',
  tag_alias:'同类名称', author:'发布者', author_alias:'发布者别名'
};

export function reducedQuery(value) {
  const terms = String(value || '').match(/-?"[^"]+"(?=\s|$)|\S+/g) || [];
  return terms.length > 1 ? terms.slice(0, -1).join(' ') : '';
}

export function helpTip(label, topic, esc, text = HELP[topic]) {
  return `<span class="help-anchor"><button type="button" class="help-tip" data-help="${esc(text)}" data-guide-topic="${esc(topic)}" aria-label="${esc(label)}的说明" aria-expanded="false"></button></span>`;
}

export function categoryMark(name, color, esc) {
  const value = /^#[0-9a-f]{6}$/i.test(color || '') ? color : '';
  return `<span hidden class="category-color-source" data-category-name="${esc(name || '')}" data-category-color="${value}"></span>`;
}

export function applyCategoryColor(target, name, color) {
  const value = name && /^#[0-9a-f]{6}$/i.test(color || '') ? color : '';
  target.classList.add('category-colored');
  target.classList.toggle('uncategorized', !name);
  target.dataset.categoryName = name || '';
  if (value) {
    const channels = value.slice(1).match(/../g).map(v => parseInt(v, 16) / 255).map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4);
    const luminance = channels[0] * .2126 + channels[1] * .7152 + channels[2] * .0722;
    target.style.setProperty('--category-bg', value);
    target.style.setProperty('--category-ink', (luminance + .05) / .05 >= 1.05 / (luminance + .05) ? '#000000' : '#ffffff');
  } else {
    target.style.removeProperty('--category-bg');
    target.style.removeProperty('--category-ink');
  }
  if (!target.title) target.title = name || '未分类';
}

export function observeCategoryColors() {
  const apply = node => {
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    for (const mark of [...(node.matches('.category-color-source') ? [node] : []), ...node.querySelectorAll('.category-color-source')]) {
      applyCategoryColor(mark.parentElement, mark.dataset.categoryName, mark.dataset.categoryColor);
    }
  };
  apply(document.body);
  new MutationObserver(records => {
    for (const record of records) for (const node of record.addedNodes) apply(node);
  }).observe(document.body, {childList: true, subtree: true});
}

export function tagMark(tag, esc) {
  return categoryMark(tag.category_name, tag.category_color, esc);
}

export function findTagForCategory(tags, name, categoryName) {
  const fold = value => value.trim().toLowerCase().replaceAll('ß', 'ss').replaceAll('ς', 'σ');
  const key = fold(name);
  return tags.find(tag => tag.has_alias_rule && [tag.name, ...(tag.aliases || [])].some(value => fold(value) === key))
    || tags.find(tag => tag.name === name && (tag.category_name || '') === categoryName);
}

export function tagAliasPlan(tags, tag, values) {
  const fold = v => v.trim().toLowerCase().replaceAll('ß', 'ss').replaceAll('ς', 'σ');
  const names = new Map(values.map(v => [fold(v), v])), sources = new Set();
  if (names.size) names.set(fold(tag.name), tag.name);
  let again = true;
  while (again) {
    again = false;
    for (const candidate of tags) {
      if (candidate === tag || sources.has(candidate) || ![candidate.name, ...(candidate.aliases || [])].some(n => names.has(fold(n)))) continue;
      sources.add(candidate);
      again = true;
      for (const name of [candidate.name, ...(candidate.aliases || [])])
        names.set(fold(name), name);
    }
  }
  return {names: [...names.values()].filter(n => fold(n) !== fold(tag.name)), sources: [...sources]};
}

export function tagMergeDialog({
  tags, source, sources = source ? [source] : [], modal, esc, staged = false, onMerge,
  categories = [], categoryInput
}) {
  if (!sources.length) throw new Error('请先选择要合并的标签');
  const candidates = sources.length > 1 ? sources : tags.filter(t => t !== sources[0]), value = t => String(t.key ?? t.id);
  const fold = v => v.trim().toLowerCase().replaceAll('ß', 'ss').replaceAll('ς', 'σ');
  const read = () => {
    const isNew = document.querySelector('[name=tag-merge-mode]:checked').value === 'new';
    let target;
    if (isNew) {
      const name = document.querySelector('#tag-merge-name').value.trim(), category_name = document.querySelector('#tag-merge-category').value.trim();
      if (!name) throw new Error('请填写合并后的标签名称');
      if (name.length > 300 || category_name.length > 300) throw new Error('标签名称和分类名称最多300个字符');
      if (tags.some(t => [t.name, ...(t.aliases || [])].some(n => fold(n) === fold(name)))) throw new Error('这个名称已被使用，请选择“使用已有标签”，或换一个新名称');
      target = {name, category_name};
    } else {
      target = candidates.find(t => value(t) === document.querySelector('#tag-merge-target').value);
      if (!target) throw new Error('请选择合并后要统一使用的标签');
    }
    const merged = sources.filter(t => t !== target);
    const plan = tagAliasPlan(tags, target, [...(target.aliases || []), ...merged.flatMap(t => [t.name, ...(t.aliases || [])])]);
    for (const tag of merged) if (!plan.sources.includes(tag)) plan.sources.push(tag);
    if (!plan.names.length) plan.names = [target.name];
    if (plan.names.length > 1000) throw new Error('合并后的同类名称超过1000项');
    return {target, plan};
  };
  const label = tag => `<span class="tag-chip tag-merge-label">${tagMark(tag, esc)}<strong>${esc(tag.name)}</strong><small>${esc(tag.category_name || '未分类')}</small></span>`;
  const timing = staged ? '点击“应用到编辑页”后，还需在编辑页点击“保存修改”才生效。' : '点击“确认合并”后生效。';
  modal(
    '合并标签',
    `<div class="tag-merge-flow"><section class="tag-merge-step"><h3>1. 这些标签将合成一个</h3><div class="tag-merge-list">${sources.map(label).join('')}</div></section><fieldset class="tag-merge-step"><legend>2. 合并后叫什么？</legend><div class="tag-merge-options"><label class="tag-merge-choice"><input type="radio" name="tag-merge-mode" value="existing" ${candidates.length ? 'checked' : 'disabled'}><span><strong>使用已有标签 ${helpTip('使用已有标签', 'merge', esc, sources.length > 1 ? '从所选标签中留下一个名称和分类。' : '选择另一个标签，保留它的名称和分类。')}</strong></span></label><label class="tag-merge-choice"><input type="radio" name="tag-merge-mode" value="new" ${candidates.length ? '' : 'checked'}><span><strong>起一个新名称 ${helpTip('起一个新名称', 'merge', esc, '为合并后的标签填写新名称和分类，原有作品标记会统一归到新标签。')}</strong></span></label></div><div id="tag-merge-existing" ${candidates.length ? '' : 'hidden'}><label class="field">${sources.length > 1 ? '留下哪一个标签？' : '合并到哪个标签？'}<select id="tag-merge-target" aria-label="合并后保留的标签"><option value="" disabled selected>请选择合并后使用的标签</option>${candidates.map(t => `<option value="${esc(value(t))}">${esc(t.name)}（${esc(t.category_name || '未分类')}）</option>`).join('')}</select></label></div><div id="tag-merge-new" ${candidates.length ? 'hidden' : ''}><label class="field">新名称<input id="tag-merge-name" maxlength="300" autocomplete="off" placeholder="填写合并后统一使用的名称"></label><label class="field">放在哪个分类？（可留空）<input id="tag-merge-category" maxlength="300" placeholder="选择或输入分类；留空为未分类"></label></div></fieldset><section id="tag-merge-preview" class="tag-merge-result" aria-live="polite" aria-atomic="true"></section></div>`,
    async () => {
      const {target, plan} = read();
      await onMerge(target, plan);
    },
    staged ? '应用到编辑页' : '确认合并',
    null,
    {topic: 'merge', text: HELP.merge + ' ' + timing + '取消会保留原来的标签。'}
  );
  const preview = () => {
    const result = document.querySelector('#tag-merge-preview');
    const heading = '<h3>3. 确认合并结果</h3>';
    try {
      const {target, plan} = read();
      const additional = plan.sources.filter(t => !sources.includes(t));
      const before = [...new Set([...sources, ...plan.sources, ...(tags.includes(target) ? [target] : [])])];
      result.innerHTML = heading + `<div class="tag-merge-equation"><div class="tag-merge-list">${before.map(label).join('')}</div><span class="tag-merge-arrow" aria-label="合并为">→</span>${label(target)}</div>${additional.length ? `<p>还会一起合并以下同名标签：</p><div class="tag-merge-list">${additional.map(label).join('')}</div>` : ''}`;
    } catch (error) {
      result.innerHTML = heading + `<p class="hint">${esc(error.message)}</p>`;
    }
  };
  for (const radio of document.querySelectorAll('[name=tag-merge-mode]'))
    radio.onchange = () => {
      const isNew = document.querySelector('[name=tag-merge-mode]:checked').value === 'new';
      document.querySelector('#tag-merge-existing').hidden = isNew;
      document.querySelector('#tag-merge-new').hidden = !isNew;
      preview();
    };
  bindTagSearch(document.querySelector('#tag-merge-target'), candidates);
  document.querySelector('#tag-merge-target').onchange = preview;
  for (const id of ['tag-merge-name', 'tag-merge-category'])
    document.getElementById(id).addEventListener('input', preview);
  preview();
  categoryInput?.(document.querySelector('#tag-merge-category'), categories);
}

export function publishedText(value) {
  const date = new Date(value || '');
  return Number.isFinite(date.getTime()) ? date.toLocaleString('zh-CN', {hour12: false}) : '—';
}

export function publishedInput(value) {
  const date = new Date(value || '');
  return Number.isFinite(date.getTime()) ? new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : '';
}
