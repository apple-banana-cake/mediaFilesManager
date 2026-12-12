import {enhanceControls, pagination} from '/controls.js';
import {bindAISettings} from '/ai-settings.js';

const storageModes = {
  balanced: ['均衡模式', '检查中小文件，只在预计能明显省空间时压缩。'],
  space: ['空间优先', '检查更多文件，尽量节省空间。后台整理可能需要更久。'],
  speed: ['速度优先', '空间充足时逐步解除磁盘无损压缩。']
};

const encodingLabels = {original: '原件保留', smart: '智能无损', compact: '极致节省'};
const qualityLabels = {high: '高画质', balanced: '均衡', small: '小体积'};
const encodingDescriptions = {
  original: '保留现有文件格式和画质，停止后续转换。已替换的原件需要从备份恢复。',
  smart: '尝试把 PNG 和循环 GIF 转为无损 WebP，逐帧检查像素。文件格式会改变。',
  compact: '包含智能无损。另将合适的 JPEG 转为 AVIF，普通 H.264 视频转为 AV1。会损失细节，部分设备可能无法播放。'
};

function bindStorageAnalysis(view, {api, fail, pollTasks}) {
  const jobs = [
    ['estimate', '空间优化预估', '尚未试压', () => ({
      media_encoding: view.querySelector('#storage-encoding').value,
      media_quality: view.querySelector('#storage-quality').value
    })],
    ['pixels', '检查像素相同的图片', '尚未检查', () => ({})]
  ].map(([key, title, initial, body]) => {
    const start = view.querySelector('#storage-' + key);
    const output = view.querySelector('#storage-' + key + '-status');
    const results = view.querySelector('#storage-pixel-results');
    start.onclick = async () => {
      start.disabled = true;
      output.textContent = '正在排队…';
      try {
        await api('/api/storage/' + key, body());
        await pollTasks();
      } catch (error) {
        start.disabled = false;
        output.textContent = initial;
        fail(error.message);
      }
    };
    return tasks => {
      const task = tasks.find(item => item.title === title);
      if (!task) return;
      const active = ['running', 'queued'].includes(task.status);
      start.dataset.busy = active ? '1' : '';
      start.disabled = active || (key === 'estimate' && body().media_encoding === 'original');
      output.textContent = task.message + (active ? ' · 可到「任务」取消' : '');
      if (key === 'pixels') {
        results.hidden = !task.pixel_count;
        results.dataset.id = task.id;
      }
    };
  });
  return tasks => jobs.forEach(update => update(tasks));
}

function bindMaintenance(view, {api, size}) {
  const icons = view.querySelector('#settings-icons');
  const files = view.querySelector('#settings-files');
  const logs = view.querySelector('#settings-logs');
  const retry = view.querySelector('[data-action="icons-failed"]');
  const all = view.querySelector('[data-action="icons-all"]');
  let iconRequest = 0, libraryRequest = 0, nextIconCheck = 0;

  async function refreshIcons() {
    const request = ++iconRequest;
    nextIconCheck = Infinity;
    try {
      const result = await api('/api/icons/status');
      if (!icons.isConnected || request !== iconRequest) return;
      const {total, failed, pending, active} = result;
      const states = [failed ? `获取失败 ${failed} 个` : '没有获取失败的图标'];
      if (pending) states.push(`待获取 ${pending} 个`);
      if (active) states.push('正在获取');
      icons.textContent = total ? states.join(' · ') : '尚无网站图标';
      retry.disabled = active || failed === 0;
      all.disabled = active || total === 0;
      nextIconCheck = Date.now() + (active ? 1500 : 15000);
    } catch (error) {
      if (!icons.isConnected || request !== iconRequest) return;
      icons.textContent = '无法读取图标状态：' + error.message;
      retry.disabled = all.disabled = false;
      nextIconCheck = Date.now() + 10000;
    }
  }

  async function refreshLibrary() {
    const request = ++libraryRequest;
    try {
      const result = await api('/api/settings/maintenance');
      if (!files.isConnected || request !== libraryRequest) return;
      const {missing_files, missing_thumbnails, comparable_images, log_bytes} = result;
      const thumbs = missing_thumbnails === null ? '缩略图数量未知' : `缺失缩略图 ${missing_thumbnails} 张`;
      files.textContent = `已知失效路径 ${missing_files} 个 · 可比较图片 ${comparable_images} 张 · ${thumbs}`;
      logs.textContent = log_bytes === null ? '日志占用未知' : `日志占用 ${log_bytes ? size(log_bytes) : '0 B'}`;
    } catch (error) {
      if (!files.isConnected || request !== libraryRequest) return;
      files.textContent = '无法读取媒体维护状态：' + error.message;
      logs.textContent = '日志占用未知';
    }
  }

  refreshLibrary();
  refreshIcons();
  return reason => {
    if (!icons.isConnected) return;
    if (reason === 'library') refreshLibrary();
    if (reason === 'icons' || Date.now() >= nextIconCheck) refreshIcons();
  };
}

