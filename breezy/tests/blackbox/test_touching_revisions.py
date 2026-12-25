# Copyright (C) 2026 Breezy Developers
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

"""Tests for brz touching-revisions."""

from breezy.tests import TestCaseWithTransport


class TestTouchingRevisions(TestCaseWithTransport):
    def make_tree(self, format=None):
        tree = self.make_branch_and_tree(".", format=format)
        self.build_tree(["a"])
        tree.add(["a"])
        tree.commit("add a")
        self.build_tree_contents([("a", b"changed\n")])
        tree.commit("change a")
        return tree

    def assertTouching(self, expected, path):
        self.assertEqual((expected, ""), self.run_bzr(["touching-revisions", path]))

    def test_committed(self):
        self.make_tree()
        self.assertTouching("     1 added a\n     2 modified a\n", "a")

    def test_uncommitted_change(self):
        self.make_tree()
        self.build_tree_contents([("a", b"changed again\n")])
        self.assertTouching("     1 added a\n     2 modified a\n", "a")

    def test_uncommitted_file(self):
        tree = self.make_tree()
        self.build_tree(["b"])
        tree.add(["b"])
        self.assertTouching("", "b")

    def test_uncommitted_file_git(self):
        tree = self.make_tree(format="git")
        self.build_tree(["b"])
        tree.add(["b"])
        self.assertTouching("", "b")
