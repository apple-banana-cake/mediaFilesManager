import {pagination} from '/controls.js';
import {versionPanel} from '/versions.js';
import {catalog} from '/tool-catalog.js';

// Each registered tool gets a home card, a route title and a shared navigation entry.
export const tools = {
  source: {name:'找来源', description:'用关键词、图片、视频画面或声音片段，查找作品出处和配乐。', icon:'source'},
  duplicates: {name:'图片查重', description:'比较像素或查找相似画面，逐组核对并移除多余的图片。', icon:'duplicates'},
  board: {name:'灵感板',group:'媒体库',description:'把作品、局部画面、色卡和想法自由排在同一块画板上。',icon:'group'},
  organize: {name:'整理中心',group:'媒体库',description:'稍后整理、定位缺失资料，查看工具副本的来源。',icon:'tasks'},
  ...catalog
};

const checks = {
  pixels: {title:'检查像素相同的图片', name:'像素相同', url:'/api/storage/pixels', count:'pixel_count'},
  similar: {title:'检查相似图片', name:'画面相似', url:'/api/similar', count:'group_count'}
};
const pending = task => task && ['running','queued'].includes(task.status);
const matches = (task, check) => task.title === check.title || Number.isInteger(task[check.count]);
const progress = task => task.status === 'running' && task.progress
  ? `${task.message || '正在比较'} · ${task.progress}%` : task.message || '正在比较…';

