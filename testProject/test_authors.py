"""作者功能数据库层测试。

运行： python testProject/test_authors.py
"""

from contextlib import closing
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import test_support  # noqa: F401,E402 -- isolate all library paths

from src.db import Database


def run():
    with tempfile.TemporaryDirectory(prefix="mfm_test_") as tmp, closing(Database(Path(tmp) / "library.db")) as db:
        m1 = db.insert_media("a.jpg", "media/a.jpg", "a.jpg", "image",
                             width=100, height=100)
        m2 = db.insert_media("b.jpg", "media/b.jpg", "b.jpg", "image",
                             width=100, height=100)
        m3 = db.insert_media("c.mp3", "media/c.mp3", "c.mp3", "audio")

        aid = db.add_author("画师A")
        bid = db.add_author("画师B")
        assert {r["name"] for r in db.list_authors()} == {"画师A", "画师B"}

        db.add_authors_to_medias([m1, m2], [aid, bid])
        counts = db.get_author_counts_for_media([m1, m2, m3])
        assert counts == {aid: 2, bid: 2}, counts
        assert {r["name"] for r in db.get_authors_for_media(m1)} == {"画师A", "画师B"}

        db.set_author_cover(aid, m1)
        covers = {r["id"]: r for r in db.list_authors_with_cover()}
        assert covers[aid]["cover_id"] == m1
        assert covers[aid]["cover_type"] == "image"

        gid = db.create_group("组1", [m1, m2])
        assert {r["name"] for r in db.get_authors_for_media(gid)} == {"画师A", "画师B"}

        db.remove_authors_from_medias([m1, m2], [bid])
        assert [r["name"] for r in db.get_authors_for_media(gid)] == ["画师A"]

        restricted = {r["id"] for r in db.list_cover_candidates(author_id=aid, restrict=True)}
        assert restricted == {m1, m2}, restricted
        all_candidates = {r["id"] for r in db.list_cover_candidates(author_id=aid, restrict=False)}
        assert all_candidates == {m1, m2}, all_candidates

        db.rename_author(bid, "画师B改")
        assert db.find_author("画师B改") is not None
        db.delete_author(bid)
        assert db.find_author("画师B改") is None

        db.delete_media(m1)
        assert db.get_author(aid)["cover_media_id"] is None

        stats = db.export_stats()
        assert stats["authors"] == 1, stats
    print("test_authors: PASS")


if __name__ == "__main__":
    run()
