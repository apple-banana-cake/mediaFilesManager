"""Reversible, same-volume moves of managed originals; never replace a file."""

import errno
import logging
import os
import re
from pathlib import Path

from . import paths

GROUPS_DIR_NAME = '组'
STANDALONE_TYPES = ('image', 'animation', 'audio', 'video')


def standalone_relative(relative, media_type):
    if media_type not in STANDALONE_TYPES:
        return relative
    parts = paths.from_rel(relative).relative_to(paths.MEDIA_DIR).parts
    if len(parts) > 1 and parts[0].casefold() in STANDALONE_TYPES:
        parts = parts[1:]
    return (paths.MEDIA_DIR / media_type).joinpath(*parts).relative_to(paths.DATA_DIR).as_posix()


class GroupFolderBusy(ValueError):
    pass


def component(value, fallback="组"):
    name = paths.sanitize_filename(value) or fallback
    if re.fullmatch(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]', name.split('.')[0].rstrip(), re.I):
        name = "_" + name
    return name.encode("utf-8")[:160].decode("utf-8", "ignore").rstrip(". ") or fallback


def media_path(relative):
    root = paths.MEDIA_DIR
    path = paths.from_rel(relative)
    parts = path.relative_to(root).parts
    if (not parts or Path(relative).is_absolute() or Path(relative).drive or
            any(paths.sanitize_filename(part) != part or ':' in part for part in parts)):
        raise ValueError("组文件路径超出媒体目录")
    parent = root
    for part in parts:
        parent = parent / part
        if parent.is_symlink() or getattr(parent, 'is_junction', lambda: False)():
            raise ValueError("不能通过符号链接或目录联接移动组文件")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("组文件路径超出媒体目录")
    return path


def folder_relative(name, nested=True):
    if not name or Path(name).name != name or paths.sanitize_filename(name) != name:
        raise ValueError("无效的组文件夹名")
    parent = paths.MEDIA_DIR / GROUPS_DIR_NAME if nested else paths.MEDIA_DIR
    return (parent / name).relative_to(paths.DATA_DIR).as_posix()


def folder_path(name, nested=True):
    return media_path(folder_relative(name, nested))


def move_file(source, target):
    if os.name == 'nt':
        source.rename(target)
    else:
        os.link(source, target)
        try:
            source.unlink()
        except OSError:
            target.unlink()
            raise


class GroupFileChanges:
    def __init__(self):
        self.groups = set()
        self.members = set()
        self.created = []
        self.moves = []
        self.obsolete = set()
        self.previous_folders = ()

    def mkdir(self, directory):
        if directory.is_dir():
            return
        if directory != paths.MEDIA_DIR:
            self.mkdir(directory.parent)
        directory.mkdir()
        self.created.append(directory)

    def move(self, source, target):
        self.mkdir(target.parent)
        move_file(source, target)
        self.moves.append((source, target))

    def rollback(self):
        failure = None
        for source, target in reversed(self.moves):
            try:
                move_file(target, source)
            except OSError as error:
                failure = error
        self.cleanup(reversed(self.created))
        if failure:
            raise GroupFolderBusy('未能将全部文件移回原位。数据库未提交；请关闭占用程序并运行「检索媒体路径」。') from failure

    @staticmethod
    def cleanup(directories):
        for directory in directories:
            if directory.parent == paths.MEDIA_DIR and directory.name.casefold() in (*STANDALONE_TYPES, GROUPS_DIR_NAME):
                continue
            try:
                directory.rmdir()
            except OSError as error:
                if error.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST, errno.EACCES, errno.EBUSY):
                    logging.getLogger(__name__).warning('无法清理空的组文件夹（系统错误 %s）', error.errno)