function bindStorageSettings(view, {prefs, api, save, fail, modal, closeModal, size}) {
  const select = view.querySelector('#storage-mode');
  const description = view.querySelector('#storage-description');
  const status = view.querySelector('#storage-status');
  const retry = view.querySelector('#storage-retry');
  const lossy = view.querySelector('#storage-lossy');
  const lossyStatus = view.querySelector('#storage-lossy-status');
  const encoding = view.querySelector('#storage-encoding');
  const quality = view.querySelector('#storage-quality');
  const apply = view.querySelector('#storage-apply');
  const estimate = view.querySelector('#storage-estimate');
  const pause = view.querySelector('#storage-pause');
  const section = select.closest('section');
  function syncEncoding(reset = false) {
    if (reset) {
      encoding.value = prefs.media_encoding;
      quality.value = prefs.media_quality;
    }
    const compact = encoding.value === 'compact';
    const current = prefs.media_lossy_enabled ? '同格式有损压缩' : encodingLabels[prefs.media_encoding];
    const level = prefs.media_encoding === 'compact' ? ' · ' + qualityLabels[prefs.media_quality] : '';
    view.querySelector('#storage-current').textContent = '当前使用「' + current + '」' + level +
      (prefs.storage_paused ? ' · 已暂停' : '');
    view.querySelector('#storage-plan').textContent = encodingDescriptions[encoding.value];
    view.querySelector('#storage-level').hidden = !compact;
    estimate.disabled = encoding.value === 'original' || !!estimate.dataset.busy;
    apply.disabled = !prefs.media_lossy_enabled && encoding.value === prefs.media_encoding &&
      (!compact || quality.value === prefs.media_quality);
    pause.textContent = prefs.storage_paused ? '继续整理' : '暂停整理';
    lossy.disabled = prefs.media_encoding !== 'original';
    enhanceControls(section);
  }
  syncEncoding(true);
  encoding.onchange = quality.onchange = () => syncEncoding();
  apply.onclick = () => {
    const mode = encoding.value;
    const changes = {media_encoding:mode, media_quality:quality.value, media_lossy_enabled:false};
    if (mode === 'original') return change(() => save(changes));
    const compact = mode === 'compact';
    modal('应用「' + encodingLabels[mode] + '」？',
      '<p>' + encodingDescriptions[mode] + (compact ? '已选画质为「' + qualityLabels[quality.value] + '」。' : '') + '</p>' +
      '<p>后台会处理已有和以后导入的媒体。文件至少小 10% 且实际占用降低时，会永久替换库内文件。下载和导出使用转换后的版本。</p>' +
      '<p>请先单独备份原件。切回原件保留无法撤销替换，配置备份不包含原件。</p>',
      () => {
        closeModal(false);
        if (apply.isConnected) return change(() => save({...changes, encoding_confirmed:true, lossy_confirmed:compact}));
      }, '确认替换符合条件的原件');
  };
  pause.onclick = () => change(() => save({storage_paused: !prefs.storage_paused}));
  let revision = 0, nextCheck = 0;
  select.value = prefs.media_storage_mode;
  lossy.checked = prefs.media_lossy_enabled === true;
  description.textContent = storageModes[select.value][1];

  async function refresh() {
    const request = ++revision;
    nextCheck = Infinity;
    try {
      const result = await api('/api/storage/status');
      if (request !== revision || !select.isConnected) return;
      const {supported, phase, checked, compressed, decompressed, failed} = result;
      const active = phase === 'waiting' || phase === 'running';
      retry.disabled = active || phase === 'paused';
      if (phase === 'paused') {
        status.textContent = '已暂停自动整理。继续后从尚未完成的文件开始。';
      } else if (phase === 'unsupported') {
        status.textContent = '当前媒体盘不支持文件压缩（NTFS 无损压缩）。';
      } else {
        const phaseName = {waiting: '等待后台整理', running: '正在后台整理', done: '本轮整理完成', error: '本轮整理未完成'}[phase] || '正在检查';
        const support = supported ? '当前媒体盘支持无损压缩。' : phase === 'waiting' ? '' : '当前媒体盘不支持文件压缩（NTFS 无损压缩）。';
        status.textContent = support + phaseName + '：已检查 ' + checked + ' 项，压缩 ' + compressed +
          ' 项，解压 ' + decompressed + ' 项' + (failed ? '，失败 ' + failed + ' 项。可重新检查。' : '。');
      }
      if (typeof result.lossy_enabled === 'boolean') {
        lossy.checked = prefs.media_lossy_enabled = result.lossy_enabled;
      }
      if (typeof result.paused === 'boolean') prefs.storage_paused = result.paused;
      syncEncoding();
      if (Number.isInteger(result.lossy_converted) && Number.isFinite(result.lossy_saved_bytes)) {
        const saved = result.lossy_saved_bytes ? size(result.lossy_saved_bytes) : '0 B';
        lossyStatus.textContent = `库内已压缩 ${result.lossy_converted} 项，文件共减小 ${saved}。` +
          (result.lossy_failed ? `本轮失败 ${result.lossy_failed} 项。` : '');
      } else {
        lossyStatus.textContent = active ? '正在读取有损压缩统计…' : '有损压缩统计暂不可用。';
      }
      nextCheck = Date.now() + (active ? 1500 : 30000);
    } catch (error) {
      if (request !== revision || !select.isConnected) return;
      status.textContent = '无法读取媒体盘状态：' + error.message;
      lossyStatus.textContent = '有损压缩统计暂不可用。';
      retry.disabled = false;
      nextCheck = Date.now() + 30000;
    }
  }

  async function change(work) {
    ++revision;
    nextCheck = Infinity;
    select.disabled = retry.disabled = lossy.disabled = pause.disabled = apply.disabled = true;
    try {await work();}
    catch (error) {
      fail(error.message);
    }
    finally {
      select.disabled = lossy.disabled = pause.disabled = false;
      syncEncoding();
      lossy.checked = prefs.media_lossy_enabled === true;
      select.value = prefs.media_storage_mode;
      description.textContent = storageModes[select.value][1];
      if (select.isConnected) await refresh();
    }
  }

  select.onchange = () => change(() => save({media_storage_mode: select.value}));
  lossy.onchange = () => {
    const enabling = lossy.checked;
    lossy.checked = prefs.media_lossy_enabled === true;
    if (!enabling) return change(() => save({media_lossy_enabled: false}));
    modal('启用有损压缩？',
      '<p>后台会处理已入库和以后导入的受支持图片和 MP4 视频。体积至少减小 10% 时，压缩版本会替换库内原件，画面细节可能永久丢失。</p>' +
      '<p>以后查看、下载和导出都会使用压缩版本。关闭此项无法恢复原画质。需要保留原件时，请先单独备份媒体文件。</p>',
      () => {
        closeModal(false);
        if (lossy.isConnected)
          return change(() => save({media_lossy_enabled: true, lossy_confirmed: true}));
      }, '确认启用有损压缩');
  };
  retry.onclick = () => change(() => api('/api/storage/retry', {}));
  refresh();
  return (changed = false) => {
    if (!select.isConnected || select.disabled) return;
    if (changed) {
      syncEncoding(true);
      select.value = prefs.media_storage_mode;
      description.textContent = storageModes[select.value][1];
      lossy.checked = prefs.media_lossy_enabled;
      enhanceControls(select.closest('section'));
    }
    if (changed || Date.now() >= nextCheck) refresh();
  };
}

