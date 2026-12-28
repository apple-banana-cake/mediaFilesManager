// Shared, themed controls. The original select remains the form's data source.
import {applyCategoryColor} from '/media-meta.js';
import {foldTagQuery, tagFilterFor, tagNameRank} from '/tag-search.js';
const instances = new WeakMap();
const optionSources = new WeakMap();
const popupMaxHeight = 320;
const onPhone = () => document.documentElement.classList.contains("android");
let serial = 0;
let activePopup = null;
let closeHelp = null;

function controlIcon(shape) {
  return `<svg viewBox="0 0 24 24" aria-hidden="true">${shape}</svg>`;
}

export function stepArrow(direction) {
  const path = direction < 0 ? 'm15 6-6 6 6 6' : 'm9 6 6 6-6 6';
  return controlIcon(`<path d="${path}"/>`);
}

// Spread the current page over the fewest rows that fit, keeping row counts within one card.
export function balanceCardRows(grid) {
  const cards = Array.from(grid.children);
  grid.dataset.balancedRows = '';
  let previousWidth;
  function fit() {
    const width = grid.getBoundingClientRect().width;
    if (!width || width === previousWidth || !cards.length) return;
    previousWidth = width;
    const style = getComputedStyle(grid);
    const gap = parseFloat(style.columnGap);
    const minimum = parseFloat(style.getPropertyValue('--card-min-width'));
    const capacity = Number(style.getPropertyValue('--card-columns')) || Math.max(1, Math.floor((width + gap) / (minimum + gap)));
    const rows = Math.ceil(cards.length / capacity);
    let index = 0;
    for (let row = 0; row < rows; row++) {
      const columns = Math.floor(cards.length / rows) + (row < cards.length % rows ? 1 : 0);
      const basis = Math.floor((width - (columns - 1) * gap) / columns) + 'px';
      for (let column = 0; column < columns; column++) cards[index++].style.flexBasis = basis;
    }
  }
  fit();
  // Changing row widths can also change the grid height. Write after observer delivery.
  let frame = 0;
  const observer = new ResizeObserver(([entry]) => {
    if (frame || entry.contentRect.width === previousWidth) return;
    frame = requestAnimationFrame(() => { frame = 0; fit(); });
  });
  observer.observe(grid);
  return () => {
    observer.disconnect();
    cancelAnimationFrame(frame);
    delete grid.dataset.balancedRows;
    for (const card of cards) card.style.removeProperty('flex-basis');
  };
}

/** page is zero-based; actionAttributes and label are static markup from each view. */
export function pagination(page, pages, actionAttributes, label, disabled = false) {
  if (pages <= 0) return '';
  const count = Math.min(5, pages);
  const start = Math.max(0, Math.min(page - 2, pages - count));
  function control(target, name, icon, {dot = false, step = 0} = {}) {
    const current = target === page;
    return `<button type="button" class="${dot ? 'page-dot' : 'page-arrow'}" ${actionAttributes} data-page="${target}"
      aria-label="${name}" title="${name}" ${step ? `data-page-step="${step}"` : ''} ${dot && current ? 'aria-current="page"' : ''}
      ${disabled || current || target < 0 || target >= pages ? 'disabled data-disabled-reason="'+(disabled?'正在处理当前操作，请稍候。':current?'已在此页。':target<0?'已在第一页。':'已在最后一页。')+'"' : ''}>
      ${icon}</button>`;
  }
  const dots = Array.from({length:count}, (_, i) => {
    const target = start + i;
    return control(target, `第 ${target + 1} 页`, controlIcon('<circle cx="12" cy="12" r="6"/>'), {dot:true});
  });
  return `<span class="page-controls" role="group" aria-label="${label}分页">
    ${control(0, '首页', controlIcon('<path d="m12 6-6 6 6 6m6-12-6 6 6 6"/>'))}
    ${control(page - 1, '上一页', stepArrow(-1), {step:-1})}
    <span class="page-dots">${dots.join('')}</span>
    ${control(page + 1, '下一页', stepArrow(1), {step:1})}
    ${control(pages - 1, '末页', controlIcon('<path d="m6 6 6 6-6 6m6-12 6 6-6 6"/>'))}</span>
    <span class="page-count">${page + 1} / ${pages}</span>`;
}

