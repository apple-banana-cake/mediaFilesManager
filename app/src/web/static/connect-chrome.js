const statusText = document.querySelector('#status');
function discover(select=false) {
  window.postMessage({type: 'mfm-discover', select}, location.origin);
}
window.addEventListener('message', event => {
  if (event.source !== window || event.origin !== location.origin || event.data?.type !== 'mfm-extension-status') return;
  statusText.textContent = event.data.phase === 'connected'
    ? '已连接。可以关闭此页，在作品页采集后回到桌面窗口确认导入。'
    : event.data.message || '正在连接…';
});
document.querySelector('#retry').addEventListener('click', ()=>discover(true));
discover(document.visibilityState==='visible');
