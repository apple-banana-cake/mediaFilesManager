import {askConfirmation} from '/dialog.js';
import {pagination} from '/controls.js';

const W=2400,H=1600;
const clamp=(value,min,max)=>Math.round(Math.max(min,Math.min(max,value)));

export async function renderBoard(host,options){
  const {api,esc,hint,toast,spec,dirty,navigate,clean}=options;
  const root=document.createElement('section');
  root.className='work-config mood-board';
  host.replaceChildren(root);
  const $=selector=>root.querySelector(selector);
  const params=Number.isSafeInteger(spec.id)&&spec.id>0?'?id='+spec.id:'';
  const result=await api('/api/boards'+params);
  if(!root.isConnected)return;
  const board=spec.fresh||!result.board?{cards:[],name:'',id:null}:result.board;
  const cards=board.cards;
  let index=-1,zoom=1,busy=false,drag,queryVersion=0;
  const btn=(text,key,style='')=>'<button type="button" class="button '+style+'" data-board="'+key+'">'+text+'</button>';
  root.innerHTML='<div class="version-bar"><strong>灵感板 '+hint('灵感板','inspiration','拖动位置，点选后可调整大小、取景范围或便签。点保存后配对设备也可打开。')+'</strong>'+
    '<select aria-label="选择画板" data-boards>'+(!board.id?'<option value="">新画板</option>':'')+
    result.boards.map(r=>'<option value="'+r.id+'" '+(r.id===board.id?'selected':'')+'>'+esc(r.name)+'</option>').join('')+'</select>'+
    btn('新建','new')+btn('删除画板','delete')+'</div>'+
    '<div class="version-bar"><input maxlength="80" aria-label="画板名称" placeholder="给画板命名" data-board-name value="'+esc(board.name)+'">'+
    btn('保存画板','save','primary')+btn('另存为新画板','copy')+'<small role="status"></small></div>'+
    '<div class="version-bar">'+btn('＋ 库内作品','picker')+btn('＋ 便签','note')+btn('＋ 色卡','color')+
    '<label>视图 <input type="range" data-scale min="25" max="150" value="100" step="5"></label><output data-scale-label>100%</output></div>'+
    '<section class="board-picker" hidden><form><input name="keyword" type="search" aria-label="搜索库内作品" placeholder="按名字、标签或发布者搜索" maxlength="300">'+
    '<button class="button" type="submit">搜索</button>'+btn('收起','picker')+'</form><div data-board-list></div></section>'+
    '<div class="board-work"><div class="board-port" tabindex="0" aria-label="画板平面，可滚动查看"><div class="board-spacer"><div class="board-paper"></div></div></div>'+
    '<section class="board-inspector" aria-label="选中元素"></section></div>';
  const paper=$('.board-paper'),port=$('.board-port'),inspector=$('.board-inspector'),picker=$('.board-picker');
  const status=$('[role=status]');
  const name=$('[data-board-name]');
  $('[data-board=delete]').hidden=!board.id;
  $('[data-board=copy]').hidden=!board.id;
  function change(){
    dirty(true);
    status.textContent='未保存 · '+cards.length+' / 100';
  }
  function position(node,c){
    node.style.left=c.x+'px';node.style.top=c.y+'px';
    node.style.width=c.w+'px';node.style.height=c.h+'px';
    if(c.type==='media'){
      const image=node.querySelector('img');
      if(image){
        image.style.objectPosition=c.cx+'% '+c.cy+'%';
        image.style.transformOrigin=c.cx+'% '+c.cy+'%';
        image.style.transform='scale('+(c.zoom/100)+')';
      }
    }else{
      node.style.backgroundColor=c.color;
      const [r,g,b]=c.color.slice(1).match(/../g).map(v=>parseInt(v,16));
      node.style.color=(r*299+g*587+b*114)>140000?'#142423':'#fff';
      node.textContent=c.type==='color'?c.color:c.text||'写下想法';
    }
  }
  function render(){
    paper.innerHTML=cards.map((c,i)=>'<button class="board-card" type="button" data-card="'+i+'" aria-label="'+
      (c.type==='media'?'作品 '+c.id:c.type==='color'?'色卡':'便签')+'">'+
      (c.type==='media'?'<span>作品 #'+c.id+'</span><img draggable="false" loading="lazy" src="/thumb/'+c.id+'" alt="">':'')+'</button>').join('');
    cards.forEach((c,i)=>position(paper.children[i],c));
    select(index);
  }
  function select(i){
    index=i;
    for(const node of paper.children)node.setAttribute('aria-pressed',String(Number(node.dataset.card)===index));
    const c=cards[i];
    if(!c){
      inspector.innerHTML='<b>自由排版</b><p>添加作品、色卡或便签。拖动元素摆放，点选后用方向键微调。触屏上拖动画板空白处可平移。</p>';
      return;
    }
    const field=(title,key,min,max,range=false)=>'<label>'+title+' <input type="'+(range?'range':'number')+'" data-attr="'+key+'" min="'+min+'" max="'+max+'" value="'+c[key]+'"></label>';
    inspector.innerHTML='<b>'+({note:'便签',media:'作品取景',color:'色卡'})[c.type]+'</b>'+
      (c.type==='note'?'<textarea aria-label="便签内容" maxlength="1000" data-attr="text" placeholder="写下想法">'+esc(c.text)+'</textarea>':'')+
      (c.type!=='media'?'<label>颜色 <input type="color" data-attr="color" value="'+c.color+'"></label>':'')+
      '<div class="board-dims">'+field('宽','w',80,800)+field('高','h',60,800)+field('左','x',0,W-c.w)+field('上','y',0,H-c.h)+'</div>'+
      (c.type==='media'?field('放大局部','zoom',100,500,true)+field('水平位置','cx',0,100,true)+field('垂直位置','cy',0,100,true)+btn('查看原作','open'):'')+
      '<div class="version-bar">'+btn('置顶','front')+btn('复制','duplicate')+btn('移出','remove')+'</div>';
  }
  function move(x,y){
    const c=cards[index];
    c.x=clamp(x,0,W-c.w);c.y=clamp(y,0,H-c.h);
    for(const key of ['x','y']){
      const input=inspector.querySelector('[data-attr='+key+']');
      if(input&&input!==document.activeElement)input.value=c[key];
    }
    position(paper.children[index],c);change();
  }
  function add(batch){
    if(!batch.length)return;
    if(cards.length+batch.length>100)return toast('画板最多放 100 个元素。',true);
    for(const item of batch){
      const i=cards.length;
      const w=item.type==='color'?156:240,h=item.type==='color'?100:172;
      cards.push({x:32+(i%8)*274,y:30+(Math.floor(i/8)%8)*192,w,h,zoom:100,cx:50,cy:50,...item});
    }
    index=cards.length-1;
    render();change();
    const last=cards[index];
    port.scrollLeft=Math.max(0,(last.x+last.w+30)*zoom-port.clientWidth);
    port.scrollTop=Math.max(0,(last.y+last.h+30)*zoom-port.clientHeight);
  }
  function scale(){
    zoom=Number($('[data-scale]').value)/100;
    $('[data-scale-label]').textContent=Math.round(zoom*100)+'%';
    paper.style.transform='scale('+zoom+')';
    $('.board-spacer').style.width=W*zoom+'px';$('.board-spacer').style.height=H*zoom+'px';
  }
  $('[data-scale]').oninput=scale;
  name.oninput=change;
  inspector.oninput=e=>{
    const input=e.target,k=input.dataset.attr,c=cards[index];
    if(!k||!c)return;
    if(['color','text'].includes(k))c[k]=input.value;
    else{
      if(!input.value)return;
      c[k]=clamp(Number(input.value),Number(input.min),Number(input.max));
      inspector.querySelector('[data-attr=x]').max=W-c.w;
      inspector.querySelector('[data-attr=y]').max=H-c.h;
    }
    move(c.x,c.y);
  };
  inspector.onchange=e=>{
    if(e.target.dataset.attr)e.target.value=cards[index][e.target.dataset.attr];
  };
  paper.onpointerdown=e=>{
    const card=e.target.closest('[data-card]');
    if(!card||busy||e.button!==0)return;
    select(Number(card.dataset.card));
    const c=cards[index];
    drag={pointer:e.pointerId,x:e.clientX,y:e.clientY,left:c.x,top:c.y};
    card.setPointerCapture(e.pointerId);
  };
  paper.onpointermove=e=>{
    if(drag?.pointer!==e.pointerId||busy)return;
    move(drag.left+(e.clientX-drag.x)/zoom,drag.top+(e.clientY-drag.y)/zoom);
  };
  paper.onlostpointercapture=()=>{drag=null;};
  paper.onclick=e=>{const node=e.target.closest('[data-card]');if(node)select(Number(node.dataset.card));};
  paper.onkeydown=e=>{
    const v={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowDown:[0,1],ArrowUp:[0,-1]}[e.key];
    if(!v||!e.target.matches('[data-card]'))return;
    e.preventDefault();e.stopPropagation();
    select(Number(e.target.dataset.card));
    const c=cards[index],delta=e.shiftKey?10:1;
    move(c.x+delta*v[0],c.y+delta*v[1]);
  };
  async function choices(page=0){
    const version=++queryVersion;
    const query=new URLSearchParams({spec:JSON.stringify({keyword:picker.querySelector('input').value}),offset:page*60});
    const {items,total}=await api('/api/media?'+query);
    if(version!==queryVersion)return;
    $('[data-board-list]').innerHTML='<div class="board-thumbs">'+items.map(r=>'<button type="button" data-board-item="'+r.id+'"><img alt="" loading="lazy" src="/thumb/'+r.id+'">'+esc(r.alias||r.original_name||'未命名')+'</button>').join('')+'</div>'+
      (total?'<div class="pagination">'+pagination(page,Math.ceil(total/60),'data-board-page','作品')+'</div>':'没有匹配的作品。');
  }
  picker.querySelector('form').onsubmit=e=>{e.preventDefault();choices().catch(error=>toast(error.message,true));};
  $('[data-boards]').onchange=async e=>{
    const ok=await navigate('board',{id:Number(e.target.value)});
    if(ok===false)e.target.value=board.id||'';
  };
  root.onclick=async e=>{
    const button=e.target.closest('button');
    if(!button||busy)return;
    const d=button.dataset,op=d.board;
    try{
      if(d.boardItem)return add([{type:'media',id:Number(d.boardItem)}]);
      if(d.boardPage)return await choices(Number(d.boardPage));
      if(!op)return;
      if(op==='picker'){picker.hidden=!picker.hidden;if(!picker.hidden)await choices();return;}
      if(op==='new'){
        if(!spec.fresh)return navigate('board',{fresh:true});
        if(await clean()){dirty(false);await renderBoard(host,options);}
        return;
      }
      if(op==='note'||op==='color'){
        add([{type:op,text:'',color:op==='note'?'#ffecaf':'#26796f'}]);
        if(op==='note')inspector.querySelector('textarea')?.focus();
        return;
      }
      if(['save','delete','copy'].includes(op)){
        if(op==='delete'&&!await askConfirmation('删除这张画板和上面的便签？库内作品会保留。','删除画板'))return;
        if(op!=='delete'&&!name.value.trim()){name.focus();return toast('请先给画板命名。',true);}
        busy=true;root.inert=true;
        try{
          const data=await api('/api/boards',{id:op==='copy'?null:board.id,revision:board.revision,
            name:name.value.trim(),cards,delete:op==='delete'});
          if(!root.isConnected)return;
          dirty(false);
          toast(op==='delete'?'已删除画板。':'画板已保存。');
          if(!data.board&&!Object.keys(spec).length){
            await renderBoard(host,options);
          }else if(data.board?.id===spec.id&&op==='save'){
            board.revision=data.board.revision;
            name.value=board.name=data.board.name;
            status.textContent='已保存 · '+cards.length+' / 100';
            const select=$('[data-boards]');
            select.selectedOptions[0].textContent=board.name;
            const display=select.nextElementSibling?.querySelector('.select-value');
            if(display)display.textContent=board.name;
          }else await navigate('board',data.board?{id:data.board.id}:{});
        }finally{busy=false;root.inert=false;}
        return;
      }
      const c=cards[index];
      if(!c)return;
      if(op==='open')return navigate('library',{},0,c.id);
      if(op==='duplicate')return add([{...c,x:Math.min(W-c.w,c.x+20),y:Math.min(H-c.h,c.y+20)}]);
      if(op==='front'){cards.push(...cards.splice(index,1));index=cards.length-1;}
      else if(op==='remove'){cards.splice(index,1);index=Math.min(index,cards.length-1);}
      else return;
      render();change();
    }catch(error){toast(error.message,true);}
  };
  const incoming=[];
  for(const mid of Array.isArray(spec.ids)?spec.ids.slice(0,60):[])if(Number.isSafeInteger(mid)&&mid>0)incoming.push({type:'media',id:mid});
  for(const color of Array.isArray(spec.colors)?spec.colors.slice(0,20):[])if(typeof color==='string'&&/^#[0-9a-f]{6}$/i.test(color))incoming.push({type:'color',color,text:''});
  scale();render();add(incoming);
}