// Keep the running scan discoverable if the user leaves Settings and comes back.

let recordScanTask = null;

function bindRecordCleanup(view, {api, esc, fail, modal, closeModal, pollTasks, recordsDeleted}) {
  const scan = view.querySelector('#record-scan');
  const status = view.querySelector('#record-scan-status');
  const results = view.querySelector('#record-results');
  let displayedTask, request = 0, offset = 0, items = [];

  async function showPage(nextOffset, message = '') {
    const version = ++request;
    const data = await api('/api/settings/absent-records?offset=' + nextOffset);
    if (version !== request || !results.isConnected) return;
    offset = data.offset;
    items = data.items;
    status.textContent = message + (data.total ? `共找到 ${data.total} 条记录` : '没有找到可清理的记录');
    results.hidden = !items.length;
    if (!items.length) {
      results.replaceChildren();
      return;
    }
    results.innerHTML = `<div class="cleanup-actions"><label><input type="checkbox" data-check-page> 全选本页</label>
      <button type="button" class="button" data-delete-records disabled>删除所选记录</button></div>
      <div class="cleanup-list">${items.map((r, i) => `<label class="cleanup-record"><input type="checkbox" data-record="${i}">
        <span><strong>${esc(r.alias || r.name)}</strong><small>${r.alias && r.name !== r.alias ? esc(r.name) + ' · ' : ''}${esc(r.path)}</small></span>
        <span${r.removed_at ? ` title="移除时间 ${esc(r.removed_at)}"` : ''}>${r.kind === 'archive' ? '已移除' : '文件缺失'}</span></label>`).join('')}</div>
      <div class="pagination">${pagination(offset / 60, Math.ceil(data.total / 60), 'data-record-page', '库外媒体记录')}</div>`;
  }

  scan.onclick = async () => {
    ++request;
    scan.disabled = true;
    results.hidden = true;
    status.textContent = '正在检索媒体路径和恢复记录…';
    try {
      recordScanTask = (await api('/api/scan', {})).task_id;
      await pollTasks();
    } catch (error) {
      scan.disabled = false;
      status.textContent = '检索未完成，可重新检索';
      fail(error.message);
    }
  };
  results.onchange = event => {
    const checks = [...results.querySelectorAll('[data-record]')];
    const all = results.querySelector('[data-check-page]');
    if (event.target === all) checks.forEach(input => {input.checked = all.checked;});
    const count = checks.filter(input => input.checked).length;
    all.checked = count === checks.length;
    all.indeterminate = count > 0 && !all.checked;
    results.querySelector('[data-delete-records]').disabled = !count;
  };
  results.onclick = event => {
    const page = event.target.closest('[data-record-page]');
    if (page) {
      showPage(Number(page.dataset.page) * 60).catch(error => fail(error.message));
      return;
    }
    if (!event.target.closest('[data-delete-records]')) return;
    const selected = [...results.querySelectorAll('[data-record]:checked')].map(input => items[Number(input.dataset.record)]);
    modal(
      '永久删除所选记录',
      `<p>将删除 ${selected.length} 条记录及其中保存的标签关联、发布者关联和备注。删除后无法从「恢复」找回。磁盘文件、共享标签和发布者资料会保留。</p>
      <ul class="cleanup-names">${selected.map(row => `<li>${esc(row.alias || row.name)}</li>`).join('')}</ul>`,
      async () => {
        const idsOf = kind => selected.filter(row => row.kind === kind).map(row => row.id);
        const {deleted} = await api('/api/settings/delete-absent-records', {archive_ids: idsOf('archive'), missing_ids: idsOf('missing')});
        closeModal(false);
        await showPage(offset, `已删除 ${deleted} 条。`);
        await recordsDeleted();
      },
      '永久删除'
    );
  };
  return tasks => {
    if (!recordScanTask || displayedTask === recordScanTask) return;
    const task = tasks.find(item => item.id === recordScanTask);
    if (!task) return;
    if (['queued', 'running'].includes(task.status)) {
      scan.disabled = true;
      status.textContent = '正在检索媒体路径和恢复记录…';
      return;
    }
    displayedTask = task.id;
    scan.disabled = false;
    if (task.status === 'completed') {
      showPage(0).catch(error => {
        status.textContent = '无法读取检索结果';
        fail(error.message);
      });
    } else {
      status.textContent = task.status === 'cancelled' ? '检索已取消' : '检索失败：' + task.message;
    }
  };
}