export function renderTools(host, {icon, hint, esc, androidPage, api, toast}) {
  const entries = Object.entries(tools);
  const categories = ['查找与核对','图片处理','音视频与动图','媒体库'];
  const pinned = new Set();
  let saving = Promise.resolve();
  function restore(keys) {
    for (const key of keys) if (typeof key==='string' && Object.hasOwn(tools,key)) pinned.add(key);
  }
  if (!androidPage) {
    try { restore(JSON.parse(localStorage.getItem('mfm-tool-pins') || '[]')); } catch {}
  }
  host.innerHTML = `<div class="toolbox">
    <header class="tool-top"><h2 class="help-label">媒体工具 ${hint('媒体工具','tools','搜索工具或点星标置顶。临时素材不会入库，处理结果另存为副本。')}</h2>
      <input type="search" placeholder="搜索工具或用途" aria-label="搜索工具" maxlength="80"></header>
    <div class="tool-categories">${['全部',...categories].map((text,i)=>
      `<button type="button" data-category="${text}" aria-pressed="${!i}">${text}</button>`).join('')}</div>
    <div class="tool-sections"></div>
    <section class="tool-history" hidden><header><h2>最近的查重</h2>
      <button class="button subtle" type="button" data-route="tasks">全部任务 →</button>
    </header><div></div></section>
  </div>`;
  const sections = host.querySelector('.tool-sections'), search = host.querySelector('.tool-top input');
  const tabs = host.querySelector('.tool-categories');
  function draw() {
    const query = search.value.trim().toLowerCase();
    const filter = tabs.querySelector('[aria-pressed=true]').dataset.category;
    const sectionsByName = new Map(['已置顶',...categories].map(name=>[name,[]]));
    for (const [route,tool] of entries) {
      const category = tool.group || categories[0];
      if (filter!=='全部' && filter!==category) continue;
      if (!((tool.name+tool.description+category+(tool.help || '')).toLowerCase().includes(query))) continue;
      const star = pinned.has(route);
      sectionsByName.get(star && filter==='全部' && !query ? '已置顶' : category).push(`
        <div class="tool-tile">
          <button type="button" class="tool-card" data-route="${route}">
            <span class="tool-symbol">${icon(tool.icon)}</span><strong>${tool.name}</strong>
            <span class="tool-description">${tool.description}</span>
          </button>
          <button type="button" data-pin="${route}" aria-pressed="${star}" title="${star?'取消置顶':'置顶'}" aria-label="置顶${tool.name}">${icon('favorite')}</button>
        </div>`);
    }
    sections.innerHTML = [...sectionsByName].map(([name,tiles],i) => tiles.length ?
      `<section class="tool-section" data-tone="${i}"><h3>${name}</h3><div class="tool-grid">${tiles.join('')}</div></section>` : '').join('') ||
      '<p class="hint">没有匹配的工具，试试其他关键词或切换到「全部」。</p>';
  }
  search.oninput = draw;
  tabs.onclick = e => {
    const tab = e.target.closest('button');
    if (!tab) return;
    for (const node of tabs.children) node.setAttribute('aria-pressed',String(node===tab));
    draw();
  };
  sections.onclick = e => {
    const node = e.target.closest('[data-pin]');
    if (!node) return;
    const route = node.dataset.pin;
    if (pinned.has(route)) pinned.delete(route); else pinned.add(route);
    if (androidPage) {
      const pins=[...pinned];
      saving=saving.then(()=>api('/phone/pins',{pins})).catch(()=>toast('置顶未保存，请重试。',true));
    } else {
      try { localStorage.setItem('mfm-tool-pins',JSON.stringify([...pinned])); } catch {}
    }
    draw();
    sections.querySelector('[data-pin="'+route+'"]').focus({preventScroll:true});
  };
  draw();
  if (androidPage) {
    sections.inert=true;
    api('/phone/pins').then(({pins})=>{ restore(pins); draw(); })
      .catch(()=>toast('未能读取本机置顶工具。',true)).finally(()=>{sections.inert=false;});
  }
  const history = host.querySelector('.tool-history');
  sections.before(history);
  const list = history.querySelector('div');
  let lastContent;
  return tasks => {
    const recent = [];
    for (const task of tasks) {
      const method = Object.keys(checks).find(key => matches(task, checks[key]));
      if (!task.read_only && Object.hasOwn(catalog,task.tool)) {
        recent.push(`<div class="tool-task"><strong>${esc(task.title)}</strong><span>${esc(task.message)}</span>
          <button class="button" data-action="work-result" data-tool="${task.tool}" data-id="${esc(task.id)}">${pending(task)?'查看进度':task.status==='completed'?'查看结果':'重新处理'}</button></div>`);
        if (recent.length === 3) break;
        continue;
      }
      if (!method || (task.read_only && method === 'pixels')) continue;
      const count = task[checks[method].count];
      const label = task.status === 'completed' && Number.isInteger(count)
        ? `找到 ${count} 组` : progress(task);
      recent.push(`<div class="tool-task"><strong>${checks[method].name}</strong><span>${esc(label)}</span>
        <button class="button" type="button" data-action="${method === 'pixels'?'pixel':'similar'}-results" data-id="${esc(task.id)}">${pending(task)?'查看进度':task.status==='completed'?'查看结果':'重新检查'}</button></div>`);
      if (recent.length === 3) break;
    }
    const content = recent.join('');
    history.querySelector('h2').textContent = recent.some(row=>row.includes('work-result')) ? '最近的任务' : '最近的查重';
    history.hidden = !content;
    if (lastContent !== content) {
      list.innerHTML = content;
      lastContent = content;
    }
  };
}

