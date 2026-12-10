if (navigator.userAgent.includes('MediaFilesManagerDesktop')) {
  document.addEventListener('error', event => {
    const media = event.target;
    if (!(media instanceof HTMLMediaElement) || !media.controls || !media.currentSrc || !media.isConnected) return;
    if (![MediaError.MEDIA_ERR_DECODE, MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED].includes(media.error?.code)) return;
    const url = new URL(media.currentSrc);
    if (url.origin !== location.origin || !/^\/(media|staged)\//.test(url.pathname)) return;
    if (media.nextElementSibling?.matches('[data-desktop-player]')) return;
    url.hash = 'desktop-player';
    const link = document.createElement('a');
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener';
    link.className = 'button';
    link.dataset.desktopPlayer = '';
    link.textContent = '用桌面播放器打开';
    media.hidden = true;
    media.after(link);
    const options = media.parentElement.nextElementSibling;
    if (options?.classList.contains('playback-options')) options.hidden = true;
    media.addEventListener('loadedmetadata', () => {
      link.remove();
      media.hidden = false;
      if (options?.classList.contains('playback-options')) options.hidden = false;
    }, {once:true});
  }, true);
}

export function playbackKind(row) {
  if (row.media_type !== 'animation') return row.media_type;
  const file = row.rel_path || row.file || row.file_name || row.original_name || '';
  return /\.mp4$/i.test(file) ? 'video' : 'image';
}

export function previewMarkup(row, source, escapedTitle) {
  const kind = playbackKind(row);
  if (kind === 'image') {
    return `<button type="button" class="detail-image-open" data-lightbox aria-label="查看大图：${escapedTitle}"><img src="${source}" alt="${escapedTitle}"></button>`;
  }
  if (kind === 'video') {
    const animation = row.media_type === 'animation' ? ' muted loop autoplay playsinline' : '';
    return `<video controls preload="metadata"${animation} src="${source}" aria-label="${escapedTitle}"></video>`;
  }
  if (kind === 'audio') return `<audio controls preload="metadata" src="${source}" aria-label="${escapedTitle}"></audio>`;
  return '';
}

export function animationAttributes(row) {
  if (row.media_type !== 'animation' || row.missing) return '';
  return `data-animation-src="/media/${Number(row.id)}" data-animation-kind="${playbackKind(row)}"`;
}

export function createAnimation(kind, source) {
  const media = document.createElement(kind === 'video' ? 'video' : 'img');
  if (kind === 'video') {
    media.muted = true;
    media.autoplay = true;
    media.loop = true;
    media.playsInline = true;
  } else {
    media.alt = '';
  }
  media.src = source;
  return media;
}

function observePlaybackVisibility(root, targets, changed) {
  const visible = new Set();
  let closed = false;
  const dialog = root.closest('dialog');
  function sync() {
    if (closed) return;
    const covered = document.hidden || (dialog && !dialog.open) || [...document.querySelectorAll('dialog[open]')].some(node => node !== dialog);
    changed(covered ? new Set() : visible);
  }
  const viewport = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting) visible.add(entry.target);
      else visible.delete(entry.target);
    }
    sync();
  });
  for (const target of targets) viewport.observe(target);
  const dialogs = new MutationObserver(sync);
  for (const node of document.querySelectorAll('dialog')) dialogs.observe(node, {attributes:true, attributeFilter:['open']});
  document.addEventListener('visibilitychange', sync);
  return () => {
    closed = true;
    viewport.disconnect();
    dialogs.disconnect();
    document.removeEventListener('visibilitychange', sync);
    visible.clear();
    changed(visible);
  };
}

// Keep the poster until the original animation is visible and ready to paint.
export function observeVisibleAnimations(root) {
  const targets = root.querySelectorAll('[data-animation-src]');
  if (!targets.length) return () => {};
  const playing = new Map();
  return observePlaybackVisibility(root, targets, visible => {
    for (const [target, media] of playing) {
      if (visible.has(target)) continue;
      media.pause?.();
      media.removeAttribute('src');
      media.load?.();
      media.remove();
      playing.delete(target);
    }
    for (const target of visible) {
      if (playing.has(target)) continue;
      const media = createAnimation(target.dataset.animationKind, target.dataset.animationSrc);
      media.className = 'playing-animation';
      media.addEventListener(media.tagName === 'VIDEO' ? 'loadeddata' : 'load', () => media.classList.add('ready'), {once:true});
      media.onerror = () => media.classList.remove('ready');
      target.querySelector('img').after(media);
      playing.set(target, media);
    }
  });
}

export function observeRecommendedMedia(root, source, prefs, fail) {
  const player = root.querySelector('[data-walk-player]');
  if (!player) return observeVisibleAnimations(root);
  const animation = source.media_type === 'animation';
  player.muted = animation || prefs.roam_muted;
  player.volume = prefs.roam_volume / 100;
  player.loop = animation || prefs.roam_media_loop;
  let resume = prefs.roam_enabled && prefs['roam_' + source.media_type];
  let visible = false, revision = 0;
  const frame = player.closest('.rv-walk-frame');
  const disconnect = observePlaybackVisibility(root, [frame], targets => {
    if (visible === targets.has(frame)) return;
    visible = targets.has(frame);
    const request = ++revision;
    if (!visible) {
      resume = !player.paused && !player.ended;
      player.pause();
      return;
    }
    if (!player.hasAttribute('src')) player.src = '/media/' + source.id;
    if (resume) player.play().catch(error => {
      if (request !== revision || error.name === 'AbortError') return;
      if (error.name !== 'NotAllowedError') { fail(error); return; }
      if (player.tagName !== 'VIDEO' || player.muted) return;
      player.muted = true;
      player.play().catch(retryError => {
        if (request === revision && !['AbortError','NotAllowedError'].includes(retryError.name)) fail(retryError);
      });
    });
  });
  return () => {
    disconnect();
    player.removeAttribute('src');
    player.load();
  };
}

function loopButton(player, fail) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'playback-loop';
  button.textContent = '循环播放';
  button.setAttribute('aria-pressed', String(player.loop));
  button.onclick = () => {
    player.loop = !player.loop;
    button.setAttribute('aria-pressed', String(player.loop));
    if (player.loop && player.ended) player.play().catch(fail);
  };
  return button;
}

export function addPlaybackOptions(preview, fail) {
  const player = preview?.querySelector('video[controls],audio[controls]');
  if (!player) return;
  const options = document.createElement('div');
  options.className = 'playback-options';
  options.append(loopButton(player, fail));
  preview.after(options);
}
