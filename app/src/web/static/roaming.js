import {stepArrow} from '/controls.js';
import {createAnimation,playbackKind} from '/playback.js';
import {recoverPlayback} from '/desktop-playback.js';

// Paint existing thumbnails first. Only visible undersized or missing thumbnails
// need an original decode, and the frontend never queues a whole page of them.
export function upgradeRoamingPosters(grid, reportRoamFailure, dynamic=false) {
  const visible = new Set(), loading = new Set();
  let closed = false;
  function sizeFrame(thumb, width, height) {
    const frame = thumb.closest('.card-preview');
    if (!frame || !width || !height) return;
    frame.classList.add('sized-poster');
    frame.style.setProperty('--poster-ratio', width + ' / ' + height);
  }
  function pump() {
    if (closed || document.hidden) return;
    for (const thumb of visible) {
      if (loading.size >= 2) break;
      if (!grid.contains(thumb)) { visible.delete(thumb); continue; }
      if (!thumb.complete) continue;
      visible.delete(thumb);
      observer.unobserve(thumb);
      const sourceSize = Math.max(Number(thumb.getAttribute('width')), Number(thumb.getAttribute('height')));
      // A rotated photo or a replacement cover can have a different aspect ratio.
      const recordedRatio = Number(thumb.getAttribute('width')) / Number(thumb.getAttribute('height'));
      if (!recordedRatio || Math.abs(thumb.naturalWidth / thumb.naturalHeight / recordedRatio - 1) > .02) {
        sizeFrame(thumb, thumb.naturalWidth, thumb.naturalHeight);
      }
      const displaySize = Math.max(thumb.clientWidth, thumb.clientHeight) * window.devicePixelRatio;
      const thumbSize = Math.max(thumb.naturalWidth, thumb.naturalHeight);
      const needed = Math.min(sourceSize || Infinity, displaySize);
      const motion = thumb.hasAttribute('data-motion-poster');
      const tier = motion && needed > 1280 ? 2560 : 1280;
      if (motion ? Number(thumb.dataset.stillSize) >= tier : thumbSize && needed <= thumbSize) continue;
      const preview = new Image();
      preview.alt = thumb.alt;
      preview.decoding = 'async';
      loading.add(preview);
      preview.src = '/preview/' + thumb.dataset.roamPoster + (tier === 2560 ? '?size=2560' : '');
      preview.decode().then(() => {
        if (!closed && thumb.isConnected) {
          sizeFrame(thumb, preview.naturalWidth, preview.naturalHeight);
          if (motion && tier === 1280 && (sourceSize || Infinity) > 1280) {
            Object.assign(preview.dataset,thumb.dataset,{stillSize:String(tier)});
            preview.width=Number(thumb.getAttribute('width'));
            preview.height=Number(thumb.getAttribute('height'));
          }
          thumb.replaceWith(preview);
        }
      }).catch(error => {
        if (closed || !thumb.isConnected) return;
        reportRoamFailure('roam.poster_failed',error);
        if (!thumb.naturalWidth) thumb.style.visibility = 'hidden';
      }).finally(() => { loading.delete(preview); pump(); });
    }
  }
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting) visible.add(entry.target);
      else visible.delete(entry.target);
    }
    pump();
  });
  const sizes = dynamic && new ResizeObserver(entries => {
    for (const {target} of entries) observer.observe(target);
  });
  function watch(root, added) {
    const selector='[data-roam-poster]';
    const images=root.matches?.(selector)?[root]:root.querySelectorAll?.(selector)||[];
    for (const img of images) {
      if (added) {
        sizeFrame(img, Number(img.getAttribute('width')), Number(img.getAttribute('height')));
        observer.observe(img);
        if (sizes && img.dataset.stillSize) sizes.observe(img);
      } else {
        visible.delete(img);
        observer.unobserve(img);
        if (sizes) sizes.unobserve(img);
      }
    }
  }
  watch(grid,true);
  const changes = dynamic && new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.removedNodes) watch(node,false);
      for (const node of record.addedNodes) watch(node,true);
    }
  });
  if (changes) changes.observe(grid,{childList:true,subtree:true});
  grid.addEventListener('load', pump, true);
  grid.addEventListener('error', pump, true);
  document.addEventListener('visibilitychange', pump);
  return () => {
    closed = true;
    if (changes) changes.disconnect();
    if (sizes) sizes.disconnect();
    observer.disconnect();
    grid.removeEventListener('load', pump, true);
    grid.removeEventListener('error', pump, true);
    document.removeEventListener('visibilitychange', pump);
    for (const img of loading) img.removeAttribute('src');
    visible.clear();
  };
}