export function bindDetailDismiss(dialog, dismiss, canvas = null) {
  // A native dialog receives pointer events for its backdrop as well as its own padding.
  function onBackdrop(event) {
    if (canvas && event.target === canvas) return true;
    if (event.target !== dialog) return false;
    const box = dialog.getBoundingClientRect();
    return event.clientX < box.left || event.clientX >= box.right ||
           event.clientY < box.top || event.clientY >= box.bottom;
  }
  let pressedOutside = false;
  dialog.addEventListener('pointerdown', event => {
    pressedOutside = event.isPrimary && event.button === 0 && onBackdrop(event);
  });
  dialog.addEventListener('pointercancel', () => { pressedOutside = false; });
  dialog.addEventListener('click', event => {
    const shouldDismiss = pressedOutside && onBackdrop(event);
    pressedOutside = false;
    if (shouldDismiss) dismiss();
  });
  dialog.addEventListener('cancel', event => { event.preventDefault(); dismiss(); });
}

export function observeHelpTips() {
  let anchor=null,panel=null,timer,shownAt;
  function close(){
    clearTimeout(timer);
    if(anchor){anchor.removeAttribute('aria-describedby');anchor.removeAttribute('aria-controls');anchor.setAttribute('aria-expanded','false');}
    panel?.remove();anchor=panel=null;
  }
  closeHelp=close;
  function later(){
    clearTimeout(timer);timer=setTimeout(()=>{
      if(anchor&&(document.activeElement===anchor||panel.contains(document.activeElement)||anchor.matches(':hover')||panel.matches(':hover')))return;
      close();
    },140);
  }
  function show(node){
    clearTimeout(timer);
    if(anchor===node&&panel)return;
    close();anchor=node;panel=document.createElement('div');
    panel.className='help-popover';panel.id='feature-help';panel.setAttribute('popover','manual');
    const description=document.createElement('span');
    description.className='help-tooltip';description.id='feature-help-description';
    description.setAttribute('role','tooltip');
    description.textContent=node.dataset.help;
    const link=document.createElement('a');
    link.className='help-guide-link';link.textContent='↗';
    link.href='/guide.html#'+encodeURIComponent(node.dataset.guideTopic);
    link.target='_blank';link.rel='noopener';
    link.title='在新标签页查看'+node.getAttribute('aria-label');
    link.setAttribute('aria-label',link.title);
    panel.append(description,' ',link);
    (node.closest('dialog[open]')||document.body).append(panel);panel.showPopover();
    node.setAttribute('aria-describedby',description.id);node.setAttribute('aria-controls',panel.id);node.setAttribute('aria-expanded','true');
    const rect=node.getBoundingClientRect();
    shownAt=rect;
    panel.style.width=Math.min(320,window.innerWidth-24)+'px';
    const box=panel.getBoundingClientRect();
    panel.style.left=Math.max(12,Math.min(rect.left,window.innerWidth-box.width-12))+'px';
    const top=rect.bottom+8+box.height<=window.innerHeight-12?rect.bottom+8:rect.top-box.height-8;
    panel.style.top=Math.max(12,Math.min(top,window.innerHeight-box.height-12))+'px';
    panel.onpointerenter=()=>clearTimeout(timer);panel.onpointerleave=later;panel.onfocusout=later;
  }
  document.addEventListener('pointerover',event=>{const node=event.target.closest('.help-tip');if(node)show(node);},true);
  document.addEventListener('pointerout',event=>{if(event.target.closest('.help-tip'))later();},true);
  document.addEventListener('focusin',event=>{if(event.target.matches('.help-tip'))show(event.target);},true);
  document.addEventListener('focusout',event=>{if(event.target.matches('.help-tip'))later();},true);
  document.addEventListener('click',event=>{
    const node=event.target.closest('.help-tip');if(!node)return;
    event.preventDefault();event.stopPropagation();show(node);
  },true);
  document.addEventListener('pointerdown',event=>{
    if(anchor&&!anchor.contains(event.target)&&!panel?.contains(event.target))close();
  },true);
  document.addEventListener('keydown',event=>{
    if(!panel||event.isComposing)return;
    if(event.key==='Escape'){
      event.preventDefault();event.stopPropagation();
      if(panel.contains(document.activeElement))anchor.focus({preventScroll:true});
      close();
    }else if(event.key==='Tab'){
      if(event.target===anchor&&!event.shiftKey){
        event.preventDefault();panel.querySelector('a').focus({preventScroll:true});
      }else if(panel.contains(event.target)){
        // Resume the tab order at the question mark, including inside modal dialogs.
        anchor.focus({preventScroll:true});
        if(event.shiftKey)event.preventDefault();
        else close();
      }
    }
  },true);
  document.addEventListener('scroll',event=>{
    if(!panel||panel.contains(event.target))return;
    // A pending scroll event can arrive after the tip was opened at its final position.
    const rect=anchor.getBoundingClientRect();
    if(rect.top!==shownAt.top||rect.left!==shownAt.left)close();
  },true);
  window.addEventListener('resize',close);
  new MutationObserver(()=>{if(anchor&&(!anchor.isConnected||!anchor.getClientRects().length))close();}).observe(document.body,{childList:true,subtree:true});
}

