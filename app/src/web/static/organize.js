import {habitPanel} from '/habits.js';
import {pagination} from '/controls.js';

const sections={later:'稍后整理',tags:'缺少标签',authors:'缺少发布者',source:'缺少来源',missing:'文件失效',copies:'工具副本',marked:'视频标记'};

export function historyMarkup(row,esc,hint){
  const {steps,sources=[],copies=[]}=row.history||{};
  const links=(items,label)=>items.length?'<div><b>'+label+'</b> '+items.map(r=>
    '<button type="button" class="button" data-open="'+r.id+'">'+esc(r.name)+'</button>').join(' ')+'</div>':'';
  return !steps&&!copies.length?'':'<section class="origin-trail"><h3>处理记录 '+hint('处理记录','origins','查看导入副本使用的库内原作和处理步骤。')+'</h3>'+
    links(sources,'来自')+(steps?'<p>'+esc(steps)+'</p>':'')+links(copies,'生成的副本')+'</section>';
}

export async function organize(root,{api,esc,hint,toast,openEditor,navigate,spec,page,meta}){
  const focus=Object.hasOwn(sections,spec.focus)?spec.focus:'later';
  const area=document.createElement('div');
  area.className='work-config organize';
  root.replaceChildren(area);
  const {items,counts}=await api('/api/organize?focus='+focus+'&offset='+page*24);
  if(!area.isConnected)return;
  const pages=Math.ceil(counts[focus]/24);
  if(page>0&&page>=pages)return navigate('organize',{focus},Math.max(0,pages-1));
  const drafts=document.querySelector('#import-link');
  area.innerHTML='<div class="version-bar"><strong>媒体库整理中心 '+hint('整理中心','organize','按电脑库中已有的资料检查，不改动文件。处理完成后手动移出清单。')+'</strong>'+
    '<button type="button" class="button" data-route="audit">体检与大文件</button>'+
    '<button type="button" class="button" data-route="gaps">组图查缺</button>'+
    '<button type="button" class="button" data-route="duplicates">图片查重</button></div>'+
    '<div class="org-filters">'+Object.entries(sections).map(([key,label])=>
      '<button type="button" class="button" aria-pressed="'+(key===focus)+'" data-focus="'+key+'">'+label+' <b>'+counts[key]+'</b></button>').join('')+'</div>'+
    '<div class="version-bar"><span>已入库作品可在不同设备继续整理。待导入草稿仍需确认。</span>'+
    (drafts&&!drafts.hidden?'<button class="button" type="button" data-drafts>'+esc(drafts.textContent)+'</button>':'')+
    '<button type="button" class="button" data-org-edit disabled>整理所选</button>'+
    '<button type="button" class="button" data-org-toggle disabled>'+(focus==='later'?'移出清单':'稍后整理')+'</button></div>'+
    '<div class="org-list">'+items.map(r=>'<article><input type="checkbox" data-org-id="'+r.id+'" aria-label="选择'+esc(r.alias||r.original_name)+'">'+
      '<button type="button" data-open="'+r.id+'"><img loading="lazy" alt="" src="/thumb/'+r.id+'">'+
      '<span>'+esc(r.alias||r.original_name)+'<small>'+esc([r.missing?'文件失效':'',r.steps,r.added?'已加入稍后整理':''].filter(Boolean).join(' · '))+'</small></span></button></article>').join('')+'</div>'+
    (items.length?'<div class="pagination">'+pagination(page,pages,'data-org-page','整理清单')+'</div>':
      '<p class="hint">'+(focus==='later'?'在作品详情或媒体库多选后点「稍后整理」，回到这里集中处理。':'当前没有这类记录。')+'</p>')+
    '<div data-habits></div>';
  habitPanel(area.querySelector('[data-habits]'),{meta,esc,hint,toast});
  const chosen=()=>Array.from(area.querySelectorAll('[data-org-id]:checked'),n=>Number(n.dataset.orgId));
  area.onchange=()=>{
    for(const button of area.querySelectorAll('[data-org-toggle],[data-org-edit]'))button.disabled=!chosen().length;
  };
  area.onclick=async e=>{
    const node=e.target.closest('button');
    if(!node)return;
    const d=node.dataset;
    if(d.focus)return navigate('organize',{focus:d.focus});
    if(d.orgPage)return navigate('organize',{focus},Number(d.orgPage));
    if('drafts' in d)return drafts.click();
    if('orgEdit' in d)return openEditor({ids:chosen().join(',')});
    if('orgToggle' in d){
      node.disabled=true;
      try{
        await api('/api/organize',{op:focus==='later'?'done':'add',ids:chosen()});
        if(area.isConnected)await organize(root,{api,esc,hint,toast,openEditor,navigate,spec,page,meta});
      }catch(error){toast(error.message,true);node.disabled=false;}
    }
  };
}
