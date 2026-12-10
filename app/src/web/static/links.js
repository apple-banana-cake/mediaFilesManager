export function linkList(rows, esc) {
  return (rows||[]).map(row => {
    let host; try {const url=new URL(row.url);if(!['http:','https:'].includes(url.protocol))return '';host=url.hostname;}catch{return '';}
    return `<a class="source-link" href="${esc(row.url)}" target="_blank" rel="noopener noreferrer"><span class="site-symbol" data-site-host="${esc(host)}" aria-hidden="true">↗<img src="/site-icon/${encodeURIComponent(host)}" alt="" loading="lazy"></span>${esc(row.alias||host)}</a>`;
  }).join('');
}
export function linkFields(rows, esc) {
  return `<div class="link-fields">${[...(rows||[]),{url:'',alias:''}].map(row=>`<div class="link-field"><input type="url" data-link-url value="${esc(row.url)}" placeholder="https://…" aria-label="链接网址"><input data-link-alias value="${esc(row.alias)}" maxlength="300" placeholder="展示名称（可选）" aria-label="链接展示名称"><button type="button" data-remove-link aria-label="移除此链接">×</button></div>`).join('')}</div><button type="button" class="button" data-add-link>添加链接</button>`;
}
export function readLinks(host) {
  return [...host.querySelectorAll('.link-field')].map(row=>({url:row.querySelector('[data-link-url]').value.trim(),alias:row.querySelector('[data-link-alias]').value.trim()})).filter(row=>row.url);
}
export function wireLinks(host, esc, changed) {
  host.addEventListener('click',event=>{
    const node=event.target.closest('button');if(!node)return;
    if(node.hasAttribute('data-remove-link')){node.closest('.link-field').remove();changed();}
    if(node.hasAttribute('data-add-link')){const temp=document.createElement('div');temp.innerHTML=linkFields([],esc);host.querySelector('.link-fields').append(temp.querySelector('.link-field'));}
  });
}
