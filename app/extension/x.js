// Self-contained MAIN-world reader for the current post's media and metadata.
export function readXPage(options={}){
  try{globalThis.__mfmXComments?.setEnabled?.(false);}catch{} // Disable a pre-upgrade observer.
  const match=location.pathname.match(/^\/([A-Za-z0-9_]+)\/status\/(\d+)(?:\/(?:photo|video)\/\d+)?\/?$/);
  if(!['x.com','www.x.com'].includes(location.hostname)||!match)throw new Error('请打开X帖子详情页');
  const id=match[2],articles=[...document.querySelectorAll('article[data-testid="tweet"]')];
  const diagnostics={articles:articles.length,react_mounts:0,stores_found:0,state_matches:0,metadata_matches:0};
  const idText=value=>typeof value==='string'?value:Number.isSafeInteger(value)?String(value):'';
  const owns=card=>[...card.querySelectorAll('a[href]')].filter(a=>a.querySelector('time')&&!a.closest?.('[data-testid="quoteTweet"]'));
  const article=articles.find(card=>owns(card).some(link=>link.getAttribute('href')?.match(/\/status\/(\d+)(?:$|[/?#])/)?.[1]===id));
  if(!article)throw new Error('当前帖子尚未加载，请打开详情并重试');
  const textNode=article.querySelector('[data-testid="tweetText"]');
  const text=textNode&&!textNode.closest?.('[data-testid="quoteTweet"]')?(textNode.innerText||textNode.textContent||''):'';
  const states=[],stores=new WeakSet(),fibers=new WeakSet(),queue=[];
  function storeState(value){
    const store=value?.store;if(!store||typeof store!=='object'||stores.has(store)||states.length>=4)return;
    stores.add(store);
    if(typeof store.getState!=='function'||typeof store.dispatch!=='function'||typeof store.subscribe!=='function')return;
    try{const state=store.getState();if(state?.entities?.tweets?.entities&&state?.entities?.users?.entities){states.push(state.entities);diagnostics.stores_found++;}}catch{}
  }
  for(const element of [article,...article.querySelectorAll('*')].slice(0,2000)){
    for(const key of Object.getOwnPropertyNames(element)){
      if(key.startsWith('__reactProps$')){queue.push(element[key]);diagnostics.react_mounts++;}
      else if(key.startsWith('__reactFiber$')){
        diagnostics.react_mounts++;
        let fiber=element[key];
        for(let i=0;fiber&&i<96&&!fibers.has(fiber);i++,fiber=fiber.return){
          fibers.add(fiber);
          if(fiber.memoizedProps){queue.push(fiber.memoizedProps);storeState(fiber.memoizedProps);storeState(fiber.memoizedProps.value);}
          let hook=fiber.memoizedState;for(let j=0;hook&&j<32;j++,hook=hook.next)storeState(hook.memoizedState);
          let context=fiber.dependencies?.firstContext;for(let j=0;context&&j<16;j++,context=context.next)storeState(context.memoizedValue);
        }
      }
    }
  }
  const normalized=new WeakMap(),seen=new WeakSet();
  for(const state of states){const tweet=state.tweets.entities[id];if(tweet&&typeof tweet==='object'){queue.unshift(tweet);normalized.set(tweet,state);diagnostics.state_matches++;}}
  let tweet=null;
  for(let i=0;i<queue.length&&i<30000;i++){
    const value=queue[i];if(!value||typeof value!=='object'||seen.has(value)||value instanceof Node)continue;seen.add(value);
    const legacy=value.legacy||value;
    if((idText(value.rest_id)||idText(legacy.id_str))===id&&(legacy.extended_entities?.media||value.mediaDetails)){
      const rawUser=value.core?.user_results?.result||legacy.user||value.user||{};
      const user=typeof rawUser==='string'?normalized.get(value)?.users.entities[rawUser]||{}:rawUser;
      tweet={id_str:id,created_at:legacy.created_at,full_text:value.note_tweet?.note_tweet_results?.result?.text||legacy.full_text||legacy.text||text,
        extended_entities:legacy.extended_entities,mediaDetails:value.mediaDetails,
        entities:{...(legacy.entities||{}),...(value.note_tweet?.note_tweet_results?.result?.entity_set||{})},
        user:{name:user.core?.name||user.legacy?.name||user.name,screen_name:user.core?.screen_name||user.legacy?.screen_name||user.screen_name,
          profile_image_url_https:user.avatar?.image_url||user.legacy?.profile_image_url_https||user.profile_image_url_https}};
      diagnostics.metadata_matches++;break;
    }
    let descriptors;try{descriptors=Object.getOwnPropertyDescriptors(value);}catch{continue;}
    for(const key of Object.keys(descriptors).slice(0,1000)){
      if(queue.length>=60000)break;
      if(['_owner','_store','return','child','sibling','alternate','stateNode','quoted_status_result','retweeted_status_result'].includes(key))continue;
      const child=descriptors[key].value;if(child&&typeof child==='object')queue.push(child);
    }
  }
  const visible=new Set(),hashtags=[];
  if(textNode&&!textNode.closest?.('[data-testid="quoteTweet"]'))for(const link of textNode.querySelectorAll?.('a[href]')||[]){
    if(link.closest?.('[data-testid="quoteTweet"]'))continue;
    try{
      const url=new URL(link.getAttribute('href'),'https://x.com');
      if(url.origin==='https://x.com'&&/^\/hashtag\/[^/]+\/?$/.test(url.pathname)){
        const name=decodeURIComponent(url.pathname.replace(/^\/hashtag\//,'').replace(/\/$/,''));if(name)hashtags.push(name);
      }
    }catch{}
  }
  for(const link of article.querySelectorAll('a[href]')){
    if(link.closest?.('[data-testid="quoteTweet"]'))continue;
    const media=link.getAttribute('href')?.match(new RegExp('/status/'+id+'/(?:photo|video)/(\\d+)'));if(media)visible.add(media[1]);
  }
  const result={source_url:'https://x.com/'+match[1]+'/status/'+id,text,hashtags,visible_media_count:visible.size,published_at:owns(article)[0]?.querySelector('time')?.getAttribute?.('datetime')||null};
  if(tweet)result.tweet=JSON.parse(JSON.stringify(tweet));
  if(options.diagnostics)result.diagnostics=diagnostics;
  return result;
}

export function buildXCapture(page,tweet=page.tweet){
  const source=new URL(page.source_url),match=source.pathname.match(/^\/([A-Za-z0-9_]+)\/status\/(\d+)$/);
  if(source.hostname!=='x.com'||!match||!tweet||String(tweet.id_str||tweet.id||'')!==match[2])throw new Error('未取得当前帖子的完整作品数据');
  const user=tweet.user||{},handle=user.screen_name;
  if(!handle||handle.toLowerCase()!==match[1].toLowerCase())throw new Error('帖子发布者身份不一致');
  const media=tweet.extended_entities?.media||tweet.mediaDetails;
  if(!Array.isArray(media)||!media.length||media.length>1000)throw new Error('当前帖子没有可获取的原始媒体');
  if(page.visible_media_count>media.length)throw new Error('作品数据缺少页面中的部分媒体，未保存不完整作品');
  const assets=media.map(item=>{
    if(item.type==='photo'){
      const url=new URL(item.media_url_https||item.media_url);
      if(url.hostname!=='pbs.twimg.com'||!url.pathname.startsWith('/media/'))throw new Error('X原图地址无效');
      const ext=(url.pathname.match(/\.([A-Za-z]+)$/)?.[1]||url.searchParams.get('format')||'jpg').toLowerCase();
      url.pathname=url.pathname.replace(/\.[A-Za-z]+$/,'');url.search='';url.searchParams.set('format',ext);url.searchParams.set('name','orig');
      return {url:url.href,kind:'image',capture_type:ext==='gif'?'animation':'image',width:item.original_info?.width||0,height:item.original_info?.height||0};
    }
    if(['video','animated_gif'].includes(item.type)){
      const variants=(item.video_info?.variants||[]).filter(v=>v.content_type==='video/mp4'&&new URL(v.url).hostname==='video.twimg.com');
      const area=v=>{const size=new URL(v.url).pathname.match(/\/(\d+)x(\d+)\//);return size?Number(size[1])*Number(size[2]):0;};
      variants.sort((a,b)=>area(b)-area(a)||(b.bitrate||0)-(a.bitrate||0));
      if(!variants.length)throw new Error('没有可验证的原始MP4版本，未使用视频封面代替');
      return {url:variants[0].url,preview_url:item.media_url_https,kind:'video',capture_type:item.type==='animated_gif'?'animation':'video'};
    }
    throw new Error('不支持的X作品媒体类型');
  });
  let description=tweet.full_text||tweet.text||page.text||'';
  for(const item of media)if(item.url)description=description.replace(item.url,'');
  for(const link of tweet.entities?.urls||[])if(link.expanded_url)description=description.replace(link.url,link.expanded_url);
  description=description.trim();
  const tags=[...new Set([...(tweet.entities?.hashtags||[]).map(t=>t.text),...(page.hashtags||[])].filter(t=>typeof t==='string').map(t=>t.trim().replace(/^[#＃]/u,'')).filter(t=>t&&t.length<=300))].slice(0,2000);
  const date=[tweet.created_at,page.published_at].map(value=>Date.parse(value||'')).find(Number.isFinite);
  const title=description.split(/(?<=[。！？])|(?<=[.!?])(?=\s)|[\r\n]/,1)[0].slice(0,300);
  return {site:'x',source_url:page.source_url,title,description,tags,published_at:Number.isFinite(date)?new Date(date).toISOString():null,page_count:assets.length,assets,
    author:{id:String(user.id_str||user.id||handle),handle,name:user.name||handle,avatar_url:user.profile_image_url_https||user.profile_image_url||''}};
}

export function selectCapture(result,mode='auto'){
  if(!result?.assets?.length)throw new Error('没有可获取的作品资源');
  if(mode==='auto')return result;
  if(!['image','animation','video'].includes(mode))throw new Error('采集类型无效');
  const assets=result.assets.filter(asset=>(result.animation?'animation':asset.capture_type||asset.kind)===mode);
  if(!assets.length)throw new Error('当前作品没有'+{image:'图片',animation:'动图',video:'视频'}[mode]+'，请使用对应的获取按钮');
  return {...result,assets,page_count:result.animation?result.page_count:assets.length};
}