// WebView can fire both resize events during one keyboard animation. Keep the
// same field (including the IME's composition and caret) throughout the change.
function followKeyboard(place) {
  const viewport = window.visualViewport;
  window.addEventListener("resize", place);
  viewport?.addEventListener("resize", place);
  viewport?.addEventListener("scroll", place);
  return () => {
    window.removeEventListener("resize", place);
    viewport?.removeEventListener("resize", place);
    viewport?.removeEventListener("scroll", place);
  };
}

function filterInput(input, update) {
  let composing = false;
  input.addEventListener("compositionstart", () => { composing = true; });
  input.addEventListener("compositionend", () => { composing = false; update(); });
  input.addEventListener("input", event => { if (!composing && !event.isComposing) update(); });
  return () => composing;
}

function phoneChoices(panel, close) {
  activePopup?.();
  document.body.append(panel);
  const place = () => {
    const viewport = window.visualViewport;
    const height = Math.min(window.innerHeight, viewport?.height ?? window.innerHeight);
    panel.style.maxHeight = Math.max(0, height - 12) + "px";
    panel.style.bottom = Math.max(0, window.innerHeight - height - (viewport?.offsetTop || 0)) + "px";
  };
  place();
  const stop = followKeyboard(place);
  panel.addEventListener("cancel", event => { event.preventDefault(); close(true); });
  panel.addEventListener("click", event => {
    if (event.target !== panel) return;
    const rect = panel.getBoundingClientRect();
    if (event.clientY < rect.top || event.clientX < rect.left || event.clientX > rect.right) close(true);
  });
  panel.showModal();
  activePopup = close;
  return () => {
    stop();
    panel.close();
    panel.remove();
    if (activePopup === close) activePopup = null;
  };
}

