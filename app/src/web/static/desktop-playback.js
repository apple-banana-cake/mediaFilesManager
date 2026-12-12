// Keep the same HTML media element (and its controls) when Qt rejects a codec.
import {readResponse} from '/dialog.js';

const sessions = new WeakMap();
const originals = new WeakMap();
const playRequested = new WeakSet();
let token, report;

export function installDesktopPlayback(pageToken, onFailure) {
  token = pageToken;
  report = onFailure;
  window.addEventListener('play', e => playRequested.add(e.target), true);
  window.addEventListener('pause', e => playRequested.delete(e.target), true);
  window.addEventListener('error', event => {
    // Suppress the initial decoder error before a card or reader removes the player.
    if (recoverPlayback(event.target)) event.stopImmediatePropagation();
  }, true);
  window.addEventListener('loadedmetadata', event => {
    // A supported soundtrack can make Chromium report success for a video
    // whose picture track it silently discarded.
    const player = event.target;
    if (!(player instanceof HTMLVideoElement) || !player.isConnected || player.src.startsWith('blob:')) return;
    if (!player.videoWidth) startFallback(player, !player.paused);
    else if ((player.controls || !player.muted) && !player.canPlayType('audio/mp4; codecs="mp4a.40.2"'))
      checkAudio(player);
  }, true);
}

async function request(body, signal) {
  const response = await fetch('/api/playback', {
    method: 'POST', signal, cache: 'no-store',
    headers: {'Content-Type':'application/json', 'X-Library-Token':token},
    body: JSON.stringify(body)
  });
  if (!response.ok) await readResponse(response);
  return response;
}

async function checkAudio(player) {
  // A playable picture isn't sufficient evidence that the soundtrack was decoded.
  const url = new URL(player.currentSrc);
  if (url.origin !== location.origin || !/^\/(media|staged)\//.test(url.pathname)) return;
  try {
    const response = await request({source:url.pathname, check_audio:true});
    const {aac} = await response.json();
    if (aac && player.isConnected && player.src === url.href && !player.webkitAudioDecodedByteCount)
      startFallback(player, !player.paused);
  } catch {
    // A failed optional track check must not interrupt a working native video.
  }
}

export function reloadMedia(player) {
  if (player.src.startsWith('blob:') && originals.has(player)) player.src = originals.get(player);
  else player.load();
}

export function recoverPlayback(player, error) {
  if (!token || !(player instanceof HTMLMediaElement) || !player.isConnected) return false;
  if (error?.name !== 'NotSupportedError' &&
      ![MediaError.MEDIA_ERR_DECODE, MediaError.MEDIA_ERR_SRC_NOT_SUPPORTED].includes(player.error?.code)) return false;
  if (sessions.get(player)?.url === player.src) return error?.name === 'NotSupportedError';
  return startFallback(player, !!error);
}

function startFallback(player, play) {
  if (!player.getAttribute('src')) return false;
  const url = new URL(player.src);
  if (url.origin !== location.origin || !/^\/(media|staged)\//.test(url.pathname)) return false;
  attach(player, url.pathname, play || player.autoplay || playRequested.has(player));
  return true;
}

function attach(player, original, play) {
  const position = player.currentTime;
  const source = new MediaSource();
  const session = {url: URL.createObjectURL(source)};
  originals.set(player, original);
  sessions.set(player, session);
  const events = new AbortController();
  const listen = (target, event, fn) => target.addEventListener(event, fn, {signal: events.signal});
  let buffer, pending, duration = Infinity, loading = false, failed = false, seek = null;
  let next = Math.max(0, Math.floor(position) - 1);
  const current = () => sessions.get(player) === session && player.src === session.url;

  function release() {
    events.abort();
    pending?.abort();
    URL.revokeObjectURL(session.url);
    if (sessions.get(player) === session) sessions.delete(player);
  }

  function failure(error) {
    if (!current() || failed || error.name === 'AbortError') return;
    failed = true;
    if (player.isConnected && player.controls) report(error.message);
    player.pause();
    if (source.readyState === 'open' && !buffer?.updating) source.endOfStream('decode');
  }

  async function pump() {
    if (!current() || failed || loading || buffer?.updating || source.readyState === 'closed') return;
    if (seek !== null) {
      next = seek;
      seek = null;
      if (buffer?.buffered.length) {
        buffer.remove(0, Infinity);
        return;
      }
    }
    if (next >= duration) {
      if (source.readyState === 'open') source.endOfStream();
      return;
    }
    // Paused previews only need the first frame. Bound both sides of the playhead.
    if (buffer && next > player.currentTime + (player.paused ? 0 : 5)) return;
    if (buffer?.buffered.length && player.currentTime - buffer.buffered.start(0) > 12) {
      buffer.remove(0, player.currentTime - 6);
      return;
    }
    loading = true;
    pending = new AbortController();
    try {
      const response = await request({source:original, start:next, preview:!player.controls}, pending.signal);
      const data = await response.arrayBuffer();
      if (!current() || pending.signal.aborted || source.readyState === 'closed') return;
      if (!buffer) {
        duration = Number(response.headers.get('X-Playback-Duration'));
        source.duration = duration;
        const mime = response.headers.get('Content-Type');
        const codecs = response.headers.get('X-Playback-Codecs');
        buffer = source.addSourceBuffer(mime + '; codecs="' + codecs + '"');
        listen(buffer, 'updateend', pump);
        listen(buffer, 'error', () => failure(new Error('视频片段解码失败。')));
      }
      buffer.timestampOffset = next;
      buffer.appendBuffer(data);
      next += Number(response.headers.get('X-Playback-Seconds'));
    } catch (error) {
      failure(error);
    } finally {
      loading = false;
      pending = null;
      if (seek !== null) pump();
    }
  }

  listen(source, 'sourceopen', () => {
    URL.revokeObjectURL(session.url);
    pump();
  });
  listen(source, 'sourceclose', release);
  listen(player, 'play', pump);
  listen(player, 'timeupdate', pump);
  listen(player, 'seeking', () => {
    const time = player.currentTime;
    for (let i = 0; i < player.buffered.length; ++i)
      if (time >= player.buffered.start(i) && time < player.buffered.end(i)) return;
    // Seek straight to the selected second, even for a long, unbuffered file.
    seek = Math.max(0, Math.floor(time) - 1);
    pending?.abort();
    pump();
  });
  player.src = session.url;
  if (position) player.currentTime = position;
  if (play) player.play().catch(error => {
    if (error.name !== 'NotAllowedError') failure(error);
  });
}
