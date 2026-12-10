import {upgradeRoamingPosters} from '/roaming.js';

// Keep measured geometry when offscreen batches release their cards and media records.
export function createScrollingFeed({grid,notice,footer,initial,firstPage,mark,pageSize,card,timelineBatch,fetchPage,report,refresh}){
  const batches=[], mounted=new Map();
  const total=initial.total;
  let columns=0, width=0, gap=0, caption=0, heightLimit=0;
  let frame=0, resizeFrame=0, closed=false, pending=null, failed=null;
  const posters=timelineBatch?null:upgradeRoamingPosters(grid,report,true);

  function batchAt(number){
    while(batches.length<=number)batches.push({ratios:null,top:0,end:0});
    return batches[number];
  }
  function mount(number,items){
    const batch=batchAt(number);
    const node=document.createElement('div');
    if(timelineBatch){
      node.className='rv-date-batch';
      node.innerHTML=timelineBatch(items,number*pageSize);
      batch.lastDay=node.lastElementChild.querySelector('h3').textContent;
    }else{
      batch.ratios=Float32Array.from(items,row=>{
        const poster=row.cover||row;
        return poster.width>0&&poster.height>0?poster.width/poster.height:0;
      });
      node.className='rv-gallery-batch';
      node.innerHTML=items.map((row,i)=>card(row,number*pageSize+i,'gallery')).join('');
    }
    const next=[...mounted.keys()].filter(key=>key>number).sort((a,b)=>a-b)[0];
    grid.insertBefore(node,mounted.get(next)?.node||null);
    mounted.set(number,{items,node});
  }
  function bookmark(){
    if(!window.scrollY)return {index:0,scrollTop:true};
    let best=null;
    for(const button of grid.querySelectorAll('.rv-work')){
      const r=button.getBoundingClientRect();
      if(r.bottom<=0||r.top>=innerHeight)continue;
      if(!best||Math.abs(r.top)<Math.abs(best.top))best={index:Number(button.dataset.rindex),top:r.top};
    }
    return best && {...best,batches:batches.length};
  }
  function restore(mark){
    if(!mark)return;
    if(mark.scrollTop){window.scrollTo(0,0);return;}
    const button=grid.querySelector('[data-rindex="'+Math.min(mark.index,total-1)+'"]');
    if(button)window.scrollBy(0,button.getBoundingClientRect().top-mark.top);
  }
  function layout(from=0){
    footer.hidden=batches.length*pageSize<total;
    if(timelineBatch){
      let top=from?batches[from-1].end:0;
      for(let n=from;n<batches.length;n++){
        const batch=batches[n], node=mounted.get(n)?.node;
        if(node){
          const heading=node.querySelector('h3');
          heading.hidden=heading.textContent===batches[n-1]?.lastDay;
          node.style.top=top+'px';
          batch.height=node.offsetHeight;
        }
        batch.top=top;
        top+=batch.height||mounted.get(firstPage)?.node.offsetHeight||innerHeight;
        batch.end=top;
      }
      grid.style.height=top+'px';
      return;
    }
    const style=getComputedStyle(grid);
    const count=style.gridTemplateColumns.split(' ').length;
    const spacing=parseFloat(style.columnGap)||0;
    const nextWidth=(grid.clientWidth-spacing*(count-1))/count;
    const limit=innerHeight*1.1;
    if(count!==columns||nextWidth!==width||limit!==heightLimit)from=0;
    columns=count;width=nextWidth;gap=spacing;heightLimit=limit;
    caption=parseFloat(style.getPropertyValue('--gallery-caption'));
    const bottoms=from&&batches[from-1]?.bottoms?[...batches[from-1].bottoms]:Array(columns).fill(0);
    for(let n=from;n<batches.length;n++){
      const batch=batches[n],holder=mounted.get(n);
      batch.top=Math.min(...bottoms);
      const length=Math.min(pageSize,total-n*pageSize);
      for(let i=0;i<length;i++){
        const col=bottoms.indexOf(Math.min(...bottoms));
        const height=Math.min(heightLimit,width/(batch.ratios?.[i]||4/3));
        const tile=holder?.node.children[i];
        if(tile){
          tile.style.width=width+'px';
          tile.style.transform='translate('+col*(width+gap)+'px,'+bottoms[col]+'px)';
          tile.querySelector('.rv-picture').style.height=height+'px';
        }
        bottoms[col]+=height+caption+gap;
      }
      batch.end=Math.max(...bottoms)-gap;
      batch.bottoms=[...bottoms];
    }
    grid.style.height=Math.max(0,batches.at(-1)?.end||0)+'px';
  }
  function drop(number){
    mounted.get(number)?.node.remove();
    mounted.delete(number);
  }
  function status(message,retry=false){
    notice.replaceChildren();
    notice.hidden=!message;
    if(!message)return;
    notice.append(message);
    if(retry){
      const button=document.createElement('button');
      button.type='button';button.className='button';button.textContent='重试';
      button.onclick=()=>{failed=null;sync();};
      notice.append(button);
    }
  }
  async function load(number){
    const request=new AbortController();
    pending=request;
    status('正在载入作品…');
    try{
      const data=await fetchPage(number,request.signal);
      if(closed)return;
      if(data.total!==total){refresh();return;}
      const mark=bookmark();
      if(data.items.length)mount(number,data.items);
      layout(Math.min(number,batches.length));
      restore(mark);
      status('');
    }catch(error){
      if(closed)return;
      failed=number;
      report('roam.list_failed');
      status('作品载入失败：'+error.message,true);
    }finally{
      pending=null;
      schedule();
    }
  }
  function sync(){
    if(closed||!grid.clientWidth)return;
    const top=-grid.getBoundingClientRect().top, bottom=top+innerHeight;
    const near=innerHeight*.8;
    let candidate=null, distance=Infinity;
    function consider(n,start,end){
      const delta=Math.max(0,start-bottom,top-end);
      if(delta<=near && delta<distance){candidate=n;distance=delta;}
    }
    for(let n=0;n<batches.length;n++){
      const {top:start,end}=batches[n];
      if(mounted.has(n)){
        if((end<top-near*2||start>bottom+near*2)&&!mounted.get(n).node.contains(document.activeElement))drop(n);
      }else consider(n,start,end);
    }
    if(batches.length*pageSize<total)consider(batches.length,batches.at(-1)?.end||0,Infinity);
    if(candidate!==null && candidate!==failed && !pending){failed=null;void load(candidate);}
    if(failed!==null && candidate===null){failed=null;status('');}
  }
  function schedule(){
    if(closed||frame)return;
    frame=requestAnimationFrame(()=>{frame=0;sync();});
  }
  function scheduleResize(){
    if(resizeFrame)return;
    resizeFrame=requestAnimationFrame(()=>{
      resizeFrame=0;
      const mark=bookmark();
      layout();restore(mark);schedule();
    });
  }
  function imageLoaded(event){
    const img=event.target;
    const button=img.closest('.rv-work');
    if(img.tagName!=='IMG'||!img.naturalWidth||!button)return;
    const index=Number(button.dataset.rindex), n=Math.floor(index/pageSize);
    const batch=batches[n];
    if(!batch?.ratios||batch.ratios[index%pageSize])return;
    const mark=bookmark();
    batch.ratios[index%pageSize]=img.naturalWidth/img.naturalHeight;
    layout(n);restore(mark);schedule();
  }
  if(!timelineBatch)grid.classList.add('rv-packed');
  mount(firstPage,initial.items);
  if(mark?.batches)batchAt(Math.min(mark.batches,Math.ceil(total/pageSize))-1);
  layout();
  let lastWidth=grid.clientWidth;
  const observer=new ResizeObserver(()=>{
    if(lastWidth===grid.clientWidth)return;
    lastWidth=grid.clientWidth;scheduleResize();
  });
  observer.observe(grid);
  if(!timelineBatch)grid.addEventListener('load',imageLoaded,true);
  window.addEventListener('scroll',schedule,{passive:true});
  window.addEventListener('resize',scheduleResize);
  schedule();
  return {
    bookmark,restore,
    batch(index){return mounted.get(Math.floor(index/pageSize))?.items;},
    changeDensity(value){
      const mark=bookmark();
      grid.dataset.density=value;
      layout();restore(mark);schedule();
    },
    favorite(id,value){
      for(const {items} of mounted.values()){
        const row=items.find(row=>row.id===id);
        if(row){row.favorite=value;return row;}
      }
    },
    close(){
      closed=true;pending?.abort();cancelAnimationFrame(frame);cancelAnimationFrame(resizeFrame);
      window.removeEventListener('scroll',schedule);
      window.removeEventListener('resize',scheduleResize);
      grid.removeEventListener('load',imageLoaded,true);
      observer.disconnect();posters?.();mounted.clear();grid.replaceChildren();
    },
  };
}