function popup(anchor, panel, close) {
  activePopup?.();
  const phone = onPhone();
  panel.setAttribute("popover", "manual");
  // A modal dialog makes content outside it inert, including popover inputs.
  (anchor.closest('dialog[open]')||document.body).append(panel);
  panel.showPopover();
  function place(){
    const rect=anchor.getBoundingClientRect(),width=Math.min(Math.max(rect.width,240),window.innerWidth-16);
    panel.style.width=`${width}px`;
    panel.style.left=`${Math.max(8,Math.min(rect.left,window.innerWidth-width-8))}px`;
    if (phone) {
      const top = window.visualViewport?.offsetTop || 0;
      const bottom = Math.min(window.innerHeight, top + (window.visualViewport?.height ?? window.innerHeight));
      const above = rect.top - top - 12, below = bottom - rect.bottom - 12;
      const down = below >= 160 || below >= above;
      panel.style.maxHeight = Math.max(0, Math.min(popupMaxHeight, down ? below : above)) + "px";
      panel.style.top = down ? Math.max(top + 8, rect.bottom + 4) + "px" : "";
      panel.style.bottom = down ? "" : Math.max(window.innerHeight - bottom + 8, window.innerHeight - rect.top + 4) + "px";
      return;
    }
    const below=window.innerHeight-rect.bottom-12;
    panel.style.maxHeight=`${Math.max(100,Math.min(popupMaxHeight,below>160?below:rect.top-12))}px`;
    panel.style.top=below>160?`${rect.bottom+4}px`:'';
    panel.style.bottom=below>160?'':`${window.innerHeight-rect.top+4}px`;
  }
  place();
  function outside(event) {
    if (!panel.contains(event.target) && !anchor.contains(event.target)) close(false);
  }
  document.addEventListener("pointerdown", outside, true);
  const moved = event => {
    if(event.type==='resize'){close(false);return;}
    if(panel.contains(event.target))return;
    const rect=anchor.getBoundingClientRect();
    if(!anchor.isConnected||!rect.width||rect.bottom<=0||rect.top>=window.innerHeight){close(false);return;}
    for(let parent=anchor.parentElement;parent&&parent!==document.body;parent=parent.parentElement){
      const style=getComputedStyle(parent);
      if(/auto|scroll|hidden|clip/.test(style.overflowY)){
        const clip=parent.getBoundingClientRect();
        if(rect.bottom<=clip.top||rect.top>=clip.bottom){close(false);return;}
      }
    }
    place();
  };
  document.addEventListener("scroll", moved, true);
  const stop = phone ? followKeyboard(place) : null;
  if (!phone) window.addEventListener("resize", moved);
  const dispose = () => {
    panel.hidePopover();
    panel.remove();
    document.removeEventListener("pointerdown", outside, true);
    document.removeEventListener("scroll", moved, true);
    stop?.();
    window.removeEventListener("resize", moved);
    if (activePopup === close) activePopup = null;
  };
  activePopup = close;
  return dispose;
}

