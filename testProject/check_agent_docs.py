"""Validate instruction links and selective routing without importing the application.

Run from the repository root: python testProject/check_agent_docs.py
"""

import re
import sys
import unittest
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
GUIDES = [ROOT / "AGENTS.md"] + sorted(
    guide for directory in ("app", "android", "testProject", "docs")
    for guide in (ROOT / directory).rglob("AGENTS.md")
)


def references(document, text=None):
    text = document.read_text(encoding="utf-8-sig") if text is None else text
    for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)", text):
        if target.startswith(("https://", "http://")):
            continue
        name, _, fragment = unquote(target).partition("#")
        path = Path(name)
        path = (path if path.is_absolute() else document.parent / path).resolve() if name else document
        yield path, fragment


def anchors(document):
    counts, result = Counter(), set()
    for heading in re.findall(r"^#{1,6}\s+(.+)$", document.read_text(encoding="utf-8-sig"), re.MULTILINE):
        slug = re.sub(r"[^\w\s-]", "", heading.strip().lower()).replace(" ", "-")
        result.add(slug + (f"-{counts[slug]}" if counts[slug] else ""))
        counts[slug] += 1
    return result


def applicable(target):
    directories = [ROOT]
    for component in Path(target).parent.parts:
        directories.append(directories[-1] / component)
    return [directory / "AGENTS.md" for directory in directories
            if (directory / "AGENTS.md").is_file()]


def select_routes(targets, choices):
    chain = list(dict.fromkeys(guide for target in targets for guide in applicable(target)))
    selected = set()
    for guide_name, trigger in choices:
        guide = ROOT / guide_name
        if guide not in chain:
            raise AssertionError(f"Rule is outside the selected scope: {guide_name}")
        rows = [line for line in guide.read_text(encoding="utf-8-sig").splitlines()
                if line.startswith("|") and trigger in line.split("|")[1]]
        if len(rows) != 1:
            raise AssertionError(f"Expected one navigation row: {guide_name}: {trigger}")
        for path, fragment in references(guide, rows[0]):
            if path.name == "AGENTS.md":
                if path not in chain:
                    chain.append(path)
            else:
                selected.add((path, fragment))
    return chain, selected


class InstructionTests(unittest.TestCase):
    def test_local_markdown_links_and_heading_anchors(self):
        documents = GUIDES + [ROOT / "README.md", ROOT / "user-guide.md", ROOT / "app/extension/README.md"]
        documents += sorted((ROOT / "docs").glob("*.md"))
        for document in documents:
            self.assertTrue(document.is_file(), str(document))
            for path, fragment in references(document):
                with self.subTest(document=str(document.relative_to(ROOT)), target=str(path), anchor=fragment):
                    self.assertTrue(path.exists(), str(path))
                    if fragment and path == ROOT / "app/src/web/static/guide.html":
                        topics = path.with_name("guide-content.js").read_text(encoding="utf-8-sig")
                        self.assertIn(fragment, re.findall(r"(?:id:\s*|guideRecipe\()['\"]([\w-]+)", topics))
                        continue
                    if fragment:
                        self.assertEqual(path.suffix, ".md")
                        self.assertIn(fragment, anchors(path))

    def test_compact_root_and_discoverable_module_scopes(self):
        root = ROOT / "AGENTS.md"
        self.assertLessEqual(len(root.read_text(encoding="utf-8-sig").splitlines()), 60)
        for guide in GUIDES[1:]:
            parents = applicable(guide.relative_to(ROOT))[:-1]
            reachable = {path for parent in parents for path, _ in references(parent)}
            self.assertIn(guide, reachable, f"Missing parent navigation: {guide}")

    def test_mandatory_rules_are_in_the_applicable_guides(self):
        required = {
            "AGENTS.md": ("真实 \x60data/\x60", "沿途", "不重复加载", "同步实现并验证 Android 手机端"),
            "app/src/AGENTS.md": ("db.py", "RLock", "WAL", "casefold", "回收站", "closed"),
            "app/src/web/AGENTS.md": ("确认保存", "回滚", "Host/Origin/token", "纯文本", "前端"),
            "app/extension/AGENTS.md": ("urls.original", "name=orig", "无损 WebP", "不采集评论", "Cookie"),
            "testProject/AGENTS.md": ("test_support", "QT_QPA_PLATFORM=offscreen", "必须恢复"),
        }
        for name, terms in required.items():
            content = (ROOT / name).read_text(encoding="utf-8-sig")
            for term in terms:
                with self.subTest(guide=name, rule=term):
                    self.assertIn(term, content)
        self.assertNotIn("urls.original", (ROOT / "AGENTS.md").read_text(encoding="utf-8-sig"))

    def test_frontend_backend_cross_module_and_extension_routes(self):
        core, web, extension, tests = ("app/src/AGENTS.md", "app/src/web/AGENTS.md",
                                       "app/extension/AGENTS.md", "testProject/AGENTS.md")
        scenarios = (
            ("frontend", ["app/src/web/static/editor.js"],
             ["AGENTS.md", core, web], [(web, "网页布局、编辑")], {"ui.md"}),
            ("backend", ["app/src/db.py", "testProject/test_regressions.py"],
             ["AGENTS.md", core, tests], [(core, "表、约束"), (tests, "选择测试命令")],
             {"database.md", "testing.md"}),
            ("cross-module", ["app/src/web/capture.py", "app/src/db.py", "app/extension/x.js", "testProject/test_capture.py"],
             ["AGENTS.md", core, web, extension, tests],
             [(web, "capture.py"), (web, "editor_service.py"), (extension, "X 媒体"), (tests, "选择测试命令")],
             {"capture-adapters.md", "database.md", "testing.md"}),
            ("extension-only", ["app/extension/x.js"], ["AGENTS.md", extension],
             [(extension, "X 媒体")], {"capture-adapters.md"}),
        )
        all_knowledge = set((ROOT / "docs").glob("*.md"))
        for name, targets, expected, choices, documents in scenarios:
            with self.subTest(scenario=name):
                for target in targets:
                    self.assertTrue((ROOT / target).is_file(), target)
                chain, selected = select_routes(targets, choices)
                self.assertEqual(chain, [ROOT / path for path in expected])
                self.assertEqual({path for path, _ in selected}, {ROOT / "docs" / doc for doc in documents})
                self.assertLess(len({path for path, _ in selected}), len(all_knowledge))
                print(f"{name}: {' -> '.join(str(p.relative_to(ROOT)) for p in chain)}")
                print("  read: " + ", ".join(sorted(str(p.relative_to(ROOT)) + "#" + anchor for p, anchor in selected)))

    def test_explicit_cross_directory_rule_triggers(self):
        chain, selected = select_routes(["android/assets/phone.js", "app/src/mobile.py"], [("AGENTS.md", "Android 客户端")])
        self.assertEqual(chain, [ROOT / "AGENTS.md", ROOT / "app/src/AGENTS.md"])
        self.assertEqual(selected, {(ROOT / "docs/architecture.md", "android-连接"), (ROOT / "user-guide.md", "android-手机")})
        chain, _ = select_routes(["app/main.py"], [("AGENTS.md", "启动退出")])
        self.assertEqual(chain, [ROOT / "AGENTS.md", ROOT / "app/src/AGENTS.md"])
        chain, _ = select_routes(["app/src/web/capture.py"], [("app/src/web/AGENTS.md", "capture.py")])
        self.assertIn(ROOT / "app/extension/AGENTS.md", chain)
        self.assertNotIn(ROOT / "testProject/AGENTS.md", chain)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    unittest.main()
