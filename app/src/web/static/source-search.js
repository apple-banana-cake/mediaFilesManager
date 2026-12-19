import {bindDetailDismiss, pagination} from '/controls.js';
import {linkList} from '/links.js';
import {playbackKind} from '/playback.js';
import {readResponse} from '/dialog.js';

const engines = [
  ['必应', 'https://www.bing.com/search?q='],
  ['Google', 'https://www.google.com/search?q='],
  ['百度', 'https://www.baidu.com/s?wd='],
  ['哔哩哔哩', 'https://search.bilibili.com/all?keyword='],
  ['YouTube', 'https://www.youtube.com/results?search_query='],
  ['网易云音乐', 'https://music.163.com/#/search/m/?type=1&s=']
];
const services = {
  picture: [
    ['Google 智能镜头', 'https://images.google.com/', '查相似画面和网页'],
    ['必应视觉搜索', 'https://www.bing.com/visualsearch', '粘贴画面查找'],
    ['SauceNAO', 'https://saucenao.com/', '查插画和动画出处'],
    ['TinEye', 'https://tineye.com/', '找同图的其他版本']
  ],
  sound: [
    ['AHA Music', 'https://aha-music.com/identify-songs-music-recognition-online', '识别音频或视频中的歌曲'],
    ['AudioTag', 'https://audiotag.info/', '通过声音片段查曲名']
  ]
};

function download(blob, name) {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 30000);
}

function pictureBlob(media) {
  const w = media.videoWidth || media.naturalWidth, h = media.videoHeight || media.naturalHeight;
  if (!w || !h || media.seeking || media.readyState < 2) throw new Error('请等待画面加载完成，或换一个播放位置。');
  // Draw only the displayed pixels. Do not transfer the source file or its metadata.
  const canvas = document.createElement('canvas');
  const scale = Math.min(1, 1600 / Math.max(w,h));
  canvas.width = Math.max(1, Math.round(w * scale));
  canvas.height = Math.max(1, Math.round(h * scale));
  canvas.getContext('2d').drawImage(media, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve, reject) => canvas.toBlob(blob => {
    if (blob) resolve(blob);
    else reject(new Error('无法保存画面，请更换图片或视频。'));
  }, 'image/png'));
}

function fileKind(file) {
  const type = file.type.split('/')[0];
  if (['image','video','audio'].includes(type)) return type;
  if (/\.(png|jpe?g|webp|gif|avif|bmp)$/i.test(file.name)) return 'image';
  if (/\.(mkv|mov|webm|avi|m4v|mp4)$/i.test(file.name)) return 'video';
  if (/\.(ogg|aac|flac|wav|m4a|mp3|opus)$/i.test(file.name)) return 'audio';
  return '';
}

