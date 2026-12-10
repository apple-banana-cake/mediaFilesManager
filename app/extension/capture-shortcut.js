(() => {
  let shortcut = null;
  const fallback = 'Shift+Alt+C';
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === 'local' && changes.capture_shortcut) shortcut = changes.capture_shortcut.newValue || fallback;
  });
  chrome.storage.local.get('capture_shortcut').then(saved => {
    if (shortcut === null) shortcut = saved.capture_shortcut || fallback;
  });
  window.addEventListener('keydown', event => {
    if (!chrome.runtime?.id || !event.isTrusted || !document.hasFocus() || document.hidden) return;
    if (event.composedPath().some(node => node.isContentEditable || node.matches?.('input, textarea, select, [role="textbox"]'))) return;
    if (!shortcut || captureKeyCombination(event) !== shortcut) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (!event.repeat) chrome.runtime.sendMessage({type:'mfm-capture-shortcut'}).catch(() => {});
  }, true);
})();
