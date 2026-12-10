// Executed in the capture tab's isolated world by chrome.scripting.
export function showCaptureNotice(source, message = '获取完成，已加入待处理导入') {
  if (location.href !== source || !document.body) return;
  const host = document.createElement('div');
  Object.assign(host.style, {
    position:'fixed', inset:'auto 18px 18px auto', maxWidth:'calc(100vw - 36px)',
    zIndex:'2147483647', pointerEvents:'none'
  });
  const notice = document.createElement('div');
  notice.setAttribute('role','status');
  Object.assign(notice.style, {
    color:'#fff', background:'#214733', border:'1px solid #87aa94', borderRadius:'4px',
    padding:'12px 16px', boxShadow:'0 4px 18px #0003', font:'14px/1.5 system-ui, sans-serif'
  });
  host.attachShadow({mode:'open'}).append(notice);
  document.body.append(host);
  notice.textContent = message;
  setTimeout(() => host.remove(), 6000);
}
