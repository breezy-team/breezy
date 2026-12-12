# Copyright (C) 2026 Breezy Developers
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.

"""Tests for the ignore_merge plugin."""

from breezy.merge import Merger
from breezy.plugins.ignore_merge import ignore_merge_hook
from breezy.plugins.ignore_merge.ignore_merge import IgnoreMerger
from breezy.tests import TestCaseWithTransport


class _FakeParams:
    def __init__(self, base, this, other, path):
        self.base_lines = base
        self.this_lines = this
        self.other_lines = other
        self.this_path = path


class IgnoreMergerUnitTests(TestCaseWithTransport):

    def _merge(self, base, this, other, path=".bzrignore"):
        merger = IgnoreMerger.__new__(IgnoreMerger)
        return merger.merge_text(
            _FakeParams(base, this, other, path),
        )

    def test_both_sides_add(self):
        base = [b"*.o\n"]
        this = [b"*.o\n*.pyc\n"]
        other = [b"*.o\n*.bak\n"]
        status, result = self._merge(base, this, other)
        self.assertEqual("success", status)
        self.assertEqual([b"*.o\n", b"*.pyc\n", b"*.bak\n"], result)

    def test_deletion_wins(self):
        base = [b"*.o\n*.pyc\n"]
        this = [b"*.o\n"]
        other = [b"*.o\n*.pyc\n*.bak\n"]
        status, result = self._merge(base, this, other)
        self.assertEqual("success", status)
        self.assertEqual([b"*.o\n", b"*.bak\n"], result)

    def test_identical_additions_deduplicate(self):
        base = [b""]
        this = [b"*.o\n"]
        other = [b"*.o\n"]
        status, result = self._merge(base, this, other)
        self.assertEqual("success", status)
        self.assertEqual([b"*.o\n"], result)


class IgnoreMergerBlackboxTests(TestCaseWithTransport):

    def setUp(self):
        super().setUp()
        # TestCase clears plugin hooks to isolate each test.
        Merger.hooks.install_named_hook(
            "merge_file_content", ignore_merge_hook, "ignore file union merge"
        )

    def test_bzrignore_union_merge(self):
        self.check_ignore_union_merge(".bzrignore")

    def test_gitignore_union_merge(self):
        self.check_ignore_union_merge(".gitignore")

    def check_ignore_union_merge(self, path):
        from breezy.workingtree import WorkingTree

        tree = self.make_branch_and_tree("main")
        self.build_tree_contents([("main/" + path, "*.o\n")])
        tree.add([path])
        tree.commit("init")

        tree.controldir.sprout("child")
        child = WorkingTree.open("child")

        self.build_tree_contents([("main/" + path, "*.o\n*.pyc\n")])
        tree.commit("main add pyc")
        self.build_tree_contents([("child/" + path, "*.o\n*.bak\n")])
        child.commit("child add bak")

        # ``brz merge`` exits 0 when it applied cleanly, 1 for conflicts.
        self.run_bzr(["merge", "../main"], working_dir="child", retcode=0)
        with open("child/" + path, "rb") as f:
            contents = f.read()
        self.assertEqual(b"*.o\n*.bak\n*.pyc\n", contents)
