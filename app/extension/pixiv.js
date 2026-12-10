// This function is self-contained because Chrome serializes it into the active tab.
export async function readPixiv() {
  const match=location.pathname.match(/^\/(?:[a-z]{2}\/)?artworks\/(\d+)\/?$/);
  if(location.hostname!=='www.pixiv.net'||!match)throw new Error('请先打开Pixiv作品详情页');
  async function get(path){const response=await fetch(path,{credentials:'include',signal:AbortSignal.timeout(15000)});if(!response.ok)throw new Error('Pixiv请求失败：'+response.status);const json=await response.json();if(json.error)throw new Error(json.message||'Pixiv拒绝访问，请确认登录状态');return json.body;}
  const body=await get('/ajax/illust/'+match[1]);
  const image=body.urls?.original;
  if(!image||!new URL(image).pathname.includes('/img-original/'))throw new Error('未取得原图地址，未使用压缩图代替');
  const description=new DOMParser().parseFromString(body.illustComment||body.description||'','text/html');
  // Preserve visible text, paragraph breaks and the target of abbreviated hyperlinks.
  for(const node of description.querySelectorAll('script,style'))node.remove();
  for(const br of description.querySelectorAll('br'))br.replaceWith('\n');
  for(const block of description.querySelectorAll('p,div'))block.append('\n');
  for(const anchor of description.querySelectorAll('a')){
    let href=anchor.getAttribute('href')||'';
    if(href.startsWith('/jump.php?')){try{href=decodeURIComponent(href.split('?')[1]);}catch{}}
    const text=anchor.textContent||'';
    if(/^https?:\/\//.test(href)&&!text.includes(href))anchor.append(' ('+href+')');
  }
  let avatar='';try{const user=await get('/ajax/user/'+body.userId+'?full=1');avatar=user.imageBig||user.image||'';}catch{}
  let assets=[],animation=null;
  const originalPath=new URL(image).pathname;
  const wholeGif=body.pageCount===1 && /\.gif$/i.test(originalPath) && !/_ugoira\d+\.gif$/i.test(originalPath);
  if(body.illustType===2 && !wholeGif){
    const info=await get('/ajax/illust/'+match[1]+'/ugoira_meta');
    if(!Array.isArray(info.frames)||!info.frames.length||info.frames.length>1000||!/_ugoira0\.[a-z]+$/i.test(new URL(image).pathname))throw new Error('未取得完整动图原始帧信息');
    // Start from the site's original first frame, never its 600px ZIP preview.
    assets=info.frames.map((frame,i)=>{
      const url=new URL(image);
      url.pathname=originalPath.replace(/_ugoira0(\.[a-z]+)$/i,'_ugoira'+i+'$1');
      return {url:url.href,kind:'image',width:body.width,height:body.height};
    });
    animation={delays:info.frames.map(frame=>frame.delay)};
  }else if(body.pageCount>1){
    const pages=await get('/ajax/illust/'+match[1]+'/pages');
    if(!Array.isArray(pages)||pages.length!==body.pageCount||pages.length>1000)throw new Error('未取得完整多页作品');
    assets=pages.map(page=>({url:page.urls?.original,preview_url:page.urls?.small || page.urls?.regular,kind:'image',width:page.width,height:page.height}));
  }else assets=[{url:image,kind:'image',width:body.width,height:body.height}];
  if (assets.length && !assets[0].preview_url && body.urls?.small) assets[0].preview_url = body.urls.small;
  for(const asset of assets){
    const url=new URL(asset.url);
    if(url.protocol!=='https:'||!url.hostname.endsWith('.pximg.net')||!url.pathname.includes('/img-original/'))throw new Error('未取得完整原图，未使用压缩图代替');
    if(!animation && /\.gif$/i.test(url.pathname))asset.capture_type='animation';
  }
  const published=[body.createDate,body.uploadDate].find(value=>typeof value==='string'&&/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)&&Number.isFinite(Date.parse(value)));
  return {source_url:'https://www.pixiv.net/artworks/'+match[1],image_url:image,title:body.illustTitle||body.title||'',
    assets,animation,published_at:published?new Date(published).toISOString():null,
    description:description.body.textContent.trim(),tags:(body.tags?.tags||[]).map(t=>t.tag).filter(Boolean),
    page_count:body.pageCount,illust_type:body.illustType,width:body.width,height:body.height,
    author:{id:body.userId,name:body.userName,avatar_url:avatar}};
}
