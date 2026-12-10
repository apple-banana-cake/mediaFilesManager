(() => {
  'use strict';
  const chapters = window.guideChapters;
  const page = document.querySelector('#guide-page');
  const query = document.querySelector('#guide-query');
  const chaptersById = new Map(chapters.map(chapter => [chapter.id, chapter]));
  const entries = new Map();
  for (const chapter of chapters) {
    for (const recipe of chapter.recipes) entries.set(recipe.id, {chapter, recipe});
  }

  function syncTheme() {
    let theme;
    try { theme = localStorage.getItem('mfm-theme'); } catch {}
    document.body.classList.toggle('dark', theme ? theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches);
  }
  syncTheme();
  window.addEventListener('storage', syncTheme);
  document.querySelector('#open-library').hidden = location.protocol === 'file:';

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function link(id, title, className) {
    const node = el('a', title, className);
    node.href = '#' + encodeURIComponent(id);
    return node;
  }
  function heading(title) {
    const h1 = el('h1', title);
    h1.tabIndex = -1;
    return h1;
  }
  function intro(title, description) {
    const header = el('header', '', 'guide-intro');
    header.append(heading(title), el('p', description));
    return header;
  }
  function trail(chapter) {
    const nav = el('nav', '', 'guide-breadcrumb');
    nav.setAttribute('aria-label', '当前位置');
    nav.append(link('home', '手册首页'));
    if (chapter) nav.append(el('span', '›'), link(chapter.id, chapter.title));
    return nav;
  }
  function recipeList(recipes) {
    const list = el('ul', '', 'recipe-list');
    for (const recipe of recipes) {
      const item = el('li');
      const a = link(recipe.id, '');
      a.append(el('span', recipe.title), el('small', recipe.summary));
      item.append(a);
      list.append(item);
    }
    return list;
  }
  const outline = document.querySelector('#guide-outline');
  const compact = matchMedia('(max-width: 740px)');
  outline.open = !compact.matches;
  compact.addEventListener('change', () => { outline.open = !compact.matches; });

  function updateContents(activeChapter, id) {
    const list = document.querySelector('#guide-sections');
    list.replaceChildren();
    for (const chapter of chapters) {
      const item = el('li');
      const a = link(chapter.id, chapter.title);
      if (chapter.id === id) a.setAttribute('aria-current', 'page');
      item.append(a);
      if (chapter === activeChapter) {
        const topics = el('ul');
        for (const recipe of chapter.recipes) {
          const child = el('li');
          const topic = link(recipe.id, recipe.title);
          if (recipe.id === id) topic.setAttribute('aria-current', 'page');
          child.append(topic);
          topics.append(child);
        }
        item.append(topics);
      }
      list.append(item);
    }
  }

  function home(missing) {
    page.append(intro('媒体管理使用手册', missing ? '这个条目已不存在。可以从目录选择操作，或搜索功能名称。' : '按任务查找操作方法。每个条目都附有可以逐张翻看的步骤图。'));
    const index = el('div', '', 'guide-index');
    for (const chapter of chapters) {
      const section = el('section');
      const title = el('h2');
      title.append(link(chapter.id, chapter.title));
      const list = el('ul');
      for (const recipe of chapter.recipes) {
        const item = el('li');
        item.append(link(recipe.id, recipe.title));
        list.append(item);
      }
      section.append(title, list);
      index.append(section);
    }
    page.append(index);
  }

  function gallery(id, captions) {
    const figure = el('figure', '', 'guide-gallery');
    const stage = el('div', '', 'guide-stage');
    const original = el('a', '', 'guide-original');
    original.target = '_blank';
    original.rel = 'noopener';
    original.setAttribute('aria-label', '在新标签页查看当前步骤原图');
    original.title = '查看原图';
    const img = el('img');
    original.append(img);
    const caption = el('figcaption');
    caption.setAttribute('aria-live', 'polite');
    const pager = el('div', '', 'guide-pager');
    pager.setAttribute('role', 'group');
    pager.setAttribute('aria-label', '步骤图分页');
    const fullSize = el('a', '查看原图 ↗');
    fullSize.target = '_blank';
    fullSize.rel = 'noopener';
    let current = 0;

    function moveTo(next) {
      if (next < 0 || next >= captions.length) return;
      current = next;
      const number = next + 1;
      const url = 'guide-images/' + id + '-' + number + '.webp';
      img.src = url;
      original.href = url;
      fullSize.href = url;
      img.alt = captions[next];
      caption.textContent = '图 ' + number + ' / ' + captions.length + '　' + captions[next];
      previous.disabled = next === 0;
      following.disabled = number === captions.length;
      for (const [index, button] of buttons.entries()) {
        if (index === next) button.setAttribute('aria-current', 'page');
        else button.removeAttribute('aria-current');
      }
    }

    function arrow(direction, label, glyph, position) {
      const button = el('button', glyph, 'roam-step ' + position);
      button.type = 'button';
      button.setAttribute('aria-label', label);
      button.dataset.pageStep = direction;
      button.title = label;
      button.addEventListener('click', () => moveTo(current + direction));
      return button;
    }
    const previous = arrow(-1, '上一张', '‹', 'roam-prev');
    const following = arrow(1, '下一张', '›', 'roam-next');
    stage.append(original, previous, following);
    const buttons = captions.map((_, index) => {
      const button = el('button', String(index + 1));
      button.type = 'button';
      button.setAttribute('aria-label', '第 ' + (index + 1) + ' 张');
      button.addEventListener('click', () => moveTo(index));
      pager.append(button);
      return button;
    });
    figure.addEventListener('keydown', event => {
      if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const targets = {Home: 0, End: captions.length - 1};
      if (!Object.hasOwn(targets, event.key)) return;
      event.preventDefault();
      moveTo(targets[event.key]);
      buttons[current].focus({preventScroll: true});
    });
    moveTo(0);
    const footer = el('div', '', 'guide-gallery-footer');
    footer.append(pager, fullSize);
    figure.append(stage, caption, footer);
    return figure;
  }

  function showRecipe(chapter, recipe) {
    const article = el('article', '', 'guide-article');
    article.id = recipe.id;
    article.append(heading(recipe.title), el('p', recipe.summary), el('h2', '操作步骤'));
    const steps = el('ol');
    for (const step of recipe.steps) steps.append(el('li', step));
    article.append(steps);
    if (recipe.note) article.append(el('blockquote', recipe.note));
    if (recipe.captureSites) {
      article.append(el('h2','每种媒体会获取什么'));
      for (const [site, fields, formats] of recipe.captureSites) {
        const list=el('dl','','guide-protocols');
        for (const [format, result] of formats) list.append(el('dt',format),el('dd',result));
        article.append(el('h3',site),el('p',fields),list);
      }
    }
    if (recipe.protocols) {
      const list = el('dl', '', 'guide-protocols');
      for (const [name, description] of recipe.protocols) list.append(el('dt',name), el('dd',description));
      article.append(el('h2','各接口的作用与区别'), list);
    }
    const captions = window.guideImages[recipe.id];
    if (captions?.length) article.append(el('h2', '步骤图'), gallery(recipe.id, captions));
    page.append(trail(chapter), article);
  }
  function search(words) {
    const terms = words.toLowerCase().split(/\s+/).filter(Boolean);
    const matches = [];
    for (const {chapter, recipe} of entries.values()) {
      const captions = window.guideImages[recipe.id] || [];
      const text = [chapter.title, recipe.title, recipe.summary, ...recipe.steps, recipe.note, ...(recipe.protocols||[]).flat(), ...(recipe.captureSites||[]).flat(Infinity), ...captions].join(' ').toLowerCase();
      if (!terms.every(term => text.includes(term))) continue;
      const title = recipe.title.toLowerCase();
      matches.push({recipe, titleMatches: terms.filter(term => title.includes(term)).length});
    }
    matches.sort((a, b) => b.titleMatches - a.titleMatches);
    page.append(intro('搜索结果', matches.length ? '找到 ' + matches.length + ' 项操作。' : '没有找到相关操作。试试界面上的按钮名称，或缩短关键词。'), recipeList(matches.map(match => match.recipe)));
  }
  function showPage(focus = false) {
    let id = location.hash.slice(1);
    try { id = decodeURIComponent(id); } catch {}
    const searching = id.startsWith('search=');
    query.value = searching ? id.slice(7) : '';
    page.replaceChildren();
    updateContents(entries.get(id)?.chapter || chaptersById.get(id), id);
    if (focus && compact.matches) outline.open = false;
    if (searching) {
      search(query.value);
    } else if (entries.has(id)) {
      const {chapter, recipe} = entries.get(id);
      showRecipe(chapter, recipe);
    } else if (chaptersById.has(id)) {
      const chapter = chaptersById.get(id);
      page.append(trail(), intro(chapter.title, '选择要查看的操作。'), recipeList(chapter.recipes));
    } else {
      home(Boolean(id && id !== 'home'));
    }
    const title = page.querySelector('h1');
    document.title = title.textContent + ' · 媒体管理';
    if (focus) {
      window.scrollTo(0, 0);
      title.focus({preventScroll: true});
    }
  }
  function updateSearch() {
    const value = query.value;
    const hash = value.trim() ? '#search=' + encodeURIComponent(value) : '#home';
    const method = location.hash.startsWith('#search=') ? 'replaceState' : 'pushState';
    if (location.hash !== hash) history[method](null, '', hash);
    showPage();
  }
  query.addEventListener('input', event => { if (!event.isComposing) updateSearch(); });
  query.addEventListener('compositionend', updateSearch);
  query.form.addEventListener('submit', event => { event.preventDefault(); updateSearch(); });
  window.addEventListener('hashchange', () => showPage(true));
  showPage();
})();
