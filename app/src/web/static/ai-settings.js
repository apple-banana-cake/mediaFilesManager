import {enhanceControls} from '/controls.js';

const vendorIcons = new Map([
  ['OpenAI',['OA','green']], ['Anthropic',['A','rust']], ['Google',['G','blue']],
  ['DeepSeek',['DS','blue']], ['OpenRouter',['OR','violet']], ['Groq',['Gq','rust']],
  ['智谱',['智','blue']], ['通义',['通','violet']], ['月之暗面',['K','blue']], ['Ollama',['Ol','green']]
]);

export function providerIcon(profile, esc) {
  const icon = vendorIcons.get(profile.provider);
  const label = icon ? profile.provider : profile.name;
  const [mark, color] = icon || [Array.from(label)[0] || 'A', 'slate'];
  return '<span class="ai-vendor '+color+'" title="'+esc(label)+'" aria-label="'+esc(label)+'">'+esc(mark)+'</span>';
}

export function showAIError(modal, esc, title, error, isCurrent) {
  if (!isCurrent()) return;
  const dialog = document.querySelector('#modal');
  if (dialog.open) {
    dialog.addEventListener('close', () => showAIError(modal, esc, title, error, isCurrent), {once:true});
    return;
  }
  if (modal(title, '<p>'+esc(error.message)+'</p>', null)) document.querySelector('#modal-cancel').textContent='关闭';
}

const gradeNames = new Map([['vision','图文通过'],['text','文字通过'],['failure','测试失败']]);
export function modelLabel(model, tests) {
  const grade = tests && Object.hasOwn(tests,model) && gradeNames.get(tests[model]);
  return grade ? model+' · '+grade : model;
}