export function observeRoaming(grid, {api, findRow, prefs, title, icon, fail}) {
  if (!prefs.roam_enabled) return () => {};
  const onVisibility = prefs.roam_trigger === 'visible';
  const sessions = new Map(), visible = new Set();
  let closed = false;

  function releaseFrame(session) {
    for (const media of session.layer.querySelectorAll('audio,video,img')) {
      media.pause?.();
      media.removeAttribute('src');
      media.load?.();
    }
    session.sound?.remove();
    session.sound = null;
    session.layer.replaceChildren();
  }

  function stop(card) {
    const session = sessions.get(card);
    if (!session) return;
    sessions.delete(card);
    clearTimeout(session.timer);
    session.lookup?.abort();
    releaseFrame(session);
    session.layer.remove();
    session.tools.remove();
  }

  function stopAll() {
    for (const card of sessions.keys()) stop(card);
  }

  async function play(session, player) {
    try {
      await player.play();
    } catch (error) {
      if (!player.isConnected || error.name==='AbortError' || recoverPlayback(player,error)) return;
      if (error.name !== 'NotAllowedError'){fail(error);return;}
      const sound = document.createElement('button');
      sound.type = 'button';
      sound.className = 'roam-sound';
      sound.textContent = session.prefs.roam_muted ? '播放预览' : '开启声音';
      sound.onclick = async () => {
        player.muted = session.prefs.roam_muted;
        try { await player.play(); sound.remove(); } catch(error){if (!recoverPlayback(player,error)) fail(error);}
      };
      session.tools.append(sound);
      session.sound = sound;
      if (player.tagName === 'VIDEO' && !player.muted) {
        player.muted = true;
        await player.play().catch(retryError => {
          if (player.isConnected && !['AbortError','NotAllowedError'].includes(retryError.name) && !recoverPlayback(player,retryError)) fail(retryError);
        });
      }
    }
  }

  function show(session, row, position = '') {
    releaseFrame(session);
    const layer = session.layer;
    if (!layer.isConnected) session.card.querySelector('.card-type').before(layer);
    const kind = row.media_type;
    const prefs = session.prefs;
    const playable = (kind === 'video' && prefs.roam_video) || (kind === 'audio' && prefs.roam_audio);
    if (position && (row.missing || !['video','image','animation'].includes(kind))) {
      const symbol = document.createElement('span');
      symbol.className = 'placeholder';
      symbol.innerHTML = icon(kind);
      layer.append(symbol);
    }
    if (!row.missing && kind === 'animation' && prefs.roam_animation) {
      const media = createAnimation(playbackKind(row), '/media/' + row.id);
      if (media.tagName === 'VIDEO') media.loop = prefs.roam_media_loop;
      media.className = 'playing-animation';
      media.addEventListener(media.tagName === 'VIDEO' ? 'loadeddata' : 'load',
        () => media.classList.add('ready'), {once:true});
      layer.append(media);
    }
    if (!row.missing && (kind === 'image' || (kind === 'video' && !playable) ||
        (kind === 'animation' && !prefs.roam_animation))) {
      const image = document.createElement('img');
      image.alt = title(row);
      image.src = '/preview/' + row.id;
      layer.append(image);
    }
    if (!row.missing && playable) {
      const player = document.createElement(kind);
      player.playsInline = true;
      player.muted = prefs.roam_muted;
      player.volume = prefs.roam_volume / 100;
      player.loop = prefs.roam_media_loop;
      if (kind === 'video') player.poster = '/preview/' + row.id;
      player.src = '/media/' + row.id;
      layer.append(player);
      play(session, player);
    }
    if (position) {
      const caption = document.createElement('span');
      caption.className = 'roam-member';
      caption.textContent = [position, title(row), row.missing && '文件待检索'].filter(Boolean).join(' · ');
      layer.append(caption);
    }
  }

  function groupArrows(session) {
    for (const [direction, label] of [[-1,'上一个组成员'],[1,'下一个组成员']]) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'roam-step ' + (direction < 0 ? 'roam-prev' : 'roam-next');
      button.setAttribute('aria-label', label);
      button.dataset.pageStep = direction;
      button.title = label;
      button.innerHTML = stepArrow(direction);
      button.onclick = () => {
        const start = session.index ?? (direction > 0 ? -1 : session.total);
        rotate(session, (start + direction + session.total) % session.total);
      };
      session.tools.append(button);
    }
  }

  async function rotate(session, index = 0) {
    clearTimeout(session.timer);
    session.lookup?.abort();
    session.index = index;
    let page = session.page;
    if (!page || index < page.offset || index >= page.offset + page.items.length) {
      const lookup = new AbortController();
      session.lookup = lookup;
      try {
        const query = new URLSearchParams({id:session.id, offset:Math.floor(index / 12) * 12, limit:12});
        page = await api('/api/members?' + query, undefined, {signal:lookup.signal});
      } catch(error) {
        if (!lookup.signal.aborted && sessions.get(session.card) === session){stop(session.card);fail(error);}
        return;
      }
      if (sessions.get(session.card) !== session || lookup.signal.aborted) return;
      if (!page.total) { stop(session.card); return; }
      if (index >= page.total) { rotate(session, page.total - 1); return; }
      if (!page.items[index - page.offset]) { stop(session.card); return; }
      session.page = page;
      session.total = page.total;
    }
    show(session, page.items[index - page.offset], (index + 1) + '/' + page.total);
    if (session.prefs.roam_groups && page.total > 1 && (index + 1 < page.total || session.prefs.roam_group_loop)) {
      session.timer = setTimeout(() => rotate(session, (index + 1) % page.total),
                                 session.prefs.roam_interval_s * 1000);
    }
  }

  function start(card) {
    if (sessions.has(card)) return;
    const row = findRow(Number(card.dataset.id));
    if (!row || row.missing) return;
    if (row.group) {
      if (!row.group.member_count || (!prefs.roam_groups && row.group.member_count === 1)) return;
    } else if (!['animation','audio','video'].includes(row.media_type) || !prefs['roam_' + row.media_type]) return;
    const layer = document.createElement('span');
    layer.className = 'roam-frame';
    const tools = document.createElement('div');
    tools.className = 'roam-tools';
    tools.setAttribute('data-page-local', '');
    const session = {card, layer, prefs, tools, id:row.id, total:row.group?.member_count};
    sessions.set(card, session);
    const beginPreview = () => {
      card.querySelector('.roam-preview-box').append(tools);
      if (row.group) {
        if (session.total > 1) groupArrows(session);
        if (prefs.roam_groups) rotate(session);
      } else show(session, row);
    };
    if (!onVisibility && prefs.roam_delay_ms) session.timer = setTimeout(beginPreview, prefs.roam_delay_ms);
    else beginPreview();
  }

  const covered = () => document.hidden || document.querySelector('dialog[open]');
  function syncVisibility() {
    if (closed) return;
    if (covered()) stopAll();
    else if (onVisibility) for (const card of visible) start(card);
  }
  const viewport = new IntersectionObserver(entries => {
    if (closed) return;
    for (const entry of entries) {
      if (entry.isIntersecting) visible.add(entry.target);
      else {
        visible.delete(entry.target);
        stop(entry.target);
      }
    }
    syncVisibility();
  });
  for (const card of grid.querySelectorAll('.media-card')) viewport.observe(card);
  const listeners = new AbortController();
  const options = {signal:listeners.signal};
  if (!onVisibility) {
    grid.addEventListener('pointerover', event => {
      if (event.pointerType === 'touch' || covered() || grid.hasAttribute('aria-busy')) return;
      const card = event.target.closest('.media-card');
      if (!card || sessions.has(card)) return;
      stopAll();
      start(card);
    }, options);
    grid.addEventListener('pointerout', event => {
      const card = event.target.closest('.media-card');
      if (card && !card.contains(event.relatedTarget)) stop(card);
    }, options);
  }
  const dialogs = new MutationObserver(syncVisibility);
  for (const dialog of document.querySelectorAll('dialog')) dialogs.observe(dialog, {attributes:true, attributeFilter:['open']});
  document.addEventListener('visibilitychange', syncVisibility, options);
  window.addEventListener('pagehide', stopAll, options);
  window.addEventListener('pageshow', syncVisibility, options);
  return () => {
    closed = true;
    listeners.abort();
    viewport.disconnect();
    dialogs.disconnect();
    visible.clear();
    stopAll();
  };
}
