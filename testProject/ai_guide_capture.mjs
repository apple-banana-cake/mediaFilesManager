import {writeFile} from 'node:fs/promises';
import path from 'node:path';

export async function captureAI({url,group,single,mode,output,call,evaluate,click,until}) {
  await call('Emulation.setDeviceMetricsOverride',{width:1500,height:1050,deviceScaleFactor:1.5,mobile:false});
  async function capture(selector,name) {
    await evaluate('document.querySelector('+JSON.stringify(selector)+').scrollIntoView({block:"center",behavior:"instant"})');
    await call('Runtime.evaluate',{expression:'document.fonts.ready.then(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))))',awaitPromise:true});
    const clip=await evaluate('(()=>{const r=document.querySelector('+JSON.stringify(selector)+').getBoundingClientRect();return {x:r.x+scrollX,y:r.y+scrollY,width:r.width,height:r.height,scale:1}})()');
    const shot=await call('Page.captureScreenshot',{format:'webp',quality:95,clip,captureBeyondViewport:false});
    await writeFile(path.join(output,name+'.webp'),Buffer.from(shot.data,'base64'));
  }
  if(mode==='tag-model') {
    await call('Page.navigate',{url:url+'#manage'});
    await click('[data-tag-action=ai-organize]');
    await until(()=>evaluate("document.querySelector('#tag-ai-refresh')?.disabled===false"));
    await click('#tag-ai-refresh');
    await until(()=>evaluate("document.querySelector('#tag-ai-model')?.options.length===2"));
    await evaluate("(()=>{const m=document.querySelector('#tag-ai-model');m.value='text-demo';m.dispatchEvent(new Event('change',{bubbles:true}));})()");
    await capture('#modal','aiTagOrganize-1');
    return;
  }
  if(mode==='usage') {
    await click('[data-select="'+single+'"]');
    await click('.media-card [data-select]:not([data-select="'+group+'"]):not([data-select="'+single+'"])');
    await click('#batch-ai');
    await click('[data-ai-op=run]:not(:disabled)');
    await until(()=>evaluate("document.querySelector('.ai-status')?.textContent.includes('正在处理')"));
    await click('[data-ai-op=stop]');
    await until(()=>evaluate("document.querySelector('[data-ai-op=run]')?.textContent==='继续未完成'"));
    await capture('.batch-setup','aiUsage-1');
    await click('[data-ai-op=run]');
    await until(()=>evaluate("document.querySelector('.ai-status')?.textContent.includes('完成 2 件')"));
    await capture('.batch-setup','aiUsage-2');
    return;
  }
  if(mode==='library-ai') {
    await until(()=>evaluate("document.querySelectorAll('.media-card [data-select]').length>=3"));
    await click('[data-select="'+single+'"]');
    await click('.media-card [data-select]:not([data-select="'+group+'"]):not([data-select="'+single+'"])');
    await capture('#selection-bar','libraryAI-1');
    await click('#batch-ai');
    await click('[data-ai-op=run]:not(:disabled)');
    await until(()=>evaluate("!!document.querySelector('[data-ai-op=batch-review]:not(:disabled)')"));
    await click('[data-batch-filter="pending"]');
    await click('[data-proposal="0"]');
    await capture('#batch-ai-page','libraryAI-2');
    await click('[data-ai-op=batch-review]:not(:disabled)');
    await click('[data-batch-row="0"]');
    await capture('#modal','libraryAI-3');
    return;
  }
  if(mode==='organize-tags'){
    await call('Page.navigate',{url:url+'#manage'});
    await until(()=>evaluate("(()=>{const b=[...document.querySelectorAll('#category-tree button')].find(n=>n.textContent.startsWith('场景'));if(!b)return false;b.click();return true;})()"));
    await click('#tags-select-page');
    const point=await evaluate("(()=>{const r=document.querySelector('[data-tag-action=aliases]').getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};})()");
    await call('Input.dispatchMouseEvent',{type:'mousePressed',button:'left',clickCount:1,...point});
    await call('Input.dispatchMouseEvent',{type:'mouseReleased',button:'left',clickCount:1,...point});
    await until(()=>evaluate("document.querySelector('.action-feedback')?.textContent.includes('只能编辑一个标签')"));
    const feedback=await call('Page.captureScreenshot',{format:'webp',quality:94});
    await writeFile(path.join(output,'disabledActions-1.webp'),Buffer.from(feedback.data,'base64'));
    await click('#tags-select-page');
    await click('[data-select-tag]');
    await click('[data-tag-action=aliases]');
    await capture('#modal','disabledActions-2');
    await click('#modal-cancel');
    await click('#tags-select-page');
    await click('[data-tag-action=ai-organize]');
    await until(()=>evaluate("document.querySelector('#tag-ai-profile')?.disabled===false"));
    await evaluate("(()=>{const s=document.querySelector('#tag-ai-scope');s.value='all';s.dispatchEvent(new Event('change',{bubbles:true}));})()");
    await capture('#modal','aiTagOrganize-1');
    await click('#modal-submit');
    await until(()=>evaluate("location.hash==='#tag-review' && !document.querySelector('#tag-review-root').hidden"));
    await click('[data-org-row="1"]');
    await capture('.workspace','aiTagOrganize-2');
    await evaluate("window.confirm=()=>true;document.querySelector('#org-exit').click()");
    await until(()=>evaluate("location.hash==='#manage'"));
    return;
  }
  if(mode==='series-display'){
    await call('Page.navigate',{url:url+'#edit?ids='+Number(single)+'&tool=ai'});
    await click('[data-ai-op=run]:not(:disabled)');
    await click('[data-proposal="0"]');
    await capture('.ai-review','aiTagging-7');
    await click('[data-proposal="2"]');
    await capture('.ai-review','aiTagging-8');
    return;
  }
  if(mode==='draft-tags'){
    await call('Page.navigate',{url:url+'#edit?ids='+Number(single)+'&tool=ai'});
    await until(()=>evaluate("!!document.querySelector('[data-ai-op=run]:not(:disabled)')"));
    for(const name of ['燕子','鸽子']){
      await evaluate("document.querySelector('#editor-new-tag').value="+JSON.stringify(name));
      await click('[data-editor=new-tag]');
    }
    await click('[data-ai-op=run]');
    await click('[data-proposal="1"]');
    await capture('.ai-review','aiTaxonomy-5');
    return;
  }
  if(mode==='taxonomy') {
    await call('Page.navigate',{url:url+'#edit?ids='+Number(single)+'&tool=ai'});
    await click('[data-ai-op=run]:not(:disabled)');
    await click('[data-proposal="2"]');
    await capture('.ai-review','aiTaxonomy-1');
    for(const [index,action,query] of [[0,'alias','海猫'],[1,'primary','海岸']]) {
      await click('[data-proposal="'+index+'"]');
      await click('[data-ai-op=edit]');
      await evaluate(`(()=>{const s=document.querySelector('[data-edit=action]');s.value='${action}';s.dispatchEvent(new Event('change',{bubbles:true}))})()`);
      await click('[data-edit=target] + .select-control button');
      await evaluate(`(()=>{const s=document.querySelector('.select-popup input');s.value='${query}';s.dispatchEvent(new Event('input'))})()`);
      await click('.select-popup [role=option]');
      await capture('#modal','aiTaxonomy-'+(index+2));
      await click('#modal-submit');
    }
    await click('[data-proposal="2"]');
    await click('[data-ai-op=edit]');
    await evaluate("document.querySelector('[data-edit=category]').value='海鸟'");
    await capture('#modal','aiTaxonomy-4');
    return;
  }
  await call('Page.navigate',{url:url+'#settings'});
  await until(()=>evaluate("!!document.querySelector('#ai-settings fieldset:not([disabled])')"));
  await click('#ai-new');
  await click('#ai-format + .select-control .select-trigger');
  await until(()=>evaluate("document.querySelectorAll('[role=listbox][aria-label=\"API 格式\"] [role=option]').length===4"));
  await capture('#ai-settings','aiConnections-1');
  await click('[role=listbox][aria-label="API 格式"] [role=option]:last-child');
  await until(()=>evaluate("document.querySelector('#ai-format').value==='ollama' && document.querySelector('#ai-name').value==='Ollama'"));
  await capture('#ai-settings','aiConnections-2');
  await click('[data-ai=test]');
  await until(()=>evaluate("document.querySelector('#ai-settings [role=status]').textContent.includes('已测试 2 个模型')"));
  await click('#ai-model + .select-control .select-trigger');
  await until(()=>evaluate("document.querySelectorAll('[role=listbox][aria-label=\"默认模型\"] [role=option]').length===2"));
  await capture('#ai-settings','aiConnections-3');
  await click('[role=listbox][aria-label="默认模型"] [role=option]:last-child');
  await evaluate("(()=>{const b=document.querySelector('#ai-base');b.value='http://localhost:11434/denied';b.dispatchEvent(new Event('input',{bubbles:true}));})()");
  await click('[data-ai=test]');
  await until(()=>evaluate("document.querySelector('#modal').open && document.querySelector('#ai-test-state').dataset.state==='failure'"));
  await capture('#modal','aiConnections-4');
  await click('#modal-cancel');
  await capture('#ai-settings','aiConnections-5');
  await click('#ai-manage');
  await capture('#ai-settings','aiConnections-6');
  if(mode==='connections')return;
  await call('Emulation.setDeviceMetricsOverride',{width:1500,height:660,deviceScaleFactor:1.5,mobile:false});
  await call('Page.navigate',{url:url+'#edit?ids='+Number(group)});
  await until(()=>evaluate("!!document.querySelector('.editor-tools .editor-bulk') && !!document.querySelector('.ai-picker')"));
  await capture('.editor-sidebar','aiTagging-1');
  await click('[data-editor=choose-members]');
  await click('[data-ai-member]');
  await until(()=>evaluate("document.querySelector('#member-selection small').textContent.includes('1')"));
  await capture('.editor-sidebar','aiTagging-2');
  await call('Emulation.setDeviceMetricsOverride',{width:1500,height:1050,deviceScaleFactor:1.5,mobile:false});
  await call('Page.navigate',{url:url+'#edit?ids='+Number(single)});
  await until(()=>evaluate("!!document.querySelector('#editor-ai-tool') && !document.querySelector('.editor-bulk') && !!document.querySelector('.ai-picker')"));
  await click('#editor-ai-tool > summary');
  await click('.ai-picker summary');
  await click('.ai-picker [data-model-load]');
  await until(()=>evaluate("!!document.querySelector('.ai-model[data-model=\"vision-denied\"]')"));
  await until(()=>evaluate("document.querySelectorAll('.ai-model').length>=2"));
  await capture('#editor-ai-tool','aiTagging-3');
  await click('.ai-picker .ai-model');
  await until(()=>evaluate("document.querySelector('[data-ai-effort]')?.disabled===false"));
  await click('[data-ai-effort] + .select-control .select-trigger');
  await until(()=>evaluate("document.querySelectorAll('[role=listbox][aria-label=\"思考强度\"] [role=option]').length===4"));
  await click('[role=listbox][aria-label="思考强度"] [role=option]:last-child');
  await until(()=>evaluate("document.querySelector('[data-ai-effort]').value==='high'"));
  await capture('#editor-ai-tool','aiTagging-4');
  await click('[data-ai-op=run]');
  await until(()=>evaluate("!!document.querySelector('.ai-proposal')"));
  await click('[data-proposal="0"]');
  await evaluate("document.querySelector('[data-proposal=\"2\"]').dispatchEvent(new MouseEvent('click',{bubbles:true,ctrlKey:true}))");
  await until(()=>evaluate("document.querySelectorAll('.ai-proposal.selected').length===2"));
  await capture('#editor-ai-tool','aiTagging-5');
  await click('[data-ai-op=edit]');
  await until(()=>evaluate("document.querySelector('#modal').open && document.querySelectorAll('.ai-edit-suggestion').length===2"));
  await capture('#modal','aiTagging-6');
}

