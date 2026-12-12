// Listen once for both the viewport and dynamically created scroll panels.
(() => {
  const timers = new WeakMap();
  document.addEventListener('scroll', event => {
    const box = event.target === document ? document.documentElement : event.target;
    if (!(box instanceof Element)) return;
    clearTimeout(timers.get(box));
    if (box.dataset.mfmScroll !== 'moving') box.dataset.mfmScroll = 'moving';
    timers.set(box, setTimeout(() => {
      box.dataset.mfmScroll = 'fading';
      timers.set(box, setTimeout(() => {
        delete box.dataset.mfmScroll;
        timers.delete(box);
      }, 120));
    }, 280));
  }, {passive:true, capture:true});
})();