export function renderDuplicates(host, {spec, page, api, hint, icon, esc, size, navigate, remove, pollTasks, prefs, toast}) {
  const method = spec.method === 'similar' ? 'similar' : 'pixels';
  const similar = method === 'similar', check = checks[method];
  const root = document.createElement('div');
  root.className = 'duplicate-tool';
  root.innerHTML = `
    <section class="check-options">
      <div class="check-modes" role="group" aria-label="查重方式">${Object.entries(checks)
        .map(([key, option]) => `<button type="button" data-check="${key}" aria-pressed="${method===key}">${option.name}</button>`).join('')}
      </div>
      <form class="check-form">
        <div>
          <h2 class="help-label">${check.title} ${hint(check.title,similar?'similar':'pixelDuplicates',similar?
            '按图像指纹的差异分组。同组的图片可能通过其他图片间接匹配，需要人工确认。':
            '检查静态图片的尺寸、像素、透明度和色彩资料。格式不同也能比较。')}</h2>
          <p>${similar?'适合查找缩放、压缩或略有改动的图片。':'适合查找文件名或格式不同、显示内容相同的静态图片。'}</p>
        </div>
        ${similar?`<div class="check-threshold">
          <span class="help-label"><label for="similar-threshold">相似阈值</label> ${hint('相似阈值','threshold')}</span>
          <output for="similar-threshold" aria-hidden="true"></output>
          <input id="similar-threshold" type="range" min="0" max="16" step="1" value="${Number(prefs.similar_threshold ?? 8)}"
            aria-describedby="similar-threshold-help">
          <small id="similar-threshold-help">0–16，越小越严格</small>
        </div>`:''}
        <div class="check-start"><button class="button primary" type="submit">${icon('search')}开始比较</button>
          <span data-available></span></div>
      </form>
      <div class="check-state"><span role="status"></span><button type="button" class="button" data-action="cancel-task" hidden>取消检查</button></div>
    </section>
    <div class="version-bar"><button class="button" type="button" data-families>已保存的版本</button>
      <button class="button" type="button" data-different>已确认不同</button>${hint('版本管理','versions','勾选两张或更多图片，核对各自的资料，设置主版本。')}</div>
    <section class="versions" hidden></section>
    <div class="check-results"></div>`;
  host.replaceChildren(root);
  const find = selector => root.querySelector(selector);
  const output = find('.check-results'), status = find('[role=status]');
  const start = find('[type=submit]'), cancel = find('[data-action=cancel-task]');
  let lastTasks=[];
  const versions=versionPanel(root,{api,esc,size,hint,toast,refresh(){
    loaded=null;update(lastTasks);
  }});
  find('[data-families]').onclick=()=>versions.list().catch(e=>toast(e.message,true));
  find('[data-different]').onclick=()=>versions.list(true).catch(e=>toast(e.message,true));
  const threshold = find('#similar-threshold');
  const thresholdValue = find('output[for=similar-threshold]');
  function showThresholdValue() {
    thresholdValue.value = threshold.value;
  }
  if (threshold) {
    showThresholdValue();
    threshold.oninput = () => {
      threshold.dataset.edited = '1';
      showThresholdValue();
    };
  }
  let submitting = false, active, counting = similar, available, loaded, revision = 0;
  function enableStart() {
    start.disabled = submitting || !!active || counting || available < 2;
    if (threshold) threshold.disabled = submitting || !!active;
  }
  if (similar) {
    start.disabled = true;
    find('[data-available]').textContent = '正在统计…';
    api('/api/similar').then(({comparable_images: count}) => {
      available = count;
      find('[data-available]').textContent = `可比较 ${count} 张图片` + (count < 2 ? '，至少需要 2 张' : '');
    }).catch(() => {
      find('[data-available]').textContent = '可比较数量未知';
    }).finally(() => {
      counting = false;
      enableStart();
    });
  }
  for (const tab of root.querySelectorAll('[data-check]')) tab.onclick = () => {
    if (tab.dataset.check !== method) navigate('duplicates', {method:tab.dataset.check});
  };
  find('form').onsubmit = async event => {
    event.preventDefault();
    if (start.disabled) return;
    submitting = true;
    enableStart();
    status.textContent = '正在排队…';
    try {
      const {task_id} = await api(check.url, similar ? {threshold:threshold.valueAsNumber} : {});
      if (root.isConnected) await navigate('duplicates', {method, task:task_id});
      await pollTasks();
    } catch (error) {
      submitting = false;
      enableStart();
      status.textContent = error.message;
    }
  };

  function picture(item) {
    const label = item.alias || item.name;
    const dimensions = item.width && item.height ? `${item.width} × ${item.height}` : '';
    const info = [item.format,dimensions,size(item.size)].filter(Boolean)
      .map(text => `<span>${esc(text)}</span>`).join(' · ');
    return `<article class="check-picture">
      <button class="check-preview" type="button" data-open="${item.id}" aria-label="查看${esc(label)}">
        <img src="/thumb/${item.id}" loading="lazy" alt="${esc(label)}">
      </button>
      <label><input type="checkbox" data-candidate="${item.id}" aria-label="选择${esc(label)}">
        <strong title="${esc(item.name)}">${item.favorite?'★ ':''}${esc(label)}</strong>
        <small>${info}</small></label>
    </article>`;
  }

  function showResults(task, result) {
    if (similar && Number.isInteger(result.threshold) && !threshold.dataset.edited) {
      threshold.value = result.threshold;
      showThresholdValue();
    }
    if (!result.count) {
      output.innerHTML = `<div class="check-empty">${icon('duplicates')}
        <h3>${task[check.count]?'没有待核对的图片组':'没有发现'+check.name+'的图片'}</h3>
        <p>${similar?'可以调整相似阈值后重新比较。':'可切换到「画面相似」继续查找。'}</p></div>`;
      return;
    }
    const detail = similar && Number.isInteger(result.threshold) ? ' · 阈值 '+result.threshold : '';
    output.innerHTML = `<header class="check-summary">
        <div><h2>待核对 · ${result.count} 组，${result.total} 张${detail}</h2>
        <p>点图片查看详情，勾选文件名旁的方框移除多余项。${result.pages>1?'勾选仅限当前页。':''}</p></div>
        <button type="button" class="button" data-clear-check hidden>清空选择</button>
        <button type="button" class="button" data-versions hidden>核对资料与版本</button>
        <button type="button" class="button" data-compare-check hidden>对比两张图</button>
        <button type="button" class="button" data-remove-check disabled>移除所选</button>
      </header>
      ${result.groups.map(group => `<section class="check-group"><h3>第 ${group.number} 组 <span>${group.total} 张${group.total>group.items.length?
        ` · 当前 ${group.start+1}–${group.start+group.items.length}`:''}</span></h3>
        <div class="check-pictures">${group.items.map(picture).join('')}</div></section>`).join('')}
      <div class="pagination">${pagination(result.page,result.pages,'data-check-page','查重结果')}</div>`;
    const chosen = () => [...new Set([...output.querySelectorAll('[data-candidate]:checked')].map(input=>Number(input.dataset.candidate)))];
    const review=find('[data-versions]');
    review.onclick=()=>versions.compare(chosen()).catch(e=>toast(e.message,true));
    const clear = find('[data-clear-check]'), discard = find('[data-remove-check]');
    const compare = find('[data-compare-check]');
    compare.onclick = () => navigate('compare',{pictures:chosen()});
    function selectionChanged() {
      const count = chosen().length;
      clear.hidden = discard.disabled = !count;
      review.hidden=count<2;
      compare.hidden = count!==2;
      discard.textContent = count ? `移除所选（${count}）` : '移除所选';
    }
    output.onchange = selectionChanged;
    clear.onclick = () => {
      for (const input of output.querySelectorAll('[data-candidate]')) input.checked = false;
      selectionChanged();
    };
    discard.onclick = () => {
      const ids = new Set(chosen());
      const names = result.groups.flatMap(group => group.items.filter(item=>ids.has(item.id)).map(item=>item.name));
      const wholeGroup = result.groups.some(group => group.total === group.items.length &&
        group.items.every(item=>ids.has(item.id)));
      remove([...ids], {names, wholeGroup, peers:result.groups.map(group=>group.items.map(r=>r.id))});
    };
    for (const step of output.querySelectorAll('[data-check-page]')) step.onclick = () =>
      navigate('duplicates', {method, task:task.id}, Number(step.dataset.page));
  }

  return update;
  async function update(tasks){
    if (!root.isConnected || submitting) return;
    lastTasks=tasks;
    const relevant = tasks.filter(t => matches(t,check) && (similar || !t.read_only));
    active = relevant.find(pending);
    enableStart();
    const task = spec.task ? relevant.find(t=>t.id===spec.task) : relevant[0];
    cancel.hidden = !pending(task) || !!task.read_only;
    if (pending(task)) cancel.dataset.id = task.id;
    if (!task) {
      if (loaded) { revision++; loaded = null; output.replaceChildren(); }
      status.textContent = spec.task ? '未找到此任务，可重新检查。' : '尚未检查。只列出候选图片，不会自动移除。';
      return;
    }
    const message = pending(task) ? progress(task) : task.message;
    if (status.textContent !== message) status.textContent = message;
    const key = task.id + task.status;
    if (loaded === key) return;
    loaded = key;
    const ticket = ++revision;
    output.replaceChildren();
    if (task.status !== 'completed') return;
    try {
      const query = new URLSearchParams({id:task.id, page, review:1});
      const data = await api(check.url+'?'+query);
      if (root.isConnected && ticket === revision) showResults(task,data);
    } catch (error) {
      if (root.isConnected && ticket === revision) output.textContent = error.message;
    }
  };
}
