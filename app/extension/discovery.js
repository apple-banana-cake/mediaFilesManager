// Reads only this tool's connection marker, never unrelated local page contents.
(()=>{
  if(window.__mfmDiscovery){window.__mfmDiscovery();return;}
  let running=false,last=0;
  function report(data){window.postMessage({type:'mfm-extension-status',...data},location.origin);}
  async function discover(select=false,retry=false){
    if(!select && !retry && (running||Date.now()-last<750))return;
    const marker=document.querySelector('meta[name="mfm-connection"]');
    if(!marker){
      if(document.querySelector('meta[name="application-name"][content="MediaFilesManager"]'))report({phase:'error',message:'当前服务未提供自动连接信息，请退出旧服务后重新启动工具。',version:chrome.runtime.getManifest().version});
      return;
    }
    running=true;last=Date.now();
    try{
      const info=JSON.parse(marker.content);
      if(info.application!=='media-files-manager'||info.protocol!==2||typeof info.key!=='string')throw new Error('工具连接协议不兼容，请更新工具和扩展。');
      const version=chrome.runtime.getManifest().version;
      report({phase:'connecting',message:'已发现Chrome扩展，正在自动连接。',version});
      const result=await chrome.runtime.sendMessage({type:'mfm-discovered',origin:location.origin,...info,select,retry});
      report({...result,version});
    }catch(error){report({phase:'error',message:'自动连接失败：'+error.message,version:chrome.runtime.getManifest().version});}
    finally{running=false;}
  }
  window.__mfmDiscovery=discover;
  window.addEventListener('message',event=>{if(event.source===window&&event.origin===location.origin&&event.data?.type==='mfm-discover')discover(event.data.select===true,event.data.retry===true);});
  discover();
})();
