"""运行 testProject 下的全部测试。

运行： python testProject/run_all.py
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TESTS = ["test_mobile.py", "test_authors.py", "test_config.py", "test_regressions.py", "test_group_folders.py",
         "test_diagnostics.py", "test_media_storage.py", "test_lossy_storage.py", "test_storage_db.py", "test_storage_workflow.py",
         "test_author_import_features.py", "test_management_workflow.py",
         "test_ai.py", "test_web.py", "test_editor.py", "test_capture.py", "test_tag_aliases.py", "test_author_aliases.py", "test_connection.py",
         "test_review_workflows.py", "test_desktop.py", "test_web_ui.py"]


def main() -> int:
    failures = []
    for name in TESTS:
        print(f"=== {name} ===")
        result = subprocess.run(
            [sys.executable, str(HERE / name)],
            cwd=str(HERE),
        )
        if result.returncode != 0:
            failures.append(name)
    print()
    if failures:
        print(f"FAILED: {', '.join(failures)}")
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