function enhance(select) {
  if (instances.has(select)) return instances.get(select);
  const phone = onPhone(), optionHeight = phone ? 40 : 32;
  select.hidden = true;
  const host = document.createElement("span");
  host.className = "select-control";
  const trigger = document.createElement("button");
  trigger.type = "button";
  trigger.className = "select-trigger";
  trigger.setAttribute("role", "combobox");
  trigger.setAttribute("aria-haspopup", "listbox");
  trigger.setAttribute("aria-expanded", "false");
  const label = select.getAttribute("aria-label") || select.closest("label")?.firstChild.textContent.trim() || "选择";
  trigger.setAttribute("aria-label", label);
  const valueLabel = document.createElement("span");
  valueLabel.className = "select-value";
  const arrow = document.createElement("span");
  arrow.className = "select-arrow";
  arrow.setAttribute("aria-hidden", "true");
  trigger.append(valueLabel, arrow);
  host.append(trigger);
  select.after(host);
  let panel, list, scrollContent, dispose, optionAt, pending, composing;
  let active = 0, typed = "", typedAt = 0, optionCount = 0, renderedStart = -1;
  const listId = `select-options-${++serial}`;
  trigger.setAttribute("aria-controls", listId);
  function sync() {
    const selected = [...select.selectedOptions];
    valueLabel.textContent = select.multiple ? selected.map(o => o.text).join("、") || "未选择" : selected[0]?.text || "未选择";
    trigger.disabled = select.disabled;
    const categoryName = selected[0]?.dataset.categoryName;
    if (!select.multiple && categoryName !== undefined) {
      trigger.title = categoryName || "未分类";
      applyCategoryColor(trigger, categoryName, selected[0].dataset.categoryColor);
    } else if (trigger.classList.contains("category-colored")) {
      trigger.classList.remove("category-colored", "uncategorized");
      delete trigger.dataset.categoryName;
      trigger.removeAttribute("title");
      trigger.style.removeProperty("--category-bg");
      trigger.style.removeProperty("--category-ink");
    }
    if (panel) draw(panel.querySelector("input")?.value || "");
  }
  function close(focus = false) {
    if (!panel) return;
    dispose(); panel = list = scrollContent = optionAt = dispose = null;
    pending = composing = null;
    trigger.setAttribute("aria-expanded", "false");
    trigger.removeAttribute("aria-activedescendant");
    if (focus && trigger.isConnected) trigger.focus({preventScroll: true});
  }
  function draw(keyword = "", opening = false) {
    const source = optionSources.get(select);
    if (source) {
      const result = source(keyword, opening ? select.value : null);
      optionCount = result.count;
      optionAt = result.optionAt;
      if (opening) active = result.selectedIndex;
    } else {
      const matchTag = tagFilterFor(select);
      const query = matchTag ? foldTagQuery(keyword) : keyword.toLocaleLowerCase();
      let options = [...select.options].filter(o => !o.disabled);
      if (query) options = matchTag ? matchTag(options, query) :
        options.filter(o => o.text.toLocaleLowerCase().includes(query));
      optionCount = options.length;
      optionAt = index => options[index];
      if (opening) active = options.findIndex(option => option.selected);
    }
    if (scrollContent) {
      scrollContent.style.paddingTop = "";
      scrollContent.style.height = optionCount ? `${optionCount * optionHeight}px` : "";
      renderedStart = -1;
    } else {
      renderOptions(list, 0, optionCount);
    }
    active = Math.max(0, Math.min(active, optionCount - 1));
    highlight();
  }
  function renderOptions(container, start, end) {
    if (!optionCount) {container.textContent = "没有匹配项"; return;}
    const fragment = document.createDocumentFragment();
    for (let index = start; index < end; index++) {
      const option = optionAt(index);
      const item = document.createElement("div");
      item.id = `${listId}-${index}`;
      item.className = "select-option";
      item.setAttribute("role", "option");
      const selected = pending ? pending.has(option.value) : optionSources.has(select) ? option.value === select.value : option.selected;
      item.setAttribute("aria-selected", String(selected));
      item.textContent = `${select.multiple ? selected ? "☑ " : "☐ " : ""}${option.text}`;
      if(option.dataset.categoryName!==undefined)applyCategoryColor(item,option.dataset.categoryName,option.dataset.categoryColor);
      if (scrollContent) {
        item.title = option.title || option.text;
        if(option.title)item.setAttribute("aria-description",option.title);
        item.setAttribute("aria-posinset", index + 1);
        item.setAttribute("aria-setsize", optionCount);
      }
      item.addEventListener("pointerdown", event => event.preventDefault());
      item.addEventListener("click", () => choose(index));
      fragment.append(item);
    }
    container.replaceChildren(fragment);
  }
  function renderScrolledOptions() {
    // The content retains the full scroll height while only nearby options need elements.
    const buffer = 4;
    const start = Math.max(0, Math.floor(list.scrollTop / optionHeight) - buffer);
    if (start === renderedStart) return;
    renderedStart = start;
    scrollContent.style.paddingTop = `${start * optionHeight}px`;
    const windowSize = Math.ceil(popupMaxHeight / optionHeight) + 1 + 2 * buffer;
    renderOptions(scrollContent, start, Math.min(optionCount, start + windowSize));
  }
  function highlight(reveal = true) {
    if (!panel) return;
    if (scrollContent) {
      if (reveal && optionCount) {
        const top = active * optionHeight;
        const bottom = top + optionHeight;
        if (top < list.scrollTop) list.scrollTop = top;
        else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight;
      }
      renderScrolledOptions();
    }
    list.querySelector(".focused")?.classList.remove("focused");
    const item = document.getElementById(`${listId}-${active}`);
    if (item) {
      item.classList.add("focused");
      trigger.setAttribute("aria-activedescendant", item.id);
      panel.querySelector("input")?.setAttribute("aria-activedescendant", item.id);
      if (reveal && !scrollContent) item.scrollIntoView({block:"nearest"});
    } else {
      trigger.removeAttribute("aria-activedescendant");
      panel.querySelector("input")?.removeAttribute("aria-activedescendant");
    }
  }
  function choose(index) {
    if (index < 0 || index >= optionCount) return;
    const option = optionAt(index);
    if (select.multiple) {
      active = index;
      if (pending) {
        if (pending.has(option.value)) pending.delete(option.value);
        else pending.add(option.value);
        panel.querySelector(".choices-apply").textContent = `完成 (${pending.size})`;
        draw(panel.querySelector("input").value);
        return;
      }
      option.selected = !option.selected;
    }
    else {
      if (optionSources.has(select)) select.replaceChildren(option);
      select.value = option.value;
      close(true);
    }
    sync();
    select.dispatchEvent(new Event("change", {bubbles:true}));
  }
  function open() {
    if (panel) return;
    const scrollable = optionSources.has(select) || select.options.length > 100;
    panel = document.createElement(phone ? "dialog" : "div");
    panel.className = "select-popup";
    if (phone) {
      panel.setAttribute("aria-label", label);
      const head = document.createElement("div");
      head.className = "choices-head";
      head.innerHTML = '<strong></strong><button type="button" autofocus aria-label="关闭选择列表">×</button>';
      head.firstChild.textContent = label;
      head.lastChild.onclick = () => close(true);
      // Changing a filter navigates the library. Apply the whole selection once.
      if (select.multiple) {
        pending = new Set([...select.selectedOptions].map(option => option.value));
        const apply = document.createElement("button");
        apply.className = "choices-apply";
        apply.type = "button";
        apply.textContent = `完成 (${pending.size})`;
        apply.onclick = () => {
          for (const option of select.options) option.selected = pending.has(option.value);
          close(true);
          select.dispatchEvent(new Event("change", {bubbles:true}));
        };
        head.append(apply);
      }
      panel.append(head);
    }
    const tagSearch = tagFilterFor(select);
    if (scrollable || select.options.length > 8 || select.multiple || tagSearch) {
      const search = document.createElement("input");
      search.type = "search";
      search.autocomplete = "off";
      search.placeholder = select.dataset.searchPlaceholder || (tagSearch ? "名称、拼音或首字母" : "输入查找");
      search.setAttribute("aria-label", select.dataset.searchPlaceholder || `查找${label}`);
      search.setAttribute("role", "combobox");
      search.setAttribute("aria-expanded", "true");
      search.setAttribute("aria-controls", listId);
      composing = filterInput(search, () => {
        if (!panel?.contains(search)) return;
        active = 0;
        if (scrollContent) list.scrollTop = 0;
        draw(search.value);
      });
      panel.append(search);
    }
    list = document.createElement("div");
    list.id = listId;
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", label);
    if (select.multiple) list.setAttribute("aria-multiselectable", "true");
    panel.append(list);
    if (scrollable) {
      panel.classList.add("select-scroll-popup");
      panel.style.setProperty("--select-option-height", `${optionHeight}px`);
      scrollContent = document.createElement("div");
      scrollContent.setAttribute("role", "presentation");
      list.append(scrollContent);
      list.addEventListener("scroll", () => highlight(false));
    }
    panel.addEventListener("keydown", keydown);
    dispose = phone ? phoneChoices(panel, close) : popup(trigger, panel, close);
    trigger.setAttribute("aria-expanded", "true");
    draw("", true);
    if (!phone) panel.querySelector("input")?.focus();
  }
  function keydown(event) {
    if(event.isComposing||event.keyCode===229||composing?.())return;
    if (phone && panel && (event.key === "Tab" || (event.target.matches("button") && event.key === "Enter"))) return;
    if (scrollContent && ["PageUp","PageDown"].includes(event.key)) {
      event.preventDefault();
      const step = Math.max(1, Math.floor(list.clientHeight / optionHeight));
      active = Math.max(0, Math.min(optionCount - 1, active + (event.key === "PageDown" ? step : -step)));
      highlight();
      return;
    }
    if (event.key === "Escape" && panel) {event.preventDefault(); event.stopPropagation(); close(true); return;}
    if (event.key === "Tab") {close(); return;}
    if (["ArrowDown", "ArrowUp", "Home", "End", "Enter"].includes(event.key) || (event.key === " " && event.target === trigger)) {
      event.preventDefault(); event.stopPropagation();
      if (!panel) {open(); return;}
      if (event.key === "Enter" || event.key === " ") {choose(active); return;}
      active = event.key === "Home" ? 0 : event.key === "End" ? Math.max(0, optionCount - 1) : Math.max(0, Math.min(optionCount - 1, active + (event.key === "ArrowDown" ? 1 : -1)));
      highlight();
    } else if (event.key.length === 1 && event.target === trigger && !event.ctrlKey && !event.metaKey) {
      if (optionSources.has(select) || tagFilterFor(select)) {
        event.preventDefault();
        open();
        const search = panel.querySelector("input");
        search.value = event.key;
        search.dispatchEvent(new Event("input"));
        return;
      }
      if (Date.now() - typedAt > 700) typed = "";
      typed += event.key.toLocaleLowerCase(); typedAt = Date.now();
      open();
      active = 0;
      for (let index = 0; index < optionCount; index++) {
        if (!optionAt(index).text.toLocaleLowerCase().startsWith(typed)) continue;
        active = index;
        break;
      }
      highlight();
    }
  }
  trigger.onclick = () => panel ? close() : open();
  trigger.addEventListener("keydown", keydown);
  select.addEventListener("change", sync);
  new MutationObserver(sync).observe(select, {childList:true, subtree:true, attributes:true});
  const instance = {sync, close}; instances.set(select, instance); sync();
  return instance;
}

