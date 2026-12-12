import {linkList} from "/links.js";
import {pagination} from "/controls.js";
// Creator-oriented work browsing, kept separate from taxonomy management.

export function createAuthorBrowser({host, api, esc, title, size, icon, navigate, back, open, edit, remove, add, loaded, fail}) {
  let revision = 0, searchTimer, lastAuthor = null, lastPositionKey = '';
  const works = new Map();
  const positions = new Map();
  const resizeObserver = new ResizeObserver(entries => entries.forEach(entry => updateArrows(entry.target)));
  const heart = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.6a5.5 5.5 0 0 0 0-7.8Z"/></svg>';
  const chevron = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 4l8 8-8 8"/></svg>';
  const b = (label, action, extra = "") => `<button type="button" class="button" data-creator-action="${action}" ${extra}>${label}</button>`;

  function workCard(row) {
    const group = row.group;
    const accessibleName = esc(title(row) || `作品 ${row.id}`);
    const first = group?.can_read ? group.previews[0] : null;
    const source = first ? `/preview/${first}` : ["image", "animation", "video"].includes(row.media_type) ? `/preview/${row.id}` : `/thumb/${row.id}`;
    return `<article class="creator-work" data-work-id="${row.id}">
      <button type="button" class="creator-work-image" data-creator-work="${row.id}" aria-label="打开 ${accessibleName}">
        <span class="creator-work-placeholder">${icon(row.media_type)}</span>
        ${!row.missing ? `<img src="${source}" alt="" loading="lazy" decoding="async">` : '<span class="creator-missing">文件待检索</span>'}
        ${group ? `<span class="creator-page-count">${group.member_count ? "1/" + group.member_count : "空组"}</span>` : ""}
        ${["animation", "video", "audio"].includes(row.media_type) ? `<span class="creator-kind">${icon(row.media_type)}</span>` : ""}
      </button>
      <div class="creator-work-caption"><div><button type="button" class="creator-work-title" aria-label="查看${accessibleName}" data-creator-work="${row.id}">${esc(title(row))}</button><p>${group ? `${group.member_count} 项 · ` : ""}${size(group ? group.total_size : row.file_size)}</p></div><button type="button" class="creator-favorite ${row.favorite ? "on" : ""}" data-creator-favorite="${row.id}" aria-label="${row.favorite ? "取消收藏" : "收藏"} ${accessibleName}" aria-pressed="${!!row.favorite}">${heart}</button></div>
    </article>`;
  }

  async function render({spec, page}) {
    const request = ++revision;
    const emptyOnly = !spec.author_id && spec.empty_only === true;
    const positionKey = JSON.stringify([spec.author_id || null, spec.keyword || '', emptyOnly, page]);
    for (const rail of host.querySelectorAll(".creator-rail"))
      positions.set(lastPositionKey + '|' + rail.dataset.creatorRail, rail.scrollLeft);
    while (positions.size > 128) positions.delete(positions.keys().next().value);
    const aid = spec.author_id || null;
    if (aid !== lastAuthor) clearTimeout(searchTimer);
    const query = new URLSearchParams({keyword: spec.keyword || "", offset: page * 6, work_offset: page * 12});
    if (aid) query.set("author_id", aid);
    if (emptyOnly) query.set("empty_only", "1");
    const data = await api("/api/author-feed?" + query);
    if (request !== revision || document.body.dataset.page !== "authors") return;
    lastPositionKey = positionKey;
    const totalPages = Math.ceil((aid ? data.items[0].work_total : data.total) / (aid ? 12 : 6));
    if (page >= totalPages && page > 0) {
      navigate(spec, Math.max(0, totalPages - 1));
      return;
    }
    if (!host.querySelector(".creator-browser") || aid !== lastAuthor) {
      const filter = aid ? '' : '<label class="creator-empty-filter"><input type="checkbox" id="creator-empty-only">只显示没有作品的发布者</label>';
      host.innerHTML = `<div class="creator-browser"><div class="creator-controls"><input id="creator-search" type="search" autocomplete="off">${filter}<span class="toolbar-spacer"></span><div id="creator-actions"></div></div><div id="creator-feed"></div><div id="creator-pagination" class="pagination"></div></div>`;
    }
    lastAuthor = aid;
    host.querySelector('.creator-browser').classList.toggle('creator-directory', !aid);
    const input = host.querySelector("#creator-search");
    const filter = host.querySelector("#creator-empty-only");

    function applySearch() {
      clearTimeout(searchTimer);
      const next = {...spec, keyword: input.value.trim()};
      if (filter?.checked) next.empty_only = true;
      else delete next.empty_only;
      navigate(next, 0);
    }

    input.oninput = event => {
      clearTimeout(searchTimer);
      if (!event.isComposing) searchTimer = setTimeout(applySearch, 300);
    };
    if (filter) {
      filter.checked = emptyOnly;
      filter.onchange = applySearch;
    }
    const inputWasFocused = document.activeElement === input;
    const start = input.selectionStart, end = input.selectionEnd;
    if (input.value !== (spec.keyword || "")) input.value = spec.keyword || "";
    input.placeholder = aid ? "搜索该发布者的作品" : "查找发布者";
    input.setAttribute("aria-label", aid ? "搜索发布者作品" : "查找发布者");
    host.querySelector("#creator-actions").innerHTML = b("← 返回", "back", 'aria-label="返回上一页"') + (aid ? b("全部发布者", "all") : "") + b("新建发布者", "new");
    works.clear();
    for (const author of data.items)
      for (const row of author.works) works.set(row.id, row);
    loaded([...works.values()]);
    resizeObserver.disconnect();
    host.querySelector("#creator-feed").innerHTML = data.items.map(author => `<section class="creator-section" aria-label="${esc(author.name)}的作品">
      <header class="creator-heading">
        <button type="button" class="creator-identity" data-creator-profile="${author.id}"><span class="creator-avatar">${author.has_avatar ? `<img src="/author-avatar/${author.id}" alt="" loading="lazy">` : author.cover_id ? `<img src="/thumb/${author.cover_id}" alt="" loading="lazy">` : esc(author.name[0])}</span><span>${esc(author.name)}</span></button>
        ${author.has_no_works
        ? `<button type="button" class="button creator-delete" data-creator-delete="${author.id}" data-name="${esc(author.name)}" aria-label="删除发布者 ${esc(author.name)}">删除发布者</button>`
        : `<span class="muted">${author.work_total} 份作品</span>`}
        <span class="toolbar-spacer"></span>
        ${!aid ? b("查看全部", "profile", `data-id="${author.id}"`) : ""}
        <button type="button" class="icon-button creator-edit" data-creator-edit="${author.id}" aria-label="编辑发布者 ${esc(author.name)}" title="编辑发布者资料">···</button>
      </header>
      ${aid && (author.introduction || author.platforms.length || author.links?.length) ? `<div class="creator-profile"><p>${esc(author.introduction)}</p>${author.platforms.map(p => `<span class="tag-chip">${esc(p.name)}</span>`).join("")}${linkList(author.links, esc)}</div>` : ""}
      ${author.works.length ? `<div class="creator-viewport" data-page-local><div class="creator-rail" data-creator-rail="${author.id}" tabindex="0" aria-label="${esc(author.name)}的横向作品列表">${author.works.map(workCard).join("")}</div><span class="creator-edge" aria-hidden="true"></span><button type="button" class="creator-scroll previous" data-creator-scroll="${author.id}" data-direction="-1" data-page-step="-1" aria-label="${esc(author.name)}的上一作品">${chevron}</button><button type="button" class="creator-scroll next" data-creator-scroll="${author.id}" data-direction="1" data-page-step="1" aria-label="${esc(author.name)}的下一作品">${chevron}</button></div>` : '<p class="creator-empty">暂无作品</p>'}
    </section>`).join("") || '<div class="empty-state"><h2>没有匹配的发布者</h2></div>';
    host.querySelector("#creator-pagination").innerHTML = pagination(page, totalPages, 'data-creator-action="page"', aid ? '发布者作品' : '发布者目录');
    for (const card of host.querySelectorAll(".creator-work")) {
      const row = works.get(Number(card.dataset.workId));
      const width = row.group?.preview_width || row.width;
      const height = row.group?.preview_height || row.height;
      const ratio = width > 0 && height > 0 ? width / height : .8;
      card.style.setProperty("--work-ratio", Math.max(.4, Math.min(2.2, ratio)));
    }
    for (const rail of host.querySelectorAll(".creator-rail")) {
      const previous = positions.get(positionKey + '|' + rail.dataset.creatorRail) || 0;
      rail.scrollLeft = previous;
      rail.addEventListener("scroll", () => updateArrows(rail), {passive: true});
      resizeObserver.observe(rail);
      updateArrows(rail);
    }
    if (inputWasFocused) {
      input.focus({preventScroll: true});
      input.setSelectionRange(start, end);
    }
  }

  function updateArrows(rail) {
    if (!rail.isConnected) return;
    const viewport = rail.parentElement;
    viewport.querySelector(".previous").disabled = rail.scrollLeft < 2;
    const atEnd = rail.scrollLeft + rail.clientWidth >= rail.scrollWidth - 2;
    viewport.querySelector(".next").disabled = atEnd;
    viewport.querySelector(".creator-edge").hidden = atEnd;
  }

  function scroll(rail, direction) {
    const card = rail.querySelector(".creator-work");
    rail.scrollBy({
      left: direction * ((card?.getBoundingClientRect().width || rail.clientWidth) + 16),
      behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth"
    });
  }

  host.addEventListener("click", event => {
    const node = event.target.closest("button");
    if (!node || !node.closest(".creator-browser")) return;
    event.stopPropagation();
    (async () => {
      if (node.dataset.creatorWork) {
        open(Number(node.dataset.creatorWork));
        return;
      }
      if (node.dataset.creatorProfile) {
        navigate({author_id: Number(node.dataset.creatorProfile)});
        return;
      }
      if (node.dataset.creatorEdit) {
        await edit(Number(node.dataset.creatorEdit));
        return;
      }
      if (node.dataset.creatorDelete) {
        remove(Number(node.dataset.creatorDelete), node.dataset.name);
        return;
      }
      if (node.dataset.creatorScroll) {
        scroll(host.querySelector(`[data-creator-rail="${Number(node.dataset.creatorScroll)}"]`), Number(node.dataset.direction));
        return;
      }
      if (node.dataset.creatorFavorite) {
        const row = works.get(Number(node.dataset.creatorFavorite));
        if (!row || node.disabled) return;
        node.disabled = true;
        try {
          await api("/api/annotations", {ids: [row.id], favorite: !row.favorite});
          row.favorite = !row.favorite;
          for (const item of host.querySelectorAll(`[data-creator-favorite="${row.id}"]`)) {
            item.classList.toggle("on", row.favorite);
            item.setAttribute("aria-pressed", String(row.favorite));
            item.setAttribute("aria-label", `${row.favorite ? "取消收藏" : "收藏"} ${title(row) || `作品 ${row.id}`}`);
          }
        } finally {node.disabled = false;}
        return;
      }
      switch (node.dataset.creatorAction) {
        case "back":
          back();
          break;
        case "all":
          navigate({});
          break;
        case "new":
          await add();
          break;
        case "profile":
          navigate({author_id: Number(node.dataset.id)});
          break;
        case "page": {
          const params = new URLSearchParams(location.hash.split("?")[1]);
          navigate(JSON.parse(params.get("spec") || "{}"), Number(node.dataset.page));
          break;
        }
      }
    })().catch(fail);
  });
  return {
    render, hide() {
      revision++;
      clearTimeout(searchTimer);
      resizeObserver.disconnect();
    }
  };
}
