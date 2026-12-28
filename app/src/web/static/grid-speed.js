// Keep only small decoded thumbnails. Page contents always come from a current,
// authenticated request. Neither originals nor library records are cached here.
export function gridSpeed(api, phone) {
  const images = new Map();
  const capacity = phone ? 32 : 60;
  let snapshot, pending, timer, active;
  function remember(img) {
    const src = img.getAttribute('src');
    if (!src?.startsWith('/thumb/') || !img.complete || !img.naturalWidth ||
        Math.max(img.naturalWidth, img.naturalHeight) > 256) return;
    images.delete(src);
    images.set(src, {img, at:performance.now()});
    if (images.size > capacity) images.delete(images.keys().next().value);
  }
  function cancel() {
    clearTimeout(timer);
    pending?.abort();
    pending = null;
    active?.abort();
    active = null;
  }
  function start(meta) {
    cancel();
    if (meta !== snapshot) {
      images.clear();
      snapshot = meta;
    }
    active = new AbortController();
    return active.signal;
  }
  function mount(grid, markup, library) {
    const nodes = [...grid.querySelectorAll('img[src^="/thumb/"]')];
    grid.innerHTML = markup;
    // Detach from retired cards so one thumbnail never retains an entire page.
    for (const img of nodes) img.remove();
    const current = [...grid.querySelectorAll('img[src^="/thumb/"]')].map(img => {
      const src = img.getAttribute('src');
      const cached = images.get(src);
      if (!cached || !library) return img;
      images.delete(src);
      if (performance.now() - cached.at > 20000) return img;
      const ready = cached.img;
      ready.loading = 'lazy';
      ready.fetchPriority = 'low';
      img.removeAttribute('src');
      img.replaceWith(ready);
      return ready;
    });
    // Read layout once for the page, then promote just the visible covers.
    const visible = current.filter(img => {
      const rect = img.closest('.card-preview').getBoundingClientRect();
      return rect.top < innerHeight && rect.bottom > 0;
    });
    for (const img of visible) {
      img.fetchPriority = 'high';
      img.loading = 'eager';
    }
    const owner = snapshot;
    return () => {
      const retained = library && owner === snapshot ? current.filter(img => {
        const rect = img.getBoundingClientRect();
        return rect.top < innerHeight && rect.bottom > 0;
      }).slice(0, capacity / 2) : [];
      for (const img of current) if (!img.complete) img.removeAttribute('src');
      for (const img of retained) remember(img);
    };
  }
  function preload(query, offset) {
    if (navigator.connection?.saveData || /(^|-)2g$/.test(navigator.connection?.effectiveType)) return;
    const request = new AbortController();
    pending = request;
    const {signal} = request;
    timer = setTimeout(async () => {
      if (signal.aborted || document.hidden || document.querySelector('dialog[open]')) return;
      try {
        const next = new URLSearchParams(query);
        next.set('offset', offset);
        const data = await api('/api/media?' + next, undefined, {signal, priority:'low'});
        const sources = data.items.filter(r => !r.missing && r.media_type !== 'audio')
          .flatMap(r => r.group ? r.group.previews : [r.id]).slice(0, phone ? 6 : 15)
          .map(id => '/thumb/' + id).filter(src => !images.has(src));
        async function worker() {
          while (!signal.aborted && sources.length && !document.hidden) {
            const img = new Image();
            img.decoding = 'async';
            img.alt = '';
            img.fetchPriority = 'low';
            const abort = () => img.removeAttribute('src');
            signal.addEventListener('abort', abort, {once:true});
            try {
              img.src = sources.shift();
              await img.decode();
              if (!signal.aborted) remember(img);
            } catch {} // A missing thumbnail will get its normal placeholder when opened.
            finally { signal.removeEventListener('abort', abort); }
          }
        }
        await Promise.all([worker(), worker()]);
      } catch {} // Speculation must not report an error for a page nobody opened.
    }, 750);
  }
  return {start, cancel, mount, preload};
}
