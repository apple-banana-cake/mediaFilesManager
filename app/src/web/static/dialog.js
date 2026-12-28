// Keep the underlying editor or settings dialog and its focus intact while asking.
export function askConfirmation(message, accept='确定', title='确认操作') {
  if (document.querySelector('#action-confirm')) return Promise.resolve(false);
  const dialog=document.createElement('dialog');
  dialog.id='action-confirm';
  dialog.className='modal';
  dialog.setAttribute('aria-labelledby','confirm-title');
  dialog.setAttribute('aria-describedby','confirm-message');
  dialog.innerHTML='<form method="dialog"><div class="modal-heading"><h2 id="confirm-title"></h2></div><p id="confirm-message"></p><div class="modal-actions"><button class="button" value="cancel">取消</button><button class="button primary" value="accept" autofocus></button></div></form>';
  dialog.querySelector('h2').textContent=title;
  dialog.querySelector('p').textContent=message;
  dialog.querySelector('.primary').textContent=accept;
  document.body.append(dialog);
  return new Promise(resolve=>{
    dialog.addEventListener('close',()=>{
      dialog.remove();
      resolve(dialog.returnValue==='accept');
    },{once:true});
    dialog.showModal();
  });
}

export async function readResponse(response) {
  if(response.ok && response.headers?.get('Content-Type')?.includes('application/json')){
    return response.json();
  }
  const raw=await response.text();
  let data;
  try { data=JSON.parse(raw); } catch(error) {
    throw new Error('HTTP '+response.status+' · '+error.message+(raw?'\n'+raw.slice(0,4000):''));
  }
  if(!response.ok){
    const error=new Error(data?.error || ('HTTP '+response.status+' · '+raw.slice(0,4000)));
    error.kind=data?.kind;
    throw error;
  }
  return data;
}

export async function consumeEvents(response,receive){
  if(!response.ok)await readResponse(response);
  const reader=response.body.getReader(),decoder=new TextDecoder();
  const fragments=[];
  try{
    for(;;){
      const {value,done}=await reader.read();
      const lines=decoder.decode(value,{stream:!done}).split('\n');
      const tail=lines.pop();
      for(const line of lines){
        fragments.push(line);
        const packet=fragments.join('');
        fragments.length=0;
        if(packet)receive(JSON.parse(packet));
      }
      if(tail)fragments.push(tail);
      if(done)break;
    }
  }finally{reader.releaseLock();}
}
