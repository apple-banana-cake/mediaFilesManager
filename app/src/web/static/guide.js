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
    node.href = id.startsWith('search=') ? '#search=' + encodeURIComponent(id.slice(7)) : '#' + encodeURIComponent(id);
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
  const quickLinks = [
    ['localImport', '导入文件'], ['extension', '安装浏览器插件'], ['libraryAI', 'AI 批量打标'],
    ['merge', '合并标签'], ['similar', '图片查重'], ['recovery', '恢复误删']
  ];
  const icons = {
    workshop: 'M3 7h18v13H3zM8 7V4h8v3M3 12h18M8 11v3m8-3v3',
    importing: 'M12 3v12m-5-5 5 5 5-5M4 14v5q0 2 2 2h12q2 0 2-2v-5',
    webCapture: 'M4 4h16q2 0 2 2v12q0 2-2 2H4q-2 0-2-2V6q0-2 2-2Zm-2 5h20M6 6.5h.1m3 0h.1M9 14l3 3 4-5',
    ai: 'M10 5q1 8 8 9-7 1-8 8-1-7-8-8 7-1 8-9Zm8-3v7m-3.5-3.5h7',
    library: 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
    editing: 'm5 14 11-11q1-1 2 0l3 3q1 1 0 2L10 19l-7 2Zm9-9 5 5M5 14l5 5',
    organizing: 'M3 3h9l9 9q1 1 0 2l-7 7q-1 1-2 0l-9-9ZM10 8a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z',
    viewing: 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM10 8l6 4-6 4Z',
    groups: 'm2 7 10-5 10 5-10 5Zm0 5 10 5 10-5M2 17l10 5 10-5',
    people: 'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21q0-7 8-7t8 7Z',
    backup: 'M3 4h18v5H3zM5 9v11h14V9m-10 4h6',
    maintenance: 'M21 7a6 6 0 0 1-8 7l-7 7a2.1 2.1 0 0 1-3-3l7-7a6 6 0 0 1 7-8l-4 4 4 4Z',
    basics: 'M3 4h18v13H3zM12 17v4m-5 0h10M7 8h5'
  };
  function icon(id) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const path = document.createElementNS(svg.namespaceURI, 'path');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    path.setAttribute('d', icons[id]);
    svg.append(path);
    return svg;
  }

  function trail(chapter) {
    const nav = el('nav', '', 'guide-breadcrumb');
    nav.setAttribute('aria-label', '当前位置');
    nav.append(link('home', '手册首页'));
    if (chapter) nav.append(el('span', '›'), link(chapter.id, chapter.title));
    if (history.state?.fromSearch) {
      nav.append(link(history.state.fromSearch, '← 返回搜索结果', 'guide-return'));
    }
    return nav;
  }

  // Match familiar names as well as the exact wording in the guide.
  // Fold full-width keys only. Normalizing the whole excerpt expands “…” into three
  // characters and moves the highlight away from the word in the original text.
  const normalize = value => value.replace(/[！-～]/g, c => c.normalize('NFKC')).toLowerCase();
  const index = [...entries.values()].map(({chapter, recipe}) => {
    const {title, summary, steps, keywords, protocols, captureSites, note, id, questions = []} = recipe;
    const passages = [summary, ...steps, note, ...[protocols, captureSites].flat(Infinity)].filter(Boolean);
    const questionStart = passages.length;
    for (const [question, answer] of questions) passages.push(question + ' ' + answer);
    passages.push(...window.guideImages[id]);
    const text = passages.map(normalize);
    return {recipe, chapter, passages, text, questionStart, fields:[title, keywords || '', chapter.title].map(normalize)};
  });

  function highlight(node, value, terms) {
    if (!terms.length) {
      node.textContent = value;
      return;
    }
    const lower = normalize(value);
    let start = 0;
    while (start < lower.length) {
      let found = lower.length, length = 0;
      for (const term of terms) {
        const at = lower.indexOf(term, start);
        if (at >= 0 && (at < found || (at === found && term.length > length))) {
          found = at;
          length = term.length;
        }
      }
      node.append(value.slice(start, found));
      if (!length) break;
      node.append(el('mark', value.slice(found, found + length)));
      start = found + length;
    }
  }

  function recipeList(rows, terms = []) {
    const list = el('ul', '', 'recipe-list');
    for (const {recipe, chapter, snippet, question} of rows) {
      const item = el('li');
      const a = link(recipe.id, '');
      if (question >= 0) a.dataset.question = question;
      if (chapter) a.append(el('small', chapter.title, 'result-chapter'));
      const title = el('span');
      const summary = el('small');
      highlight(title, recipe.title, terms);
      highlight(summary, snippet || recipe.summary, terms);
      a.append(title, summary);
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
    const homeItem = el('li');
    homeItem.append(link('home', '手册首页'));
    list.append(homeItem);
    for (const chapter of chapters) {
      const item = el('li');
      const a = link(chapter.id, chapter.title);
      a.prepend(icon(chapter.id));
      if (chapter.id === id) a.setAttribute('aria-current', 'page');
      item.append(a);
      if (chapter === activeChapter) {
        item.className = 'current-chapter';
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
    const toc = outline.parentElement;
    const current = list.querySelector('[aria-current]');
    toc.scrollTop = current ? Math.max(0, current.offsetTop - toc.clientHeight / 2) : 0;
  }

  function shortcuts() {
    const group = el('div', '', 'guide-shortcuts');
    for (const [id, title] of quickLinks) group.append(link(id, title));
    return group;
  }

  function home(missing) {
    if (missing) page.append(el('p', '未找到这个条目。请从目录选择操作，或在上方搜索。'));
    const header = document.querySelector('#guide-home').content.cloneNode(true);
    header.querySelector('.guide-shortcuts').replaceWith(shortcuts());
    const bar = el('div', '', 'guide-index-heading');
    const expand = el('button');
    expand.setAttribute('aria-controls', 'guide-topics');
    const topics = el('div', '', 'guide-index');
    topics.id = 'guide-topics';
    function showAll(all) {
      topics.classList.toggle('expanded', all);
      expand.setAttribute('aria-expanded', String(all));
      expand.textContent = all ? '收起目录' : '展开全部 ' + entries.size + ' 项';
    }
    showAll(Boolean(history.state?.allTopics));
    expand.addEventListener('click', () => {
      const allTopics = !topics.classList.contains('expanded');
      history.replaceState({...history.state, allTopics}, '');
      showAll(allTopics);
    });
    bar.append(el('h2', '按主题浏览'), expand);
    for (const chapter of chapters) {
      const section = el('section');
      const title = el('h2');
      const a = link(chapter.id);
      a.append(icon(chapter.id), chapter.title, el('small', '全部 ' + chapter.recipes.length + ' 项 ›'));
      title.append(a);
      const list = el('ul');
      for (const recipe of chapter.recipes) {
        const item = el('li');
        item.append(link(recipe.id, recipe.title));
        list.append(item);
      }
      section.append(title, list);
      topics.append(section);
    }
    page.append(header, bar, topics);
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

  function instructions(text) {
    const item = el('li');
    for (const part of text.split(/(「[^」]+」)/g)) {
      if (part.startsWith('「')) item.append(el('strong', part));
      else item.append(part);
    }
    return item;
  }

  function jump(target, label) {
    const button = el('button', label);
    button.type = 'button';
    button.addEventListener('click', () => {
      if (target.tabIndex < 0) target.tabIndex = -1;
      target.focus({preventScroll:true});
      target.scrollIntoView({block:'start'});
    });
    return button;
  }

  const relatedTopics = {
    tagSearch:['quickTags','wordSearch','aliases'], quickTags:['tagSearch','tagSettings','aliases'],
    wordSearch:['tagSearch','mediaContentSearch','smartCollection'],
    tools:['worklookup','workcompare','workstatistics','sourceSearch','pixelDuplicates','similar'],
    sourceSearch:['sourceSound','mediaContentSearch','tools'],
    pixelDuplicates:['similar','recovery','tools'],
    sourceSound:['sourceSearch','preview','readerRotation'],
    localImport:['folderMarks','saveMode','importBatches'], extension:['extensionFolder','extensionWork','floating','captureShortcut'],
    extensionFolder:['extension','extensionWork','floating'],
    extensionWork:['extension','captureQueue','importMembers'], capture:['extension','extensionWork','captureQueue'],
    aiConnections:['aiTagging','libraryAI','aiUsage'], libraryAI:['aiConnections','aiUsage','aiTaxonomy'],
    aiUsage:['aiClassification','libraryAI','aiTagOrganize'], aiTagging:['aiClassification','aiTaxonomy','libraryAI'],
    aiRules:['aiConnections','aiClassification','aiTagOrganize'],
    aiClassification:['aiRules','aiUsage','tagClassification','aiTaxonomy'],
    aiTagOrganize:['tagClassification','merge','aiUsage'], merge:['aliases','aiTagOrganize','categoryMove'],
    backupConfig:['exportMedia','restoreConfig','exportJSON'], recovery:['pathScan','restoreConfig','backupConfig'],
    similar:['threshold','pixelDuplicates','recovery'], groupCreate:['saveMode','groupMembers','vertical']
  };

  function showRecipe(chapter, recipe) {
    const article = el('article', '', 'guide-article');
    article.id = recipe.id;
    const stepsTitle = el('h2', '操作步骤');
    const imagesTitle = el('h2', '步骤图');
    const captions = window.guideImages[recipe.id];
    const jumps = el('div', '', 'guide-jumps');
    jumps.append(jump(imagesTitle, '查看步骤图（' + captions.length + '）↓'));
    article.append(heading(recipe.title), el('p', recipe.summary, 'guide-summary'), jumps, stepsTitle);
    const steps = el('ol');
    for (const step of recipe.steps) steps.append(instructions(step));
    article.append(steps);
    if (recipe.note) {
      const note = el('aside', '', 'guide-note');
      note.append(el('strong', '提示'), el('p', recipe.note));
      article.append(note);
    }
    if (recipe.questions) {
      const heading = el('h2', '常见问题');
      const faq = el('div', '', 'guide-questions');
      let target = heading;
      recipe.questions.forEach(([question, answer], i) => {
        const item = el('details');
        const label = el('summary', question);
        item.append(label, el('p', answer));
        faq.append(item);
        if (i === history.state?.question) {
          item.open = true;
          target = label;
        }
      });
      jumps.append(jump(target, target === heading ? '常见问题 ↓' : '查看匹配的问题 ↓'));
      article.append(heading, faq);
    }
    imagesTitle.append(jump(stepsTitle, '回到步骤 ↑'));
    article.append(imagesTitle, gallery(recipe.id, captions));

    if (recipe.captureSites) {
      const sitesTitle = el('h2','各网站支持的媒体格式');
      jumps.append(jump(sitesTitle, '查看网站与格式 ↓'));
      const sites = el('div', '', 'guide-jumps');
      article.append(sitesTitle, sites);
      for (const [site, fields, formats] of recipe.captureSites) {
        const title = el('h3', site);
        if (recipe.captureSites.length > 1) sites.append(jump(title, site));
        const list = el('dl', '', 'guide-protocols');
        for (const [format, result] of formats) list.append(el('dt', format), el('dd', result));
        article.append(title, el('p', fields), list);
      }
    }
    if (recipe.protocols) {
      const title = el('h2', '各接口的作用与区别');
      jumps.append(jump(title, '查看接口区别 ↓'));
      const list = el('dl', '', 'guide-protocols');
      for (const [name, description] of recipe.protocols) list.append(el('dt',name), el('dd',description));
      article.append(title, list);
    }
    const related = el('nav', '', 'guide-related');
    related.setAttribute('aria-label', '相关操作');
    const neighbors = chapter.recipes.filter(r => r !== recipe).map(r => r.id);
    for (const id of relatedTopics[recipe.id] || neighbors.slice(0, 3)) {
      related.append(link(id, entries.get(id).recipe.title));
    }
    const title = el('h2', '相关操作');
    title.append(jump(article, '回到顶部 ↑'));
    article.append(title, related);
    page.append(trail(chapter), article);
  }

  function findResults(terms) {
    const matches = [];
    for (const {recipe, chapter, passages, text, fields, questionStart} of index) {
      const [title, keywords, category] = fields;
      let score = 0;
      for (const word of terms) {
        const weight = title.includes(word) ? 12 : keywords.includes(word) ? 9 :
          category.includes(word) ? 6 : text[0].includes(word) ? 4 : text.some(s => s.includes(word)) ? 1 : 0;
        if (!weight) { score = 0; break; }
        score += weight;
      }
      if (!score) continue;
      // Prefer a single passage containing all words and center the excerpt on its first match.
      let best = 0, hits = 0;
      text.forEach((s, i) => {
        const n = terms.filter(t => s.includes(t)).length;
        if (n > hits) { best = i; hits = n; }
      });
      const positions = terms.map(t => text[best].indexOf(t)).filter(at => at >= 0);
      const passage = passages[best];
      const start = positions.length && passage.length > 82 ? Math.max(0, Math.min(...positions) - 24) : 0;
      const snippet = (start ? '…' : '') + passage.slice(start, start + 82) + (passage.length > start + 82 ? '…' : '');
      const position = best - questionStart;
      const question = recipe.questions?.[position] ? position : -1;
      matches.push({recipe, chapter, snippet, question, score:score + hits});
    }
    return matches.sort((a, b) => b.score - a.score);
  }

  function search(words) {
    const clean = normalize(words).replace(/怎么做|怎么办|怎么|怎样|如何|在哪[里儿]?|能不能|请问|我想|我要|[「」?,。]/g, ' ')
      .replace(/([a-z0-9])(?=\p{Script=Han})|(\p{Script=Han})(?=[a-z0-9])/gu, '$1$2 ').trim();
    let terms = [...new Set(clean.split(/\s+/).filter(Boolean))];
    let matches = findResults(terms);
    if (!matches.length && Intl.Segmenter) {
      const segmenter = new Intl.Segmenter('zh-CN', {granularity:'word'});
      terms = [...new Set([...segmenter.segment(clean)].filter(s => s.isWordLike && !/^(的|了|吗|把|给|用|在|想)$/.test(s.segment)).map(s => s.segment))];
      matches = findResults(terms);
    }
    const header = intro('搜索结果', matches.length ? '找到 ' + matches.length + ' 项操作' :
      '没有找到匹配的操作。试试更短的词，或点击下方的常用操作。');
    header.lastChild.setAttribute('role', 'status');
    page.append(header);
    if (matches.length) page.append(recipeList(matches, terms));
    else page.append(shortcuts(), link('home', '浏览全部主题 →', 'guide-all'));
  }

  function showPage(focus = false) {
    let id = location.hash.slice(1);
    try { id = decodeURIComponent(id); } catch {}
    const searching = id.startsWith('search=');
    const value = searching ? id.slice(7, 167) : '';
    if (query.value !== value) query.value = value;
    const atHome = !searching && !entries.has(id) && !chaptersById.has(id);
    document.body.classList.toggle('guide-landing', atHome);
    page.replaceChildren();
    if (!atHome) updateContents(entries.get(id)?.chapter || chaptersById.get(id), id);
    if (compact.matches) outline.open = false;
    if (searching) {
      search(query.value);
    } else if (entries.has(id)) {
      const {chapter, recipe} = entries.get(id);
      showRecipe(chapter, recipe);
    } else if (chaptersById.has(id)) {
      const chapter = chaptersById.get(id);
      page.append(trail(), intro(chapter.title, chapter.recipes.length + ' 项操作'),
        recipeList(chapter.recipes.map(recipe => ({recipe}))));
    } else {
      home(Boolean(id && id !== 'home'));
    }
    const title = page.querySelector('h1');
    document.title = (atHome ? '使用手册' : title.textContent + ' · 使用手册') + ' · 媒体管理';
    window.scrollTo(0, history.state?.top || 0);
    if (focus) title.focus({preventScroll:true});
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
  query.form.addEventListener('submit', event => {
    event.preventDefault();
    updateSearch();
    page.querySelector('.recipe-list a')?.focus();
  });
  document.addEventListener('keydown', event => {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === '/' && event.target !== query) {
      event.preventDefault();
      query.focus();
      query.select();
    }
  });
  document.addEventListener('click', event => {
    const a = event.target.closest('a[href^="#"]');
    if (!a || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button) return;
    event.preventDefault();
    const id = decodeURIComponent(a.hash.slice(1));
    const state = {};
    if (entries.has(id) && location.hash.startsWith('#search=')) {
      state.fromSearch = 'search=' + query.value;
      state.searchTop = scrollY;
    }
    if (a.dataset.question) state.question = Number(a.dataset.question);
    if (a.classList.contains('guide-return')) state.top = history.state.searchTop;
    if (a.hash !== location.hash) {
      history.replaceState({...history.state, top:scrollY}, '');
      history.pushState(state, '', a.hash);
    }
    showPage(true);
  });
  history.scrollRestoration = 'manual';
  window.addEventListener('hashchange', () => showPage(true));
  showPage();
})();