export function createSourceSearch({api, esc, icon, hint, title, androidPage, meta}) {
  const dialog = document.createElement('dialog');
  dialog.className = 'source-dialog';
  dialog.setAttribute('aria-label', '找来源');
  document.body.append(dialog);
  bindDetailDismiss(dialog, close);
  let root, version = 0, fileUrl, clipRequest;
  const find = selector => root.querySelector(selector);
  const input = () => find('[data-source-query]');
  const message = text => { find('.source-status').textContent = text; };

  function release() {
    version++;
    clipRequest?.abort();
    clipRequest = null;
    const player = root?.querySelector('video,audio');
    if (player) {
      player.pause();
      player.removeAttribute('src');
      player.load();
    }
    if (fileUrl) URL.revokeObjectURL(fileUrl);
    fileUrl = null;
  }

  function close() {
    release();
    if (dialog.open) dialog.close();
    root?.remove();
    root = null;
  }

  function mount(host) {
    root = document.createElement('div');
    root.className = 'source-finder';
    root.innerHTML = `
      <header class="source-heading">
        <h2>在网上找来源 ${hint('找来源','sourceSearch','输入关键词搜网页，或准备画面和声音到外部网站识别。不会自动发送媒体。')}</h2>
        ${host === dialog ? '<button type="button" class="icon-button" data-source-close aria-label="关闭找来源" autofocus>×</button>' : ''}
      </header>
      <div class="source-layout">
        <section class="source-object" aria-label="用于查找的媒体">
          <div class="source-preview source-picker" hidden></div>
          <div class="source-preview"></div>
          <div class="source-file-info" hidden></div>
          <div class="source-file-actions">
            <button type="button" class="button" data-source-file>选择本机文件</button>
            <button type="button" class="button" data-source-library>从媒体库选择</button>
            <input type="file" accept="image/*,video/*,audio/*,.mkv,.flac,.m4a" hidden>
          </div>
          <div class="source-links"></div>
        </section>
        <div class="source-methods">
          <form class="source-text">
            <label for="source-query">用关键词搜索</label>
            <div class="source-query-row">
              <input id="source-query" type="search" data-source-query maxlength="300" autocomplete="off" spellcheck="false" placeholder="输入作品名、作者、歌词或台词">
              <button class="button primary" type="submit" data-engine="0">${icon('search')}必应搜索</button>
            </div>
            <div class="source-terms"></div>
            <div class="source-engines"><span>也可以用</span>${engines.slice(1).map(([name],i) =>
              `<button type="submit" data-engine="${i+1}">${name}</button>`).join('')}</div>
          </form>
          <section class="source-tools">
            <div class="source-tabs" role="group" aria-label="按内容查找">
              <button type="button" data-method="picture">${icon('image')}以图搜图</button>
              <button type="button" data-method="sound">${icon('audio')}听歌识曲</button>
            </div>
            <div class="source-instructions"></div>
            <div class="source-services"></div>
          </section>
          <p class="source-privacy">搜索只发送输入框中的文字。外部识别网站需手动粘贴或上传媒体。</p>
        </div>
      </div>
      <p class="source-status" role="status"></p>`;
    host.replaceChildren(root);
    find('[data-source-close]')?.addEventListener('click', close);
    const picker = find('input[type=file]');
    find('[data-source-file]')?.addEventListener('click', () => picker.click());
    picker.onchange = () => { useFile(picker.files[0]); picker.value=''; };
    find('[data-source-library]').onclick = () => choose();
    find('.source-text').onsubmit = event => {
      event.preventDefault();
      const query = input().value.trim();
      if (!query) {
        message('请先输入作品名、作者或其他线索。');
        input().focus();
        return;
      }
      const engine = engines[Number(event.submitter?.dataset.engine || 0)];
      const link = document.createElement('a');
      link.href = engine[1] + encodeURIComponent(query);
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.click();
      message('');
    };
    display();
  }

  function page(host) {
    if (root?.parentElement !== host) {
      close();
      mount(host);
    }
  }

  function open(id, player) {
    const at = player?.currentTime || 0;
    player?.pause();
    close();
    mount(dialog);
    dialog.showModal();
    load(id, at);
  }

  function useFile(file) {
    if (!file || !root) return;
    const media_type = fileKind(file);
    if (!media_type) return message('请选择图片、音频或视频文件。');
    display({original_name:file.name, media_type}, file);
  }

  async function load(id, at=0) {
    const ticket = ++version;
    message('正在读取作品信息…');
    try {
      const item = await api('/api/detail?id=' + id);
      if (ticket !== version) return;
      if (item.media_type === 'group') return choose(item);
      display(item, null, at);
    } catch (error) {
      if (ticket === version) message(error.message);
    }
  }

  function showPicker(visible) {
    const picker = find('.source-picker');
    picker.hidden = !visible;
    if (!visible) picker.replaceChildren();
    find('.source-preview:not(.source-picker)').hidden = visible;
    find('[data-source-library]').hidden = visible;
  }

  async function choose(group, page=0, keyword='') {
    const ticket = ++version;
    find('.source-player :is(video,audio)')?.pause();
    showPicker(true);
    const preview = find('.source-picker');
    message('');
    preview.innerHTML = `<div class="source-picker-head"><b>${group?'选择组内媒体':'选择库内媒体'}</b>
      <button type="button" class="icon-button" data-picker-close aria-label="取消选择">×</button></div>
      ${group?'':`<form><input type="search" autocomplete="off" aria-label="查找库内媒体" placeholder="输入名称查找" value="${esc(keyword)}"><button class="button">查找</button></form>`}
      <div class="source-choices">正在读取…</div><div class="pagination"></div>`;
    find('[data-picker-close]').onclick = () => {
      version++;
      showPicker(false);
      message('');
    };
    const form = preview.querySelector('form');
    if (form) form.onsubmit = e => { e.preventDefault(); choose(null,0,form.querySelector('input').value.trim()); };
    try {
      const params = new URLSearchParams({offset:page*60});
      if (group) params.set('id', group.id);
      else params.set('spec', JSON.stringify({keyword}));
      const data = await api((group?'/api/members?':'/api/media?') + params);
      if (ticket !== version) return;
      const choices = find('.source-choices');
      choices.innerHTML = data.items.map(row =>
        `<button type="button" data-pick="${row.id}" title="${esc(title(row))}">
          <img src="/thumb/${row.id}" alt="" loading="lazy"><span>${esc(title(row) || '未命名')}${row.media_type==='group'?' · 组':''}</span></button>`
      ).join('') || '没有可选媒体';
      choices.onclick = event => {
        const item = event.target.closest('[data-pick]');
        if (item) load(Number(item.dataset.pick));
      };
      const pager = find('.pagination');
      pager.innerHTML = pagination(page,Math.ceil(data.total/60),'data-pick-page','可选媒体');
      pager.onclick = event => {
        const step = event.target.closest('[data-pick-page]');
        if (step) choose(group,Number(step.dataset.page),keyword);
      };
    } catch (error) {
      if (ticket === version) find('.source-choices').textContent = error.message;
    }
  }

  function display(item, file, at=0) {
    release();
    message('');
    showPicker(false);
    const preview = find('.source-preview:not(.source-picker)');
    const kind = item && playbackKind(item);
    const name = item ? title(item) : '';
    const original = item?.original_name?.replace(/\.[a-z0-9]{1,8}$/i,'') || '';
    const query = item?.alias || original;
    input().value = query.slice(0,300);
    const suggestions = [...new Set([query,original,...(item?.authors||[]).map(a=>a.name),
      ...(item?.tags||[]).map(t=>t.name)].filter(Boolean))].slice(0,6);
    const terms = find('.source-terms');
    terms.innerHTML = suggestions.map(term => `<button type="button" title="${esc(term)}">${esc(term)}</button>`).join('');
    terms.onclick = event => {
      if (event.target.matches('button')) {
        input().value = event.target.textContent.slice(0,300);
        input().select();
      }
    };
    const info = find('.source-file-info');
    info.hidden = !item;
    info.innerHTML = item ? `<strong>${esc(name || '未命名作品')}</strong><button type="button" class="icon-button" aria-label="清除媒体">×</button>` : '';
    if (item) info.querySelector('button').onclick=()=>display();
    const links = linkList(item?.links, esc);
    find('.source-links').innerHTML = links ? '<b>已记录的来源</b>'+links : '';
    preview.className = 'source-preview';
    if (!item) {
      preview.innerHTML = `<div class="source-empty">
        <span class="source-symbol">${icon('source')}</span>
        <strong>${androidPage?'选择要查找的媒体':'拖入媒体，或粘贴图片'}</strong>
        <span>图片、音频、视频 · 不会导入媒体库</span>
      </div>`;
    } else if (item.missing || !['audio','video','image'].includes(kind)) {
      preview.textContent='无法预览此文件，仍可用关键词查找。';
    } else {
      const media = document.createElement(kind==='image' ? 'img' : kind);
      media.setAttribute('aria-label', name);
      preview.classList.add('source-player');
      preview.replaceChildren();
      if (kind === 'audio') preview.innerHTML = icon('audio');
      if (kind !== 'image') {
        media.controls=true;
        media.preload='auto';
        if (at) media.addEventListener('loadedmetadata',()=>{media.currentTime=at;},{once:true});
      } else media.alt = name;
      media.onerror = () => {
        if (preview.contains(media)) message('无法预览此格式。可以用关键词搜索，或到识别网站选择原文件。');
      };
      preview.append(media);
      if (file) fileUrl=URL.createObjectURL(file);
      media.src = fileUrl || (kind==='image'?'/preview/':'/media/') + item.id;
    }
    methods(item, kind==='audio'?'sound':'picture');
  }

  function methods(item, method='picture') {
    const kind = item && playbackKind(item);
    const sound = method==='sound';
    const media = find('.source-player :is(img,video,audio)');
    const tools = find('.source-instructions');
    for (const tab of root.querySelectorAll('[data-method]')) {
      tab.hidden = !!item && ((kind==='audio' && tab.dataset.method!=='sound') ||
        ((kind==='image' || item.media_type==='animation') && tab.dataset.method!=='picture'));
      tab.setAttribute('aria-pressed',String(tab.dataset.method===method));
      tab.onclick = () => { message(''); methods(item,tab.dataset.method); };
    }
    const clip = sound && media && item?.id && meta().ffmpeg;
    const visual = !sound && media && (kind==='image'||kind==='video');
    const explanation = sound
      ? (clip ? '将播放进度移到有音乐的位置，保存声音片段，再到下方网站上传识别。'
              : '在下方网站选择音频或视频文件，查找曲名和歌手。')
      : (visual ? (kind==='video' ? '暂停在有辨识度的画面，复制或保存这一帧，再到下方网站搜图。'
              : '复制或保存画面，在下方网站粘贴或上传，查找原图和出处。')
              : '选择下方网站上传图片。要用视频画面查找，请先选择视频。');
    tools.innerHTML = `<p>${explanation}</p>${clip ?
      '<button type="button" class="button" data-clip>保存 20 秒声音</button>' :
      visual ? '<button type="button" class="button" data-copy-frame>复制画面</button> <button type="button" class="button" data-save-frame>保存画面</button>' : ''}`;
    if (clip) find('[data-clip]').onclick = event => saveClip(event.currentTarget,item.id,media);
    if (visual) {
      find('[data-save-frame]').onclick = () => useFrame(media,false);
      find('[data-copy-frame]').onclick = () => useFrame(media,true);
    }
    find('.source-services').innerHTML = services[method].map(([name,url,note]) =>
      `<a href="${url}" target="_blank" rel="noopener noreferrer"><span><b>${name}</b><small>${note}</small></span><span aria-hidden="true">↗</span></a>`
    ).join('');
  }

  async function useFrame(media, copy) {
    const ticket = version;
    try {
      media.pause?.();
      const image = await pictureBlob(media);
      if (ticket !== version) return;
      if (copy) {
        if (!navigator.clipboard?.write || !window.ClipboardItem) throw new Error('无法复制，请改用「保存画面」。');
        await navigator.clipboard.write([new ClipboardItem({'image/png':image})]);
        if (ticket === version) message('画面已复制，可在支持粘贴的搜图网站粘贴。');
      } else {
        if (androidPage) await api('/phone/save-frame',{}, {body:image,headers:{'Content-Type':'image/png'}});
        else download(image,'search-frame.png');
        message('已请求保存画面，请在搜图网站选择该图片。');
      }
    } catch (error) {
      if (ticket === version) message(error.name==='NotAllowedError'?'无法访问剪贴板，请改用「保存画面」。':error.message);
    }
  }

  async function saveClip(button, id, media) {
    if (clipRequest) return;
    const request = clipRequest = new AbortController();
    media.pause();
    button.disabled = true;
    message(androidPage?'正在电脑截取声音…':'正在本机截取声音…');
    try {
      const response = await fetch('/api/source-clip',{
        method:'POST',signal:request.signal,
        headers:{'Content-Type':'application/json','X-Library-Token':meta().token},
        body:JSON.stringify({id,start:media.currentTime})
      });
      if (!response.ok) await readResponse(response);
      const blob = await response.blob();
      if (request.signal.aborted) return;
      if (androidPage) await api('/phone/save-clip',{}, {body:blob,headers:{'Content-Type':'audio/wav'}});
      else download(blob,'search-audio.wav');
      message('已请求保存声音片段，不足 20 秒时截到文件结尾。');
    } catch (error) {
      if (!request.signal.aborted) message(error.message);
    } finally {
      if (clipRequest === request) clipRequest = null;
      button.disabled = false;
    }
  }

  return {
    page, open, close, useFile,
    focus() { input().focus(); },
    get active() { return !!root?.isConnected; },
    get acceptsInput() { return dialog.open || (this.active && !document.querySelector('dialog[open]')); },
    get dialogOpen() { return dialog.open; }
  };
}
