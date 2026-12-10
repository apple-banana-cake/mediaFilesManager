"""配置包合并导入对作者/作者封面的支持测试。

运行： python testProject/test_config.py
"""

from contextlib import closing
import json
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import test_support  # noqa: F401,E402 -- isolate all library paths

from src.config_io import import_config_merge  # noqa: E402
from src.db import Database  # noqa: E402


def run():
    with tempfile.TemporaryDirectory(prefix="mfm_cfg_") as directory:
        tmp = Path(directory)
        with closing(Database(tmp / "src.db")) as source:
            m1 = source.insert_media("a.jpg", "media/a.jpg", "a.jpg", "image",
                                     width=10, height=10)
            m2 = source.insert_media("b.jpg", "media/b.jpg", "b.jpg", "image",
                                     width=10, height=10)
            aid = source.add_author("画师A")
            source.set_author_cover(aid, m2)
            source.add_authors_to_medias([m1, m2], [aid])

        zip_path = tmp / "config.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.write(tmp / "src.db", "library.db")
            zf.writestr("manifest.json", json.dumps(
                {"app": "mediaFilesManager", "format": 1}
            ))

        with closing(Database(tmp / "tgt.db")) as target:
            result = import_config_merge(target, zip_path)
            assert result["authors"] == 1, result

            authors = target.list_authors_with_cover()
            assert len(authors) == 1 and authors[0]["name"] == "画师A"
            assert authors[0]["cover_id"] is not None
            assert authors[0]["cover_type"] == "image"
            target_ids = [row["id"] for row in target.list_media_raw()]
            assert len(target_ids) == 2
            for media_id in target_ids:
                assert [a["name"] for a in target.get_authors_for_media(media_id)] == ["画师A"]
    print("test_config: PASS")


if __name__ == "__main__":
    run()
