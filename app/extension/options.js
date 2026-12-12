async function refresh(retry=false){
  const status=document.getElementById('status');
  try{
    const result=await chrome.runtime.sendMessage({type:'mfm-connection-status',retry});
    const targets=result?.targets || [];
    status.textContent=targets.length?'已连接'+targets.map(t=>t.mode==='desktop'?'桌面版':'网页版').join('、'):
      result?.message || '正在等待媒体管理器启动。';
    document.getElementById('address').textContent=targets.map(t=>t.origin).join(' · ');
  }catch(error){status.textContent='连接检查失败：'+error.message;}
}
document.getElementById('retry').onclick=()=>refresh(true);
globalThis.chrome?.runtime?.onMessage?.addListener(message=>{if(message.type==='mfm-targets')refresh();});
refresh(true);
setInterval(()=>refresh(),2000);
