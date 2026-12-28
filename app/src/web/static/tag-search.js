import syllables from '/tag-pinyin.js';

// Match tag_search.py. Each Han character is one syllable. Punctuation, spaces,
// underscores and camel-case boundaries separate English words.
const pinyin = new Map();
for (const line of syllables.trim().split('\n')) {
  if (!line) continue;
  const [reading, chars] = line.split(' ');
  for (const char of chars) {
    if (pinyin.has(char)) pinyin.get(char).push(reading);
    else pinyin.set(char, [reading]);
  }
}
const cache = new Map();
function spellings(name) {
  let keys = cache.get(name);
  if (!keys) {
    const tokens = name.match(/[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+|[〇㐀-䶿一-鿿]/g) || [];
    // Keep up to eight pronunciations, varying the earliest syllables first.
    const readings = tokens.map(token => pinyin.get(token) || [token.toLowerCase()]);
    const count = readings.reduce((n, group) => Math.min(8, n * group.length), 1);
    keys = [];
    for (let i = 0; i < count; i++) {
      let choice = i, initials = '', full = '';
      for (const group of readings) {
        const part = group[choice % group.length];
        choice = Math.floor(choice / group.length);
        initials += part[0];
        full += part;
      }
      keys.push(initials, full);
    }
    if (cache.size >= 32768) cache.clear();
    cache.set(name, keys);
  }
  return keys;
}

export function foldTagQuery(value) {
  return value.trim().toLowerCase().replaceAll('ß', 'ss').replaceAll('ς', 'σ');
}

// Literal names precede whole spellings, then prefix and substring matches.
export function tagNameRank(name, query) {
  if (!query) return 1;
  const text = foldTagQuery(name);
  if (text === query) return 3;
  if (/^(?=.*[a-z])[a-z0-9]+$/.test(query)) {
    const keys = spellings(name);
    if (keys.includes(query)) return 2;
    if (keys.some(key => key.startsWith(query))) return 1;
  }
  return text.includes(query) ? 1 : 0;
}

export function tagMatch(tag, query) {
  let rank = tagNameRank(tag.name, query), alias = '';
  if (query && tag.aliases) {
    for (const name of tag.aliases) {
      if (rank === 3) break;
      const score = tagNameRank(name, query);
      if (score > rank) { rank = score; alias = name; }
    }
  }
  return {rank, alias};
}

// Rank before pagination (including the phone's 24-item offline picker).
function ranked(items, score) {
  const exact = [], spellings = [], partial = [];
  for (const item of items) {
    const rank = score(item);
    if (rank === 3) exact.push(item);
    else if (rank === 2) spellings.push(item);
    else if (rank) partial.push(item);
  }
  return exact.concat(spellings, partial);
}

export function searchTags(tags, query, extraMatch) {
  if (!query) return tags;
  return ranked(tags, tag => tagMatch(tag, query).rank || extraMatch?.(tag));
}

// Keep the original options and their selection state. Only tag dropdowns
// need a lookup by ID, and only after typing in the search box.
const filters = new WeakMap();
export function bindTagSearch(select, tags) {
  if (!select) return;
  let byKey;
  filters.set(select, (options, query) => {
    byKey ??= new Map(tags.map(tag => [String(tag.key ?? tag.id), tag]));
    return ranked(options, option => {
      const tag = byKey.get(option.value);
      return (tag && tagMatch(tag, query).rank) || foldTagQuery(option.text).includes(query);
    });
  });
}

export function tagFilterFor(select) {
  return filters.get(select);
}
