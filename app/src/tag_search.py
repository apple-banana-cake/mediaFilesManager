"""Search-only keys for tag names and aliases, shared with the browser and Android."""

import re
from functools import lru_cache
from itertools import islice, product
from pathlib import Path


# The same data-only module ships in the APK. Read just its UTF-8 rows, never execute JS.
_DATA = Path(__file__).with_name("web") / "static" / "tag-pinyin.js"
_HAN = r"[〇㐀-䶿一-鿿]"
_TOKEN = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+|" + _HAN)


def _read_pinyin():
    table = {}
    for syllable, chars in re.findall(rf"^([a-z]+) ({_HAN}+)$", _DATA.read_text(encoding="utf-8"), re.M):
        for char in chars:
            table[char] = (*table.get(char, ()), syllable)
    return table


_PINYIN = _read_pinyin()


def spelling_query(term):
    """Only unbroken Latin input needs the extra search, never LIKE patterns."""
    return term.lower() if term.isascii() and term.isalnum() and not term.isdigit() else ""


@lru_cache(maxsize=32768)
def tag_spellings(name):
    """Keep names independent, including aliases belonging to the same tag."""
    readings = [_PINYIN.get(token) or (token.lower(),) for token in _TOKEN.findall(name)]
    # Bound combinations even for long, repeated polyphonic input. Vary the
    # earliest characters first, since searches match prefixes.
    keys = []
    for parts in islice(product(*reversed(readings)), 8):
        keys.append("".join(part[0] for part in reversed(parts)))
        keys.append("".join(reversed(parts)))
    return tuple(keys)


def matches_spelling(name, query):
    for key in tag_spellings(name):
        if key.startswith(query):
            return True
    return False
