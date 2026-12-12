// Enrollment is initiated from the extension UI. The media tab stays active.
const desktopPairForm=document.querySelector('#desktop-pair form');
desktopPairForm.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=desktopPairForm.querySelector('button');
  if(button.disabled)return;
  const status=document.querySelector('#pair-status');
  const port=desktopPairForm.elements.port.valueAsNumber;
  const challenge=crypto.randomUUID().replaceAll('-','');
  button.disabled=true;
  status.textContent='请在桌面窗口底部核对编号 '+challenge.slice(-6).toUpperCase()+'，点击「允许连接」。';
  try{
    const result=await chrome.runtime.sendMessage({type:'work-pair-desktop',port,challenge});
    if(!result?.ok)throw new Error(result?.error || '连接未完成，请重试');
    status.textContent='已连接桌面版。';
    document.dispatchEvent(new Event('desktop-connected'));
  }catch(error){status.textContent=error.message;}
  finally{button.disabled=false;}
});
