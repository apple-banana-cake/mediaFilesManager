// A version family is independent of folders, album membership and originals.
export function versionPanel(root,{api,esc,size,hint,toast,refresh}){
  const box=root.querySelector('.versions');
  let ticket=0;
  function draw(markup){
    box.innerHTML='<div class="version-bar"><strong>版本与差异</strong>'+hint('版本与差异','versions','保存关联后，每张图仍有独立的文件、分组和资料。')+
      '<button class="button" type="button" data-dismiss>收起</button></div>'+markup;
    box.hidden=false;
    box.querySelector('[data-dismiss]').onclick=()=>{ticket++;box.hidden=true;};
    box.scrollIntoView({block:'nearest'});
  }
  function bind(selector,handler){
    for(const button of box.querySelectorAll(selector))button.onclick=async()=>{
      button.disabled=true;
      try{await handler(button.dataset);}catch(error){toast(error.message,true);}
      finally{button.disabled=false;}
    };
  }
  async function list(ignored=false,offset=0){
    const seq=++ticket;
    const {groups,more}=await api('/api/versions?ignored='+Number(ignored)+'&offset='+offset);
    if(seq!==ticket||!box.isConnected)return;
    if(!groups.length&&offset)return list(ignored,offset-12);
    draw('<h3>'+(ignored?'已确认不同':'已保存的版本')+'</h3>'+groups.map((g,i)=>
      '<div class="version-bar"><img loading="lazy" src="/thumb/'+g[0].id+'" alt=""><span>'+
      (ignored?g.map(r=>esc(r.name)).join(' 与 '):'主版本 · '+esc(g[0].name)+' · 共 '+g.length+' 张')+
      '</span><button type="button" class="button" data-review="'+i+'">'+(ignored?'恢复核对':'管理版本')+'</button></div>').join('')+
      (!groups.length?'<p>这里还没有记录。</p>':'')+
      (offset?'<button type="button" class="button" data-next="-12">上一页</button>':'')+
      (more?'<button type="button" class="button" data-next="12">下一页</button>':''));
    bind('[data-next]',d=>list(ignored,offset+Number(d.next)));
    bind('[data-review]',async d=>{
      const ids=groups[d.review].map(r=>r.id);
      if(!ignored)return compare(ids,true);
      await api('/api/versions',{op:'restore',ids});
      refresh();await list(true,offset);
    });
  }
  async function compare(ids,saved=false){
    const seq=++ticket;
    const {items}=await api('/api/versions',{op:'compare',ids});
    if(seq!==ticket||!box.isConnected)return;
    const field=(label,values)=>'<div><b>'+label+'</b> '+(values.filter(Boolean).map(esc).join('、')||'—')+'</div>';
    draw('<p>选择一张作为主版本。保留每张图的标签、来源与原有组归属。</p><div class="version-pair">'+
      items.map((r,i)=>'<article><img loading="lazy" src="/thumb/'+r.id+'" alt="">'+
        '<label><input type="radio" name="preferred" value="'+r.id+'" '+(!i?'checked':'')+'> 主版本 · '+esc(r.name)+'</label>'+
        '<small>'+esc(r.original)+' · '+(r.width||'?')+' × '+(r.height||'?')+' · '+esc(size(r.size))+'</small>'+
        field('标签',r.tags.map(t=>[t.category,t.name].filter(Boolean).join(' / ')))+field('发布者',r.authors)+field('来源',r.sources)+
        field('备注',[r.notes])+field('简介',[r.description])+
        (saved?'<button type="button" class="button" data-detach="'+r.id+'">解除此图关联</button>':'')+'</article>').join('')+
      '</div><div class="version-bar"><button type="button" class="button primary" data-keep>'+
      (saved?'更新主版本':'标为同一作品的版本')+'</button>'+
      (!saved&&items.length===2?'<button type="button" class="button" data-ignore>确认不同，今后忽略</button>':'')+'</div>');
    bind('[data-keep]',async()=>{
      const preferred=Number(box.querySelector('[name=preferred]:checked').value);
      await api('/api/versions',{op:saved?'primary':'join',ids,preferred});
      toast('已保存版本关联。');await list();
    });
    bind('[data-ignore]',async()=>{
      await api('/api/versions',{op:'ignore',ids});
      refresh();await list(true);
    });
    bind('[data-detach]',async d=>{
      await api('/api/versions',{op:'detach',ids:[Number(d.detach)]});
      await list();
    });
  }
  return {list,compare};
}

export async function removalNotes(api,ids,groups){
  const keep=new Set(ids);
  const rows=groups.filter(g=>g.some(id=>keep.has(id)));
  const candidates=[...new Set(rows.flat())];
  if(!candidates.length)return [];
  const {items}=await api('/api/versions',{op:'compare',ids:candidates});
  const byId=new Map(items.map(item=>[item.id,item]));
  const warnings=[];
  for(const group of rows){
    const retained=group.filter(id=>!keep.has(id)).map(id=>byId.get(id));
    for(const id of group.filter(mid=>keep.has(mid))){
      const r=byId.get(id),summary=[];
      const unique=r.tags.filter(tag=>!retained.some(s=>s.tags.some(t=>t.id===tag.id)));
      if(unique.length)summary.push('标签 '+unique.map(t=>t.name).join('、'));
      for(const [key,label] of [['notes','备注'],['description','简介'],['favorite','收藏']])
        if(r[key]&&!retained.some(s=>s[key]===r[key]))summary.push(label);
      for(const [key,label] of [['authors','发布者'],['sources','来源链接']])
        if(r[key].some(value=>!retained.some(s=>s[key].includes(value))))summary.push(label);
      if(summary.length)warnings.push(r.name+' · '+summary.join('，'));
    }
  }
  return [...new Set(warnings)];
}