export function bindAISettings(panel, {api, esc, hint, modal, closeModal}) {
  let profiles = [], activeId = '', catalogId = '', busy = false;
  let grades = Object.create(null), errors = new Map();
  let providers = new Map(), autoName = true;
  let formats, previousFormat;
  let lastEdited = '';
  const drafts = new Map();
  panel.innerHTML = '<header><h2>AI 连接 '+hint('AI 连接','aiConnections','保存服务地址和密钥并测试模型。打标和整理标签时均可切换模型。')+'</h2></header>'+
    '<div class="compact-toolbar ai-connection-nav" role="group" aria-label="管理 API"><button type="button" class="button" id="ai-new" disabled>新建 API</button><button type="button" class="button" id="ai-manage" disabled>编辑已有 API</button></div>'+
    '<fieldset class="ai-fields" aria-label="连接配置"><label>已保存的连接<select id="ai-profile"></select></label>'+
    '<label>连接名称<input id="ai-name" maxlength="120" placeholder="默认使用提供商名称"></label>'+
    '<label><span class="help-label">API 格式 '+hint('API 格式','aiConnections','OpenAI（GPT）请选择 Responses，可自动兼容 Chat Completions。Claude、Gemini 和 Ollama 可直接选择各自的原生接口。')+'</span><select id="ai-format" aria-label="API 格式"></select></label>'+
    '<label>服务地址<input id="ai-base" type="url" spellcheck="false"></label>'+
    '<label>API 密钥<input id="ai-key" type="password" autocomplete="new-password"></label>'+
    '<label class="ai-clear"><input id="ai-clear" type="checkbox">清除已保存的密钥</label>'+
    '<label>默认模型<select id="ai-model" aria-label="默认模型"></select></label>'+
    '<div class="compact-toolbar"><button class="button" data-ai="models">获取模型</button><span class="ai-test-control"><button class="button" data-ai="test" aria-describedby="ai-test-state">测试全部模型</button><span id="ai-test-state" data-state="untested" aria-live="polite">未测试</span></span></div>'+
    '<div class="compact-toolbar"><button class="button" data-ai="save">保存连接</button><button class="button" data-ai="delete">移除连接</button></div></fieldset>'+
    '<p class="hint">测试会逐个向目录中的模型发送合成色块图；不支持图片时尝试短文字，服务商可能按请求计费。使用 AI 时可直接选择模型。连接保存在本机库目录，Windows 按账户加密密钥，配置 ZIP 排除连接文件。</p><p class="hint" role="status"></p>';
  const el = key => panel.querySelector('#ai-'+key);
  const status = panel.querySelector('[role=status]');
  const fields = panel.querySelector('fieldset');
  function defaultName() {
    let url;
    try {
      url = new URL(el('base').value);
    } catch { return ''; }  // The address may still be incomplete.
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) return '';
    if (el('format').value === 'ollama') return 'Ollama';
    if (providers.has(url.host)) return providers.get(url.host);
    const host = url.hostname.replace(/\.$/,'');
    for (const [domain, name] of providers) {
      if (host === domain || host.endsWith('.'+domain)) return name;
    }
    return host.replace(/^\[|\]$/g,'').slice(0,120);
  }
  function fillDefaultName() {
    if (autoName) el('name').value = defaultName();
  }
  function showModels(names, preferred) {
    const select = el('model');
    const options = names.map(name => new Option(modelLabel(name, grades), name));
    if (!options.length) options.push(new Option('测试或保存时自动获取', ''));
    select.replaceChildren(...options);
    select.value = names.includes(preferred) ? preferred : names[0] || '';
    select.disabled = !names.length;
  }
  function displayTest(state='untested') {
    const indicator = el('test-state');
    indicator.dataset.state = state;
    indicator.textContent = ({untested:'未测试', pending:'测试中', success:'测试成功', failure:'测试失败'})[state];
  }
  function sameDestination(p) {
    return p && el('format').value===p.format && el('base').value.trim().replace(/\/+$/,'')===p.base;
  }
  function keyHint(p) {
    if (!p?.has_key) return '本机免密服务可留空';
    return sameDestination(p) ? '已保存，留空沿用' : '地址或格式已更改，请重新填写';
  }
  function sameAsSaved(p) {
    return sameDestination(p) && el('model').value.trim()===p.model && !el('key').value && !el('clear').checked;
  }
  function refreshTest() {
    const saved = profiles.find(p=>p.id===activeId);
    el('key').placeholder = keyHint(saved);
    const grade = grades[el('model').value];
    displayTest(grade ? (grade==='failure'?'failure':'success') : sameAsSaved(saved) ? saved.test_status : 'untested');
    status.textContent = errors.get(el('model').value) || '';
  }
  function connectionError(title, error) {
    showAIError(modal, esc, title, error, () => panel.isConnected && !panel.closest('[hidden]'));
  }
  function show(id='', models=[]) {
    catalogId = '';
    const p = profiles.find(v => v.id === id);
    activeId = p?.id || '';
    if (p) lastEdited = p.id;
    el('new').setAttribute('aria-pressed', String(!p));
    el('manage').setAttribute('aria-pressed', String(Boolean(p)));
    el('new').disabled = false;
    el('manage').disabled = !profiles.length;
    el('profile').parentElement.hidden = !p;
    el('profile').innerHTML = profiles.map(v=>'<option value="'+esc(v.id)+'">'+esc(v.name)+'</option>').join('');
    el('profile').value = activeId;
    el('name').value = p?.name || '';
    previousFormat = p?.format || 'responses';
    const options = Object.entries(formats).map(([id, preset]) => new Option(preset.label, id));
    if (previousFormat === 'chat') {
      const legacy = new Option('OpenAI Chat Completions（旧连接）', 'chat');
      legacy.disabled = true;
      options.push(legacy);
    }
    el('format').replaceChildren(...options);
    el('format').value = previousFormat;
    el('base').value = p?.base || formats.responses.base;
    autoName = !p?.name;
    fillDefaultName();
    el('key').value = '';
    el('key').placeholder = keyHint(p);
    el('clear').checked = false;
    el('clear').parentElement.hidden = !p?.has_key;
    grades = Object.assign(Object.create(null),p?.model_tests);
    errors = new Map();
    if (!models.length && p?.model) models = [...new Set([p.model,...Object.keys(grades)])];
    showModels(models, p?.model);
    panel.querySelector('[data-ai=delete]').hidden = !p;
    panel.querySelector('[data-ai=save]').textContent = p ? '保存更改' : '创建连接';
    status.textContent = '';
    displayTest(p?.test_status);
    enhanceControls(panel);
  }
  function form() {
    const data = {id:activeId, name:el('name').value, format:el('format').value, base:el('base').value, model:el('model').value};
    if (catalogId) data.catalog_id = catalogId;
    if (el('clear').checked || el('key').value) data.key = el('clear').checked ? '' : el('key').value;
    return data;
  }
  function switchView(id) {
    if (busy || id===activeId) return;
    drafts.set(activeId, {data:form(), names:Array.from(el('model').options,o=>o.value).filter(Boolean),
      autoName, grades, errors, testState:el('test-state').dataset.state, message:status.textContent, clear:el('clear').checked});
    const draft = drafts.get(id);
    drafts.delete(id);
    show(id, draft?.names);
    if (!draft) return;
    grades=draft.grades; errors=draft.errors;
    showModels(draft.names, draft.data.model);
    for (const key of ['format','name','base','key']) el(key).value = draft.data[key] || '';
    previousFormat = el('format').value;
    autoName = draft.autoName;
    catalogId = draft.data.catalog_id || '';
    el('clear').checked = draft.clear;
    el('key').placeholder = keyHint(profiles.find(p=>p.id===id));
    displayTest(draft.testState);
    status.textContent = draft.message;
    enhanceControls(panel);
  }
  async function testAll() {
    status.textContent='正在获取模型目录…';
    const data=form();
    const {models,catalog_id}=await api('/api/ai/models',{...data,test_all:true});
    catalogId=catalog_id;
    grades=Object.create(null); errors=new Map();
    showModels(models,data.model);
    let next=0, done=0;
    async function probe() {
      while (next<models.length) {
        const model=models[next++];
        const result=await api('/api/ai/test',{...data,model,catalog_id});
        grades[model]=result.grade;
        if(result.grade!=='vision') errors.set(model,result.message);
        status.textContent='已测试 '+(++done)+' / '+models.length+' 个模型';
      }
    }
    const workers=await Promise.allSettled(Array.from({length:Math.min(2,models.length)},probe));
    const stopped=workers.find(r=>r.status==='rejected');
    if(stopped) throw stopped.reason;
    const first=grade=>models.find(m=>grades[m]===grade);
    const preferred=models.includes(data.model) ? data.model : first('vision') || first('text') || models[0];
    showModels(models,preferred);
    const saved=profiles.find(p=>p.id===activeId);
    if(sameDestination(saved) && !el('key').value && !el('clear').checked) {
      saved.model_tests={...grades};
      saved.test_status=grades[saved.model] ? (grades[saved.model]==='failure'?'failure':'success') : 'untested';
    }
    refreshTest();
    const count=grade=>models.filter(m=>grades[m]===grade).length;
    status.textContent='已测试 '+done+' 个模型：图文通过 '+count('vision')+'，文字通过 '+count('text')+'，失败 '+count('failure')+'。'+(errors.get(preferred)||'');
    if(count('failure')===models.length) connectionError('连接测试失败',new Error(errors.get(preferred)));
  }
  async function action(op) {
    if (busy) return;
    busy = fields.disabled = true;
    const discoverOnSave = op==='save' && !el('model').value;
    if (op==='test') displayTest('pending');
    status.textContent = op === 'test' ? '正在测试连接…' : '正在处理…';
    try {
      if (op==='test') {
        await testAll();
        return;
      }
      if (op==='models') {
        const previous=el('model').value;
        const {models}=await api('/api/ai/models',form());
        showModels(models,previous);
        refreshTest();
        status.textContent='已获取 '+models.length+' 个模型。';
        return;
      }
      const result=await api('/api/ai/'+op,form());
      const names = result.models || Array.from(el('model').options,o=>o.value).filter(Boolean);
      profiles = result.profiles;
      drafts.delete(activeId);
      show(op==='save' ? result.id : profiles[0]?.id, op==='save' ? names : []);
      if (op==='delete') closeModal(false);
      status.textContent = op === 'save' ? '连接已保存' : '连接已移除';
    } catch (error) {
      status.textContent = error.message;
      if (op==='test') {
        displayTest('failure');
        connectionError('连接测试失败', error);
      } else if(op==='models' || discoverOnSave) connectionError('获取模型失败', error);
    }
    finally {busy = fields.disabled = false;}
  }
  el('profile').onchange = () => show(el('profile').value);
  el('new').onclick = () => switchView('');
  el('manage').onclick = () => switchView(profiles.find(p=>p.id===lastEdited)?.id || profiles[0]?.id);
  function destinationChanged() {
    const saved = profiles.find(p=>p.id===activeId);
    const reuse = sameDestination(saved) && !el('key').value && !el('clear').checked;
    catalogId=''; errors=new Map();
    grades=Object.assign(Object.create(null),reuse?saved.model_tests:null);
    showModels(reuse ? [...new Set([saved.model,...Object.keys(grades)])] : [], reuse ? saved.model : '');
    refreshTest();
  }
  el('format').onchange = () => {
    const format = el('format').value;
    if (format === previousFormat || !formats[format]) return;
    const previousBase = (formats[previousFormat] || formats.responses).base;
    const currentBase = el('base').value.trim().replace(/\/+$/,'');
    if ((!currentBase || currentBase === previousBase) && currentBase !== formats[format].base) {
      el('base').value = formats[format].base;
    }
    previousFormat = format;
    el('key').value = '';
    fillDefaultName();
    destinationChanged();
  };
  el('name').addEventListener('input', () => {autoName = !el('name').value.trim();});
  el('name').addEventListener('blur', fillDefaultName);
  el('base').addEventListener('input', fillDefaultName);
  for (const field of ['base','key']) el(field).addEventListener('input', destinationChanged);
  el('model').onchange = refreshTest;
  el('clear').onchange = destinationChanged;
  panel.onclick = e => {
    const op = e.target.closest('[data-ai]')?.dataset.ai;
    if (op === 'delete') modal('移除 AI 连接','移除后将清除这项连接及其密钥。',()=>action('delete'),'移除连接');
    else if (op) action(op);
  };
  fields.disabled = true;
  api('/api/ai/profiles',{}).then(result=>{
    profiles=result.profiles;
    providers=new Map(Object.entries(result.providers));
    formats=result.formats;
    show(profiles[0]?.id);
    fields.disabled=false;
  }).catch(e=>{status.textContent=e.message;});
}

