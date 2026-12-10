// Also loaded by the standalone (file://) user guide.
(() => {
  let lastRegion;
  function rememberRegion(event) {
    const region = event.target.closest?.('[data-page-region]');
    if (region) lastRegion = region;
  }
  document.addEventListener('focusin', rememberRegion, true);
  document.addEventListener('pointerdown', rememberRegion, true);

  window.addEventListener('keydown', event => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
        event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;

    // A redraw can leave focus on the body. Hit testing still sees the top native modal or its backdrop.
    const modal = document.querySelector('dialog:modal');
    const layer = modal ? document.elementFromPoint(innerWidth / 2, innerHeight / 2)?.closest('dialog:modal')
      || document.activeElement?.closest('dialog:modal') || modal : document;
    const focus = document.activeElement;
    const local = focus?.closest('[data-page-local]');
    const region = focus?.closest('[data-page-region]') || lastRegion;
    const steps = [...layer.querySelectorAll('[data-page-step]')].filter(button => button.getClientRects().length);
    const enabled = steps.filter(button => !button.disabled);
    // Choose a pair before checking the requested direction. At its boundary stay in that pair.
    const first = enabled.find(button => local?.contains(button))
      || enabled.find(button => region?.contains(button))
      || enabled.find(button => !button.closest('[data-page-local]'))
      || enabled[0];
    if (!first) return;
    const pagerSelector = '.page-controls, [data-page-local], [data-page-region]';
    const pager = first.closest(pagerSelector);
    const direction = event.key === 'ArrowLeft' ? '-1' : '1';
    event.preventDefault();
    event.stopPropagation();
    const button = steps.find(step => step.dataset.pageStep === direction && step.closest(pagerSelector) === pager);
    if (button && !button.disabled && !event.repeat) button.click();
  }, true);
})();
