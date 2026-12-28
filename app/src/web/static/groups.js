import {askConfirmation} from '/dialog.js';
import {animationAttributes, observeVisibleAnimations} from '/playback.js';
import {bindDetailDismiss, pagination} from '/controls.js';

export function createGroupBrowser({reading,api, esc, title, size, icon, hint, openMember, editInfo, close, changed, fail, share}) {
  const dialog = document.createElement("dialog");
  dialog.id = "group-browser";
  dialog.className = "group-browser";
  dialog.setAttribute("aria-label", "组浏览");
  document.body.append(dialog);
  let stopAnimations;
  const defaultZoom = {vertical: .8, double: 1};
  let zoomByMode = {...defaultZoom};
  let row = null, mode = "vertical", offset = 0, revision = 0;
  const names = {image: "图片", animation: "动图", video: "视频", audio: "音频", other: "文件"};
  const step = () => mode === "double" ? 2 : mode === "vertical" ? 12 : 60;
  let evenPageOnLeft = false;
  const leadingCover = () => mode === "double" && evenPageOnLeft && offset === 0;
  const pageSize = () => leadingCover() ? 1 : step();
  const button = (label, action, extra = "") => `<button type="button" class="button" data-group-action="${action}" ${extra}>${label}</button>`;

  function toolbar() {
    const summary = row.group;
    const send = share && row.member_count ? button("分享整组 ZIP", "share") : "";
    return `<header class="group-toolbar"><strong>${esc(title(row))}</strong><span class="muted">${summary.member_count} 项 · ${size(summary.total_size)}</span><span class="toolbar-spacer"></span>${send}${row.member_count?button("保存接续位置","checkpoint")+hint("保存接续位置","sharedReading","记住当前可见成员。已配对设备可在漫游首页继续。"):""}${button("组信息", "info")}${button("关闭组", "close")}</header>
      <div class="group-toolbar group-modes" role="group" aria-label="组浏览方式">${[["vertical", "下拉阅读"], ["double", "双页阅读"], ["list", "成员列表"]].map(([value, label]) => `<button type="button" class="button ${mode === value ? "primary" : ""}" data-group-mode="${value}" ${value !== "list" && !summary.can_read ? 'disabled title="阅读模式支持由图片、动图组成的组"' : ""}>${label}</button>`).join("")}<span class="toolbar-spacer"></span>${mode !== "list" ? `${button("－", "zoom-out", 'aria-label="缩小"')}<output id="reader-zoom">${Math.round(zoomByMode[mode] * 100)}%</output>${button("＋", "zoom-in", 'aria-label="放大"')}${button("适合宽度", "zoom-reset")}` : ""}</div>`;
  }

  async function render(preserveScroll = false) {
    if (!row) return;
    const request = ++revision;
    const scrollTop = dialog.querySelector(".group-content")?.scrollTop || 0;
    const data = await api(`/api/members?id=${row.id}&offset=${offset}&limit=${pageSize()}`);
    if (request !== revision || !dialog.open) return;
    if (offset && !data.items.length) {
      const first = mode === "double" && evenPageOnLeft ? 1 : 0;
      offset = Math.max(0, first + Math.floor((data.total - 1 - first) / step()) * step());
      return render();
    }
    let content;
    if (mode === "list") {
      content = `<div class="table-scroll"><table class="data-table group-table"><thead><tr><th>序号</th><th>媒体</th><th>类型</th><th>大小</th><th>发布者</th><th class="table-actions">排序 / 移出</th></tr></thead><tbody>${data.items.map((item, i) => `<tr><td class="number">${offset + i + 1}</td><td><button type="button" class="group-member-link" data-group-member="${item.id}" aria-label="查看第 ${offset + i + 1} 项${title(item) ? "：" + esc(title(item)) : ""}"><span class="member-thumb">${icon(item.media_type)}<img src="/thumb/${item.id}" alt="" loading="lazy"></span><span>${esc(title(item))}${item.missing ? '<small class="danger-text">文件待检索</small>' : ""}</span></button></td><td>${names[item.media_type] || "文件"}</td><td class="number">${size(item.file_size)}</td><td>${esc(item.authors.map(a => a.name).join("、") || "—")}</td><td class="table-actions">${button(
        "↑",
        "move",
        `data-id="${item.id}" data-direction="-1" aria-label="上移 ${esc(title(item))}" ${offset + i === 0 ? "disabled" : ""}`
      )}${button(
        "↓",
        "move",
        `data-id="${item.id}" data-direction="1" aria-label="下移 ${esc(title(item))}" ${offset + i === data.total - 1 ? "disabled" : ""}`
      )}${button("移出", "remove", `data-id="${item.id}"`)}</td></tr>`).join("") || '<tr><td colspan="6" class="table-empty">组内暂无成员</td></tr>'}</tbody></table></div>`;
    } else {
      content = `<div class="reader-pages ${mode === "double" ? "double-pages" : "vertical-pages"} ${leadingCover() ? "leading-cover" : ""}">${data.items.map((item, i) => `<figure class="reader-page"><button type="button" data-group-member="${item.id}" ${animationAttributes(item)} aria-label="查看第 ${offset + i + 1} 页${title(item) ? "：" + esc(title(item)) : ""}">${item.missing ? '<span class="reader-missing">文件待检索</span>' : `<img src="/${item.media_type === 'animation' ? 'thumb' : 'preview'}/${item.id}" alt="${esc(title(item))}" loading="lazy" decoding="async">`}</button><figcaption>第 ${offset + i + 1} 页${title(item) ? " · " + esc(title(item)) : ""}</figcaption></figure>`).join("")}</div>`;
    }
    const pageButtons = mode === "list"
      ? pagination(Math.floor(offset / step()), Math.ceil(data.total / step()), 'data-group-action="page"', '组成员')
      : `${button(mode === "double" ? "上一双页" : "上 12 页", "prev", `data-page-step="-1" ${offset ? "" : "disabled"}`)}
         <span>${data.total ? `${offset + 1}–${offset + data.items.length} / ${data.total}` : "0 项"}</span>
         ${button(mode === "double" ? "下一双页" : "下 12 页", "next", `data-page-step="1" ${offset + pageSize() >= data.total ? "disabled" : ""}`)}`;
    stopAnimations?.();
    dialog.innerHTML = `${toolbar()}<section class="group-content ${mode !== "list" ? "reading-content" : ""}" ${mode !== "list" ? 'tabindex="-1"' : ""}>${content}</section><footer class="group-toolbar reader-pagination">${pageButtons}<span class="toolbar-spacer"></span><label>跳至${mode === "list" ? "成员" : "页码"} <input id="reader-page" type="number" min="1" max="${Math.max(1, data.total)}" value="${Math.min(offset + 1, data.total) || 1}" aria-label="跳转到页码"></label>${button("跳转", "jump")}${mode === "double" ? hint("双页跳转", "spread", "输入的页码会放在左侧，后一页放在右侧。此后每次翻两页并沿用这组配对；例如跳到第 2 页后，会依次看到 2–3、4–5 页。") : ""}</footer>`;
    stopAnimations = observeVisibleAnimations(dialog);
    applyZoom();
    dialog.querySelector(".reading-content")?.focus({preventScroll: true});
    if (preserveScroll) dialog.querySelector(".group-content").scrollTop = scrollTop;
    const area=dialog.querySelector('.group-content');
    area.onscroll=()=>remember(false);
    remember(false);
  }

  function remember(manual){
    const area=dialog.querySelector('.group-content');
    if(!area||!dialog.open)return;
    const top=area.getBoundingClientRect().top+8;
    const item=[...area.querySelectorAll('[data-group-member]')].find(n=>n.getBoundingClientRect().bottom>top);
    if(!item)return;
    const data={id:row.id,member:Number(item.dataset.groupMember),mode};
    if(manual)reading.publish(data);
    else reading.remember(data);
  }

  function applyZoom() {
    const pages = dialog.querySelector(".reader-pages");
    if (pages) {
      pages.style.width = `${zoomByMode[mode] * 100}%`;
      pages.style.setProperty("--reader-scale", zoomByMode[mode]);
    }
    const output = dialog.querySelector("#reader-zoom");
    if (output) output.textContent = `${Math.round(zoomByMode[mode] * 100)}%`;
  }

  function setZoom(value) {
    zoomByMode[mode] = Math.max(.5, Math.min(3, value));
    applyZoom();
  }

  dialog.addEventListener("click", event => {
    const node = event.target.closest("button");
    if (!node) return;
    event.stopPropagation();
    (async () => {
      if (node.dataset.groupMember) {
        openMember(Number(node.dataset.groupMember));
        return;
      }
      if (node.dataset.groupMode) {
        if (mode === node.dataset.groupMode) return;
        mode = node.dataset.groupMode;
        if (mode === "double") evenPageOnLeft = offset % 2 === 1;
        else offset = Math.floor(offset / step()) * step();
        await render();
        return;
      }
      switch (node.dataset.groupAction) {
        case "checkpoint":
          remember(true);
          break;
        case "share":
          await share(row);
          break;
        case "close":
          close();
          break;
        case "info":
          editInfo(row.id);
          break;
        case "page":
          offset = Number(node.dataset.page) * step();
          await render();
          break;
        case "prev":
          offset = Math.max(0, offset - step());
          await render();
          break;
        case "next":
          offset += pageSize();
          await render();
          break;
        case "jump": {
          const target = Math.trunc(dialog.querySelector("#reader-page").valueAsNumber) || 1;
          offset = Math.max(1, Math.min(row.group.member_count, target)) - 1;
          if (mode === "double") evenPageOnLeft = offset % 2 === 1;
          else offset = Math.floor(offset / step()) * step();
          await render();
          break;
        }
        case "zoom-in":
          setZoom(zoomByMode[mode] + .1);
          break;
        case "zoom-out":
          setZoom(zoomByMode[mode] - .1);
          break;
        case "zoom-reset":
          setZoom(1);
          break;
        case "move":
        case "remove":
          if (node.dataset.groupAction === "remove" && !await askConfirmation("将此成员移出组？文件及标签会保留。")) return;
          await api("/api/group/member", {
            id: row.id, member_id: Number(node.dataset.id),
            direction: Number(node.dataset.direction) || 0,
            remove: node.dataset.groupAction === "remove"
          });
          row = await api("/api/detail?id=" + row.id);
          if (!row.group.can_read) mode = "list";
          await render(true);
          await changed();
          break;
      }
    })().catch(fail);
  });
  bindDetailDismiss(dialog, close);
  dialog.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.target.id === "reader-page" && event.key === "Enter") {
      event.preventDefault();
      dialog.querySelector('[data-group-action=jump]').click();
      return;
    }
    if (["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName) || event.target.isContentEditable || mode === "list") return;
    const up = event.key === "ArrowUp", down = event.key === "ArrowDown";
    if (!up && !down) return;
    event.preventDefault();
    if (mode === "vertical") {
      const pane = dialog.querySelector(".reading-content");
      if (pane) pane.scrollTop += (down ? 1 : -1) * Math.ceil(pane.clientHeight / 8);
      return;
    }
    const action = up ? "prev" : "next";
    dialog.querySelector(`[data-group-action=${action}]:not(:disabled)`)?.click();
  });
  dialog.addEventListener("wheel", event => {
    if (event.ctrlKey && mode !== "list") {
      event.preventDefault();
      setZoom(zoomByMode[mode] + (event.deltaY < 0 ? .1 : -.1));
    }
  }, {passive: false});
  return {
    async open(next, {resume = false,point=null} = {}) {
      const continuing = row?.id === next.id && (dialog.open || resume);
      if (!continuing) {
        mode = "vertical";
        offset = 0;
        zoomByMode = {...defaultZoom};
        evenPageOnLeft = false;
      }
      if(point?.member){
        mode=point.mode;offset=point.offset;
        evenPageOnLeft=mode==='double'&&offset%2===1;
      }
      row = next;
      if (!row.group.can_read) mode = "list";
      if (!dialog.open) dialog.showModal();
      await render(continuing);
    },
    close() {
      revision++;
      stopAnimations?.();
      stopAnimations = null;
      dialog.close();
    },
    get visibleMemberIds() {
      return [...dialog.querySelectorAll('[data-group-member]')].map(node => Number(node.dataset.groupMember));
    },
    get id() {return dialog.open ? row?.id : null;}
  };
}
