"""Capture the actual directory tree of an isolated manual fixture."""

import os
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import test_support
from PySide6.QtCore import QDir, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileSystemModel, QTreeView
from src import paths


def capture(destination):
    app = QApplication.instance() or QApplication([])
    tree = QTreeView()
    model = QFileSystemModel(tree)
    model.setFilter(QDir.Filter.AllEntries | QDir.Filter.NoDotAndDotDot)
    root = model.setRootPath(str(paths.MEDIA_DIR))
    tree.setModel(model)
    tree.setRootIndex(root)
    font_path = Path(os.environ.get('WINDIR', '')) / 'Fonts' / 'msyh.ttc'
    if font_path.is_file():
        families = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(str(font_path)))
        if families:
            tree.setFont(QFont(families[0], 12))
    for column in (1, 2, 3):
        tree.hideColumn(column)
    tree.setHeaderHidden(True)
    tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    tree.setStyleSheet('QTreeView { padding: 8px; background: white; color: #192b25; } QTreeView::item { height: 27px; }')
    tree.resize(450, 400)
    tree.show()
    try:
        for directory in sorted(paths.MEDIA_DIR.rglob('*')):
            if directory.is_dir():
                tree.expand(model.index(str(directory)))
                QTest.qWait(60)
        QTest.qWait(150)
        count = sum(1 for entry in paths.MEDIA_DIR.rglob('*'))
        tree.resize(450, 30 + 27 * count)
        app.processEvents()
        if not tree.grab().save(str(destination), 'WEBP', 94):
            raise OSError('无法保存目录示例截图')
    finally:
        tree.close()
