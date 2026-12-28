"""Per-work classification, bounded text follow-up and reviewable suggestions."""
import hashlib
import re
from collections import Counter

from . import ai_api, ai_cache


def text_input(metadata, names):
    """Keep the original context, with a few examples from the supplied vocabulary only."""
    current = sorted(names)
    data = dict(mode="tags_only", current=current, current_categories=dict.fromkeys(current, ""),
                categories=metadata["categories"], title=metadata.get("title", ""),
                description=metadata.get("description", ""))
    known = {**metadata.get("tag_categories", {}), **metadata["current_categories"]}
    words = {w for n in current for w in re.split(r"[ _-]+", n.casefold()) if w}
    examples = []
    counts = Counter()
    for name, category in known.items():
        if not category or name in names or counts[category] >= 2:
            continue
        if name in metadata["current_categories"] or words.intersection(re.split(r"[ _-]+", name.casefold())):
            examples.append([name, category])
            counts[category] += 1
            if len(examples) == 12:
                break
    if examples:
        data["examples"] = examples
    return data


def valid_result(saved):
    # The shared SQLite cache stores lists of records. Each work has one review result.
    if len(saved) != 1:
        return False
    result = saved[0]
    issues = result.get("issues")
    rows = result.get("suggestions")
    return (isinstance(rows, list) and all(
        isinstance(row, dict) and row.get("action") in ("add", "move", "alias", "remove")
        and all(isinstance(row.get(k), str) for k in ("name", "category", "reason", "target"))
        for row in rows) and isinstance(issues, dict) and type(issues.get("invalid")) is int
        and all(isinstance(issues.get(k), list) and all(isinstance(n, str) for n in issues[k])
                for k in ("missing", "uncertain", "conflicts")))


def analyze(profile, metadata, jpeg, body, on_fallback, cache, token):
    strategy = profile["strategy"]
    prompts = profile["prompts"]
    tags_only = metadata.get("mode") == "tags_only"
    unclassified = "" in metadata["current_categories"].values()
    separate = strategy != "once" and not tags_only
    reuse = body.get("reuse")
    caching = reuse in ("auto", "refresh")
    identity = [ai_api.Connections.test_key(profile).hex(), profile.get("effort"), profile.get("effort_mode")]
    # The absolute effort alone doesn't distinguish one-pass from multi-pass work.
    policy = strategy if unclassified or not tags_only else None
    key = ai_cache.digest(["tag-result-v4", identity, policy, prompts["classify"], prompts["recheck"],
                           None if tags_only else prompts["media" if separate else "single"],
                           metadata, hashlib.sha256(jpeg or b"").hexdigest()])
    receipt = ai_cache.digest([token, key])
    if reuse == "auto" and body.get("completed") == receipt:
        return {"unchanged": True, "receipt": receipt}

    usage, reports = Counter(), Counter()
    requests = 0

    def infer(data, image=None):
        nonlocal requests
        counts, audit = {}, {}
        rows = ai_api.suggest(dict(profile, token_counts=counts), data, image, on_fallback=on_fallback, audit=audit)
        requests += 1
        usage.update(counts)
        reports.update(counts.keys())
        return rows, audit

    def classify_text(data):
        # Reuse the same text task across images and both tagging modes.
        def classify():
            rows, audit = infer(data)
            return [dict(suggestions=rows, issues=dict(missing=[], uncertain=sorted(audit.get("uncertain", ())),
                         conflicts=sorted(audit.get("conflicts", ())), invalid=audit.get("invalid", 0)))]
        if caching:
            text_key = ai_cache.digest(["tag-text-v2", identity, strategy, prompts["classify"], data])
            saved, _ = cache.resolve(text_key, reuse == "refresh", classify, validate=valid_result)
        else:
            saved = classify()
        return saved

    def predict():
        return review_result(metadata, jpeg, strategy, infer, classify_text)

    if caching:
        saved, reused = cache.resolve(key, reuse == "refresh", predict, validate=valid_result,
                                     cacheable=lambda rows: not rows[0]["issues"].get("retry_failed"))
    else:
        saved, reused = predict(), False
    result = dict(saved[0], requests=requests, reports=dict(reports), usage=dict(usage), reused=reused or not requests)
    if caching and not result["issues"].get("retry_failed"):
        result["receipt"] = receipt
    return result


def review_result(metadata, jpeg, strategy, infer, classify_text):
    tags_only = metadata.get("mode") == "tags_only"
    attached = metadata["current_categories"]
    unclassified = {name for name in metadata["current"] if attached.get(name) == ""}
    classify_first = bool(strategy != "once" and unclassified)
    separate = strategy != "once" and not tags_only
    invalid = 0
    conflicts, uncertain = set(), set()
    moves = {}
    proposals = []

    def merge(rows, audit):
        nonlocal invalid
        invalid += audit.get("invalid", 0)
        conflicts.update(audit.get("conflicts", ()))
        uncertain.update(audit.get("uncertain", ()))
        for row in rows:
            if row["action"] != "move":
                proposals.append(row)
                continue
            name = row["name"]
            if moves.setdefault(name, row)["category"] != row["category"]:
                conflicts.add(name)

    if classify_first:
        data = metadata if tags_only else text_input(metadata, unclassified)
        saved = classify_text(data)
        merge(saved[0]["suggestions"], saved[0]["issues"])

    if not tags_only or not classify_first:
        merge(*infer(dict(metadata, separate=True) if separate else metadata, jpeg))
    replaced = {s["name"] for s in proposals if s["action"] in ("remove", "alias")}
    conflicts.update(uncertain & moves.keys())
    conflicts -= replaced
    needs = unclassified - replaced
    # A bare vocabulary ID adds a link without naming a category. Only request
    # classification for known empty targets, never for arbitrary new names.
    membership = metadata.get("tag_categories", {})
    added = {s["name"]:s for s in proposals if s["action"] == "add" and s["name"] not in attached
             and membership.get(s["name"]) == "" and not s["category"]}
    needs.update(added)
    pending = needs - moves.keys() - uncertain - conflicts
    if strategy == "review":
        pending.update((uncertain | conflicts) & needs)
    failed = False
    if strategy != "once" and pending:
        try:
            rows, audit = infer(dict(text_input(metadata, pending), recheck=True))
        except ValueError:
            # A secondary failure cannot erase already usable suggestions.
            failed = True
        else:
            for row in rows:
                if row["name"] in pending:
                    moves.pop(row["name"], None)
                    conflicts.discard(row["name"])
                    uncertain.discard(row["name"])
            merge(rows, audit)

    for name, row in moves.items():
        if name in replaced or name in conflicts:
            continue
        if name in added:
            added[name].pop("fallback", None)
            added[name].update(category=row["category"], reason=row["reason"])
        else:
            proposals.append(row)
    uncertain = (uncertain & needs) - conflicts
    issues = dict(invalid=invalid, conflicts=sorted(conflicts), uncertain=sorted(uncertain),
                  missing=sorted(needs - moves.keys() - uncertain - conflicts))
    if failed:
        issues["retry_failed"] = True
    return [dict(suggestions=proposals, issues=issues)]