export function enhanceControls(root = document) {
  for (const select of root.querySelectorAll("select")) enhance(select).sync();
}

// The source returns {count, optionAt, selectedIndex} for the search results.
// selectedKey is supplied on open. Only the chosen option stays in the form.
export function setOptionSource(select, source) {
  optionSources.set(select, source);
}

export function closeControls() {activePopup?.();closeHelp?.();}

export function observeControls() {
  enhanceControls();
  new MutationObserver(records => {
    for (const record of records) for (const node of record.addedNodes) {
      if (node.nodeType !== Node.ELEMENT_NODE) continue;
      if (node.matches("select")) enhance(node);
      enhanceControls(node);
    }
  }).observe(document.body, {childList:true, subtree:true});
}

export function categoryInput(input, categories) {
  const available = () => typeof categories === "function" ? categories() : categories;
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  const listId = `category-options-${++serial}`;
  input.setAttribute("aria-controls", listId);
  input.autocomplete = "off";
  let panel, dispose, choices = [], active = 0;
  function close() {
    if (!panel) return;
    dispose(); panel = null; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant");
  }
  function choose(index) {
    if (choices[index] === undefined) return;
    input.value = choices[index]; close();
    input.dispatchEvent(new Event("input", {bubbles:true}));
    close();
  }
  function draw() {
    close(); active = 0;
    const keyword = input.value.trim(), query = foldTagQuery(keyword);
    const current = available();
    choices = current.filter(c => tagNameRank(c.name, query)).slice(0, 50).map(c => c.name);
    if (keyword && !current.some(c => c.name === keyword)) choices.push(keyword);
    if (!choices.length) return;
    panel = document.createElement("div"); panel.id = listId; panel.className = "select-popup category-popup";
    panel.setAttribute("role", "listbox"); panel.setAttribute("aria-label", "所属分类建议");
    for (const [index, value] of choices.entries()) {
      const item = document.createElement("div"); item.id = `${listId}-${index}`; item.className = "select-option";
      item.setAttribute("role", "option"); item.textContent = current.some(c => c.name === value) ? value : `新建分类：${value}`;
      applyCategoryColor(item,value,current.find(c=>c.name===value)?.color);
      item.onpointerdown = e => e.preventDefault(); item.onclick = () => choose(index); panel.append(item);
    }
    dispose = popup(input, panel, close); input.setAttribute("aria-expanded", "true"); highlight();
  }
  function highlight() {
    for (const [index, item] of [...panel.children].entries()) {
      item.classList.toggle("focused", index === active); item.setAttribute("aria-selected", String(index === active));
    }
    if (panel.children[active]) input.setAttribute("aria-activedescendant", panel.children[active].id);
  }
  const composing = filterInput(input, draw);
  input.addEventListener("focus", draw);
  if (onPhone()) input.addEventListener("click", () => { if (!panel && !composing()) draw(); });
  input.addEventListener("blur", () => setTimeout(() => {if (document.activeElement!==input && !panel?.contains(document.activeElement)) close();}, 0));
  input.addEventListener("keydown", event => {
    if(event.isComposing||event.keyCode===229||composing())return;
    if (event.key === "Escape") {event.stopPropagation(); close();}
    if (event.key === "Tab") close();
    if (["ArrowDown", "ArrowUp"].includes(event.key)) {event.preventDefault(); if (!panel) draw(); else {active = Math.max(0, Math.min(choices.length - 1, active + (event.key === "ArrowDown" ? 1 : -1))); highlight();}}
    if (event.key === "Enter" && panel) {event.preventDefault(); choose(active);}
  });
  return {close};
}
