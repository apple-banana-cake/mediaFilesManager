function timestamp(seconds){
  const n=Math.floor(seconds||0);
  return [Math.floor(n/3600),Math.floor(n/60)%60,n%60].map(k=>String(k).padStart(2,'0')).join(':');
}

// The shared slot contains just the chosen work and point. Local reader history stays private.
export function createReading({api,meta,esc,hint,toast,navigate}){
  const key=()=>'mfm-share-reading:'+meta().library_id;
  let pending=null,timer,serial=Promise.resolve();
  function auto(){
    try{return localStorage.getItem(key())==='yes';}catch{return false;}
  }
  function publish(data,manual=true){
    clearTimeout(timer);
    serial=serial.then(async()=>{
      const {position}=await api('/api/reading',data);
      if(manual)toast(position?'已保存，可在其他设备的漫游首页接续。':'已清除共享位置。');
      for(const area of document.querySelectorAll('[data-shared-reading]'))draw(area,position);
    }).catch(error=>{if(manual)toast(error.message,true);});
    return serial;
  }
  function remember(data){
    if(!auto())return;
    clearTimeout(timer);
    timer=setTimeout(()=>{if(auto())publish(data,false);},700);
  }
  function follow(row,player){
    if(row.missing||row.media_type==='group'||!auto())return;
    remember({id:row.id});
    if(player){
      let last=0;
      const send=()=>{
        if(player.isConnected&&!player.error&&player.readyState&&player.currentTime>0)
          remember({id:row.id,seconds:player.currentTime});
      };
      player.addEventListener('pause',send);
      player.addEventListener('seeked',send);
      player.addEventListener('timeupdate',()=>{
        if(Date.now()-last>10000){last=Date.now();send();}
      });
    }
  }
  function draw(area,point){
    const text=point?(point.offset!=null?'第 '+(point.offset+1)+' 页':point.seconds?timestamp(point.seconds):''):'';
    area.innerHTML='<div class="version-bar"><b>跨设备接续</b>'+hint('跨设备接续','sharedReading','将一个阅读位置保存在电脑库中，已配对的设备都可以读取和更新。')+
      (point?'<button class="button" type="button" data-continue>'+esc(point.name)+' '+text+' · 继续</button><button class="button" type="button" data-clear-point>清除位置</button>':'<span>在作品或组内点「保存接续位置」</span>')+
      '<button type="button" class="button" data-refresh-point>刷新</button><label><input type="checkbox" data-share-progress '+(auto()?'checked':'')+'> 自动更新</label></div>';
    area.querySelector('[data-refresh-point]').onclick=()=>load(area);
    area.querySelector('[data-share-progress]').onchange=e=>{
      try{localStorage.setItem(key(),e.target.checked?'yes':'no');}catch{toast('无法保存本机设置。',true);}
      if(!e.target.checked)clearTimeout(timer);
      e.target.checked=auto();
    };
    if(point){
      area.querySelector('[data-clear-point]').onclick=()=>publish({clear:true});
      area.querySelector('[data-continue]').onclick=async()=>{
        try{
          const latest=await api('/api/reading');
          if(!latest.position){draw(area,null);return toast('接续位置已失效。');}
          pending=latest.position;
          await navigate('library',{},0,pending.id);
        }catch(error){pending=null;toast(error.message,true);}
      };
    }
  }
  async function load(area){
    try{
      await serial;
      const data=await api('/api/reading');
      if(area.isConnected)draw(area,data.position);
    }catch(error){if(area.isConnected)toast(error.message,true);}
  }
  return {
    publish,remember,follow,
    home(host){
      const area=document.createElement('section');
      area.dataset.sharedReading='';
      host.prepend(area);
      load(area);
    },
    take(id){const point=pending;pending=null;return point?.id===id?point:null;}
  };
}

export function seekTo(player,seconds){
  if(!player||seconds==null)return;
  const jump=()=>{if(player.isConnected)player.currentTime=Math.min(seconds,player.duration||seconds);};
  if(player.readyState)jump();
  else player.addEventListener('loadedmetadata',jump,{once:true});
}

export function videoMarks(area,row,player,{api,modal,closeModal,esc,hint,toast}){
  if(!player||row.media_type!=='video')return;
  let favorites=false;
  async function submit(fields){
    const {marks}=await api('/api/video-mark',{media_id:row.id,...fields});
    row.marks=marks;
    await closeModal(false);
    if(area.isConnected)draw();
  }
  function edit(mark){
    const time=mark?.seconds??player.currentTime;
    if(!Number.isFinite(time))return toast('请等待视频载入。',true);
    player.pause();
    modal(mark?'编辑时间点':'添加时间点',
      '<label class="field">位置（秒）<input type="number" min="0" step="0.001" id="mark-time" value="'+time.toFixed(3)+'"></label>'+
      '<label class="field">标签<input id="mark-label" maxlength="150" placeholder="例如 日落、远景" value="'+esc(mark?.label||'')+'"></label>'+
      '<label class="field">备注<textarea maxlength="1000" id="mark-notes">'+esc(mark?.notes||'')+'</textarea></label>'+
      '<label><input type="checkbox" id="mark-star" '+(mark?.favorite?'checked':'')+'> 收藏这个片段</label>',async()=>{
        const seconds=document.querySelector('#mark-time').valueAsNumber;
        if(!Number.isFinite(seconds)||seconds<0||seconds>player.duration)throw new Error('请填写视频时长内的秒数。');
        await submit({id:mark?.id,seconds,label:document.querySelector('#mark-label').value,
          notes:document.querySelector('#mark-notes').value,favorite:document.querySelector('#mark-star').checked});
      },'保存标记',null,{topic:'videoMarks',text:'标签仅描述这个时间点，不会修改作品标签。'});
  }
  function draw(){
    area.innerHTML='<div class="version-bar"><b>视频时间点</b>'+hint('视频时间点','videoMarks','保存当前位置、标签和备注，点时间即可跳转。')+
      '<button class="button" type="button" data-mark-add>标记当前位置</button><button class="button" type="button" data-mark-stars aria-pressed="'+favorites+'">'+(favorites?'显示全部':'只看收藏')+'</button></div>'+
      '<div class="video-marks">'+(row.marks||[]).filter(r=>!favorites||r.favorite).map(r=>
        '<article><button type="button" class="button" data-seek="'+r.seconds+'">'+(r.favorite?'★ ':'')+timestamp(r.seconds)+'</button>'+
        '<span>'+esc(r.label||'时间点')+'<small>'+esc(r.notes)+'</small></span>'+
        '<button type="button" class="button" data-mark-edit="'+r.id+'">编辑</button>'+
        '<button type="button" class="button" data-mark-remove="'+r.id+'">删除</button></article>').join('')+'</div>';
  }
  area.onclick=e=>{
    const d=e.target.closest('button')?.dataset;
    if(!d)return;
    e.stopPropagation();
    if('markAdd' in d)edit();
    if('markStars' in d){favorites=!favorites;draw();}
    if(d.seek)seekTo(player,Number(d.seek));
    if(d.markEdit)edit(row.marks.find(m=>m.id===Number(d.markEdit)));
    if(d.markRemove)modal('删除时间点','<p>仅删除这条时间点标记，视频会保留。</p>',
      ()=>submit({id:Number(d.markRemove),delete:true}),'删除标记');
  };
  draw();
}
