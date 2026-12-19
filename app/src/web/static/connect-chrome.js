import {bindExtensionSetup} from '/extension-setup.js';

const statusText = document.querySelector('#status');
bindExtensionSetup(document.querySelector('.extension-guide'), async body => {
  const bootstrap = await fetch('/api/bootstrap', {cache:'no-store'});
  if (!bootstrap.ok) throw new Error('无法连接项目，请刷新页面重试。');
  const {token} = await bootstrap.json();
  const response = await fetch('/api/extension/setup', {
    method:'POST', headers:{'Content-Type':'application/json', 'X-Library-Token':token},
    body:JSON.stringify(body)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '无法读取扩展目录。');
  return result;
});
function discover(select=false) {
  window.postMessage({type: 'mfm-discover', select}, location.origin);
}
window.addEventListener('message', event => {
  if (event.source !== window || event.origin !== location.origin || event.data?.type !== 'mfm-extension-status') return;
  statusText.textContent = event.data.phase === 'connected'
    ? '已连接' + (event.data.version ? ' · ' + event.data.version : '') + '。可以关闭此页，在作品页采集后回到桌面窗口确认导入。'
    : event.data.message || '正在连接…';
});
document.querySelector('#retry').addEventListener('click', ()=>discover(true));
discover(document.visibilityState==='visible');