function bindCaptureShortcut(view, save) {
  const form = view.querySelector('#shortcut-form');
  const field = form.querySelector('input');
  const record = form.querySelector('#record-shortcut');
  const status = form.querySelector('[role=status]');
  let recording = false;

  function setRecording(active) {
    recording = active;
    record.setAttribute('aria-pressed', String(active));
    record.textContent = active ? '等待按键…' : '录制快捷键';
  }

  record.onclick = () => {
    setRecording(!recording);
    status.textContent = recording ? '请按下一组组合键，按 Esc 取消。' : '已取消录制。';
  };
  record.onblur = () => {
    if (recording) {
      setRecording(false);
      status.textContent = '已取消录制。';
    }
  };

  function acceptChord(event, chord) {
    event.preventDefault();
    event.stopPropagation();
    field.value = chord;
    setRecording(false);
    status.textContent = '已录制 ' + chord + '，点击「保存快捷键」生效。';
  }
  // Let selection, clipboard operations and normal typing keep their text-editing meaning.

  let freshFocus = false;
  field.onfocus = () => {
    freshFocus = true;
    field.select();
  };
  field.oninput = () => {freshFocus = false;};
  field.onkeydown = event => {
    if (!freshFocus || event.repeat || !(event.altKey || event.ctrlKey || event.metaKey)) return;
    if (!event.altKey && !event.shiftKey && /^[acvxzy]$/i.test(event.key)) return;
    const chord = captureKeyCombination(event);
    if (chord) {
      freshFocus = false;
      acceptChord(event, chord);
      form.querySelector('[type=submit]').focus();
    }
  };
  record.onkeydown = event => {
    if (!recording || event.isComposing) return;
    if (event.key === 'Tab' && !event.altKey && !event.ctrlKey && !event.metaKey) return;
    const chord = captureKeyCombination(event);
    if (chord && !event.repeat) {
      acceptChord(event, chord);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      setRecording(false);
      status.textContent = '已取消录制。';
    } else {
      event.preventDefault();
      if (!event.repeat && !['Shift', 'Alt', 'Control', 'Meta'].includes(event.key)) {
        status.textContent = '请按住 Ctrl、Shift、Alt 或 Meta，再按字母、数字、F1–F12 或导航键。';
      }
    }
    event.stopPropagation();
  };
  form.onsubmit = async event => {
    event.preventDefault();
    const value = field.value;
    const submit = form.querySelector('[type=submit]');
    submit.disabled = true;
    try {
      const saved = await save({capture_shortcut: value});
      if (field.value === value) field.value = saved.capture_shortcut;
      status.textContent = '已保存快捷键 ' + saved.capture_shortcut + '。';
    } catch (error) {
      status.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  };
}

export function renderSettings(view, {
  prefs, ffmpeg, dark, button, hint, api, esc, save, fail, size, modal, closeModal,
  pollTasks, recordsDeleted
}) {
  const check = (key, text) =>
    `<label class="pref-check"><input type="checkbox" name="${key}" ${prefs[key] ? 'checked' : ''}>${text}</label>`;
  const number = (key, label, unit, min, max) =>
    `<label class="pref-number">${label}<input type="number" name="${key}" min="${min}" max="${max}"
      value="${prefs[key]}" required aria-label="${label}（${unit}）"><span>${unit}</span></label>`;
  const actions = (...buttons) => `<div class="panel-actions">${buttons.join('')}</div>`;
  view.innerHTML = `
    <section class="panel settings-panel">
      <header><h2>漫游自动播放</h2>${check('roam_enabled', '启用自动播放')}</header>
      <fieldset class="playback-fields" aria-label="漫游播放设置">
        <div class="pref-row"><span><label for="roam-trigger">播放时机</label></span><div>
          <select id="roam-trigger" name="roam_trigger" aria-label="播放时机">
            <option value="hover">鼠标悬停时播放</option>
            <option value="visible">进入可见区域时播放</option>
          </select>${number('roam_delay_ms', '悬停延迟', '毫秒', 0, 5000)}</div></div>
        <div class="pref-row"><span>播放内容</span><div>${check('roam_animation', '动图')}${check('roam_audio', '音频')}${check('roam_video', '视频')}
          <span class="help-label">${check('roam_media_loop', '音视频循环')}${hint('音视频循环', 'roam', '音频或视频播完后从头播放。组轮播按设定间隔切换成员。')}</span></div></div>
        <div class="pref-row"><span>组内预览</span><div>${check('roam_groups', '轮播成员')}${check('roam_group_loop', '播完从头开始')}
          ${number('roam_interval_s', '切换间隔', '秒', 1, 60)}</div></div>
        <div class="pref-row"><span>声音</span><div>${check('roam_muted', '静音')}
          <label class="pref-volume">音量<input type="range" name="roam_volume" min="0" max="100"
            value="${prefs.roam_volume}"><output>${prefs.roam_volume}%</output></label></div></div>
      </fieldset>
    </section>
    <section class="panel settings-panel floating-settings">
      <header><h2>浮球与 Chrome 采集 ${hint('浮球与Chrome采集', 'floating', '左键点击浮球获取当前作品，右键显示工具窗口，拖动可移动浮球。')}</h2>
        <label class="pref-check"><input type="checkbox" id="floating-enabled" ${prefs.floating_enabled ? 'checked' : ''}>显示桌面浮球</label></header>
      <form class="pref-row" id="shortcut-form"><span class="help-label"><label for="capture-shortcut">获取快捷键</label>
        ${hint('获取快捷键', 'captureShortcut', '在支持的 Chrome 网页中获取当前作品。可以输入组合键名称，也可以点录制后按下一组键。')}</span>
        <div><input id="capture-shortcut" value="${esc(prefs.capture_shortcut)}" maxlength="80" required autocomplete="off" spellcheck="false">
          <button class="button" type="button" id="record-shortcut" aria-pressed="false">录制快捷键</button>
          <button class="button" type="submit">保存快捷键</button>
          <p id="shortcut-status" class="hint" role="status">在作品页按快捷键即可获取，隐藏浮球后也可使用。</p></div></form>
      <div class="pref-row"><span>扩展连接</span><div><strong id="bridge-status" role="status">正在检查自动连接…</strong>
        ${button('重新尝试连接', 'bridge-retry')}<p id="bridge-problem" class="hint"></p></div></div>
      <details class="extension-guide"><summary>下载与安装扩展</summary>
        <ol><li><a href="/extension.zip" download>下载 Chrome 扩展</a>并解压。</li>
        <li>在 Chrome 扩展管理页开启开发者模式，选择“加载已解压的扩展程序”。从 1.13 或更早的版本升级时，重新选择新版扩展目录。启用后会自动连接运行中的网页版和桌面版。</li>
        <li>点击扩展图标直接获取新作品，已有记录或草稿时弹出列表。右键点击图标可<a href="/guide.html#extensionWork" target="_blank" rel="noopener">选择媒体和接收端</a>。浮球和快捷键仍会获取整份作品。支持 Pixiv、X、Tenor 动图、<a href="/guide.html#tiktok" target="_blank" rel="noopener">TikTok</a>、<a href="/guide.html#bilibili" target="_blank" rel="noopener">哔哩哔哩视频及图文</a>、<a href="/guide.html#rule34" target="_blank" rel="noopener">Rule34.xxx 单帖</a>和 <a href="/guide.html#danbooru" target="_blank" rel="noopener">Danbooru 单帖</a>。</li></ol></details>
    </section>
    <section class="panel settings-panel storage-settings">
      <header><h2>媒体库与备份</h2></header>
      <div class="pref-row"><span class="help-label"><label for="storage-mode">无损存储模式</label>${hint('无损存储模式', 'storage', '均衡和空间优先模式对合适的原件使用无损压缩，读取时按需解压。设置也适用于已入库的媒体。')}</span>
        <div><select id="storage-mode" name="media_storage_mode" aria-describedby="storage-description">
          ${Object.entries(storageModes).map(([key, [name]]) => `<option value="${key}">${name}</option>`).join('')}</select>
          <p class="hint" id="storage-description"></p></div></div>
      <div class="pref-row" id="storage-options"><span class="help-label"><label for="storage-encoding">格式与画质</label>${hint('格式与画质','smartStorage','先选择方案试压，点应用方案才会更改设置。智能无损保留像素，但无法恢复完全相同的原文件。')}</span>
        <div><p class="hint" id="storage-current"></p>
          <select id="storage-encoding">${Object.entries(encodingLabels).map(([key,name])=>`<option value="${key}">${name}</option>`).join('')}</select>
          <span id="storage-level"><select id="storage-quality" aria-label="有损转换画质">${Object.entries(qualityLabels).map(([key,name])=>`<option value="${key}">${name}</option>`).join('')}</select></span>
          <button type="button" class="button" id="storage-estimate">试压预估</button>
          <button type="button" class="button primary" id="storage-apply">应用方案</button>
          <p class="hint" id="storage-plan"></p><p class="hint" role="status" id="storage-estimate-status">尚未试压。试压只生成临时文件。</p>
        </div></div>
      <div class="pref-row"><span class="help-label">同格式压缩 ${hint('有损压缩', 'lossy', '旧版选项，需先应用原件保留。启用后改用同格式有损压缩，会替换库内原件。')}</span>
        <div><label class="pref-check"><input id="storage-lossy" type="checkbox" name="media_lossy_enabled" aria-describedby="storage-lossy-status">启用有损压缩（旧版）</label>
          <p class="hint" id="storage-lossy-status" role="status">正在读取有损压缩统计…</p></div></div>
      <div class="pref-row"><span>整理状态</span><div><p class="hint" id="storage-status" role="status">正在检查媒体盘…</p>
        <button type="button" class="button" id="storage-pause">暂停整理</button>
        <button type="button" class="button" id="storage-retry" disabled>重新检查</button></div></div>
      <div class="pref-row" id="storage-duplicates"><span class="help-label">图片查重 ${hint('图片查重','pixelDuplicates','逐像素比较不同格式的静态图片。仅列出重复候选，需人工核对。')}</span>
        <div><button class="button" type="button" id="storage-pixels">检查像素相同的图片</button>
          <button class="button" type="button" id="storage-pixel-results" data-action="pixel-results" hidden>查看结果</button>
          <p class="hint" id="storage-pixels-status" role="status">尚未检查</p></div></div>
      <div class="pref-row"><span>导出与恢复</span>${actions(button('备份配置 ZIP', 'export-config'), button('导出媒体 ZIP', 'export-media'),
    button('导出整理信息 JSON', 'export-json'), button('从配置包恢复', 'config-import'))}</div>
      <div class="pref-row"><span>媒体维护</span>${actions('<p class="hint" id="settings-files">正在检查媒体记录和缩略图…</p>', button('检索媒体路径', 'scan'), button('检查相似图片', 'similar'), button('重建缺失缩略图', 'rebuild-thumbs'))}</div>
      <div class="pref-row"><span class="help-label">库外媒体记录 ${hint('库外媒体记录', 'recordCleanup', '检索已移除作品的恢复记录，以及检索路径后仍缺少文件的条目。可逐项核对后永久删除记录。')}</span>
        <div><p class="hint" id="record-scan-status" role="status">尚未检索</p><button type="button" class="button" id="record-scan">检索库外媒体记录</button></div></div>
      <div id="record-results" hidden></div>
      <div class="pref-row"><span>网站图标</span>${actions('<p class="hint" id="settings-icons" role="status">正在读取图标状态…</p>', button('重新获取失败图标', 'icons-failed', 'disabled'), button('重新获取全部图标', 'icons-all', 'disabled'))}</div>
    </section>
    <section class="panel settings-panel">
      <header><h2>外观与本地服务</h2></header>
      <div class="pref-row"><span>界面主题</span>${actions(button(dark ? '切换浅色外观' : '切换深色外观', 'theme'))}</div>
      <div class="pref-row"><span>运行日志</span>${actions('<p class="hint" id="settings-logs">正在读取日志占用…</p>', button('查看日志', 'logs-view'), button('清除日志', 'logs-clear'))}</div>
      <div class="pref-row"><span>本地服务</span><div><a class="button" href="/guide.html" target="_blank" rel="noopener" aria-label="使用帮助（在新标签页打开）">使用帮助</a>${button('退出服务', 'shutdown')}
        <p class="hint">${ffmpeg ? '音视频转换可用' : '未发现 ffmpeg，可转换图片和 GIF、WebP 动图'}。退出会关闭服务、浮球及媒体处理子进程。</p></div></div>
    </section>`;

  const phone = navigator.userAgent.includes('MediaFilesManagerAndroid/');
  if (phone) {
    view.querySelector('.floating-settings').remove();
    view.querySelector('.storage-settings').remove();
    const local = view.querySelectorAll('section.settings-panel')[1];
    local.querySelector('#settings-logs').closest('.pref-row').remove();
    local.querySelector('[data-action=shutdown]').closest('.pref-row').remove();
    local.insertAdjacentHTML('beforeend','<div class="pref-row"><span>手机存储</span><div><a class="button" href="/phone.html#home">待导入与离线媒体</a></div></div>'+
      '<div class="pref-row"><span>媒体管理</span>'+actions(button('检查相似图片','similar'),button('导出媒体 ZIP','export-media'),button('导出整理信息 JSON','export-json'))+'</div>');
  } else {
    bindMobile(view, {api, esc, hint, fail});
    bindCaptureShortcut(view, save);
    const connections = document.createElement('section');
    connections.className = 'panel settings-panel';
    connections.id = 'ai-settings';
    // Let each column grow independently as maintenance results and AI forms expand.
    const general = document.createElement('div'), tools = document.createElement('div');
    general.className = tools.className = 'settings-column';
    tools.append(connections, view.querySelector('.storage-settings'));
    general.append(...view.children);
    view.append(general, tools);
    bindAISettings(connections, {api, esc, hint, modal, closeModal});
  }
  const fields = view.querySelector('.playback-fields');
  const panel = fields.closest('section');
  const input = name => panel.querySelector(`[name="${name}"]`);
  input('roam_trigger').value = prefs.roam_trigger ?? 'hover';

  function syncControls() {
    fields.disabled = !input('roam_enabled').checked;
    input('roam_delay_ms').disabled = input('roam_trigger').value !== 'hover';
    input('roam_interval_s').disabled = input('roam_group_loop').disabled = !input('roam_groups').checked;
    input('roam_volume').disabled = input('roam_muted').checked;
    panel.querySelector('output').value = input('roam_volume').value + '%';
  }

  syncControls();
  input('roam_volume').oninput = syncControls;
  panel.onchange = async ({target}) => {
    const key = target.name;
    const prop = {checkbox: 'checked', number: 'valueAsNumber', range: 'valueAsNumber'}[target.type] || 'value';
    const value = target[prop];
    if (!target.checkValidity()) {
      fail(target.validationMessage);
      target[prop] = prefs[key];
      return;
    }
    syncControls();
    try {
      await save({[key]: value});
    } catch (error) {
      if (target[prop] === value) target[prop] = prefs[key];
      syncControls();
      enhanceControls(panel);
      fail(error.message);
    }
  };
  const pollStorage = phone ? ()=>{} : bindStorageSettings(view, {prefs, api, save, fail, modal, closeModal, size});
  const pollAnalysis = phone ? ()=>{} : bindStorageAnalysis(view, {api, fail, pollTasks});
  const pollMaintenance = phone ? ()=>{} : bindMaintenance(view, {api, size});
  const pollRecords = phone ? ()=>{} : bindRecordCleanup(view, {api, esc, fail, modal, closeModal, pollTasks, recordsDeleted});
  return (reason, data) => {
    if (reason === 'tasks') {
      pollAnalysis(data);
      pollRecords(data);
      return;
    }
    let storageChanged = false;
    if (reason === 'library' && data) {
      // Keep unfinished connection forms, shortcut input and record selections
      // mounted when a different window saves something in the shared library.
      storageChanged = prefs.media_storage_mode !== data.media_storage_mode ||
        prefs.media_lossy_enabled !== data.media_lossy_enabled || prefs.storage_paused !== data.storage_paused ||
        prefs.media_encoding !== data.media_encoding || prefs.media_quality !== data.media_quality;
      const shortcut = view.querySelector('#capture-shortcut');
      if (shortcut && shortcut.value === prefs.capture_shortcut) shortcut.value = data.capture_shortcut;
      Object.assign(prefs, data);
      for (const field of panel.querySelectorAll('[name]')) {
        field[field.type === 'checkbox' ? 'checked' : 'value'] = prefs[field.name];
      }
      syncControls();
      enhanceControls(panel);
      if (!phone) view.querySelector('#floating-enabled').checked = prefs.floating_enabled;
      view.querySelector('[data-action=theme]').textContent = prefs.theme === 'dark' ? '切换浅色外观' : '切换深色外观';
    }
    pollStorage(storageChanged);
    pollMaintenance(reason);
    return prefs;
  };
}

function bindMobile(view, {api, esc, hint, fail}) {
  const panel = document.createElement('section');
  panel.className = 'panel settings-panel phone-settings';
  panel.innerHTML = `<header><h2>Android 手机 ${hint('手机连接', 'phoneConnect', '只在可信局域网开启。已配对手机可以查看、修改和移除媒体。关闭服务会断开连接，撤销设备会取消其后续访问。')}</h2></header>
    <div class="phone-controls" aria-live="polite">正在读取连接状态…</div>`;
  view.append(panel);
  const box = panel.querySelector('.phone-controls');
  let busy = false, timer, last = '';
  async function update(action='status', id) {
    if (busy || !panel.isConnected) return;
    clearTimeout(timer);
    busy = true;
    const address = box.querySelector('select')?.value;
    if (action !== 'status') box.querySelectorAll('button').forEach(b=>b.disabled=true);
    try {
      const data = await api('/api/mobile', {action, address, id});
      const signature = JSON.stringify(data);
      if (signature === last && action==='status') return;
      last = signature;
      const addresses = data.addresses.map(ip=>`<option ${ip===address?'selected':''}>${esc(ip)}</option>`).join('');
      const device = row => `<div class="phone-device"><span>${esc(row.name)} · ${esc(row.id.slice(-6))}</span>
        <button type="button" class="button" data-phone="revoke" data-id="${esc(row.id)}">撤销授权</button></div>`;
      box.innerHTML = `<div class="pref-row"><span>局域网连接</span><div>
        ${data.enabled ? `<strong class="phone-address">${esc(data.address)}:${data.port}</strong>
          <button type="button" class="button" data-phone="disable">关闭连接</button>` :
          `<select aria-label="电脑局域网地址" ${addresses?'':'disabled'}>${addresses || '<option>未找到局域网地址</option>'}</select>
          <button type="button" class="button" data-phone="enable" ${addresses?'':'disabled'}>开启连接</button>`}
        <p class="hint">${esc(data.error || (data.enabled ? '手机输入此地址。已配对设备可自动重连，本端重启后继续开启。' : '默认关闭。仅在可信网络开启，已配对手机可编辑、分组和移除电脑媒体。'))}</p>
        </div></div>
        ${data.enabled ? `<div class="pref-row"><span>首次配对</span><div>
        ${data.code ? `<strong class="phone-code">${esc(data.code.match(/.{4}/g).join(' '))}</strong>
          <button type="button" class="button" data-phone="cancel">取消配对码</button>` :
          '<button type="button" class="button" data-phone="pair">生成配对码</button>'}
        <p class="hint">一次有效，3 分钟后失效。请勿转发或截图分享。</p></div></div>` : ''}
        <div class="pref-row"><span>已授权设备</span><div>${data.devices.map(device).join('') || '尚无设备'}
        <p class="hint">撤销授权会断开设备。已下载的离线副本仍在手机上。</p></div></div>`;
    } catch(e) {
      if (!last) box.textContent = e.message;
      else fail(e.message);
    } finally {
      if (action!=='status' && !box.querySelector('select:disabled')) box.querySelectorAll('button').forEach(b=>b.disabled=false);
      busy=false;
      if(panel.isConnected) timer=setTimeout(()=>update(),4000);
    }
  }
  panel.onclick = e => {
    const b=e.target.closest('button[data-phone]');
    if(b && (b.dataset.phone!=='revoke' || confirm('立即断开该设备并撤销授权？'))) update(b.dataset.phone,b.dataset.id);
  };
  update();
}
