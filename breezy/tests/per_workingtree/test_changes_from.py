# Copyright (C) 2006 Canonical Ltd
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

"""Test Tree.changes_from() for WorkingTree specific scenarios."""

import socket

from breezy import osutils, revision
from breezy.tests.per_workingtree import TestCaseWithWorkingTree


class TestChangesFrom(TestCaseWithWorkingTree):
    def setUp(self):
        super().setUp()
        self.tree = self.make_branch_and_tree("tree")
        files = ["a", "b/", "b/c"]
        self.build_tree(files, transport=self.tree.controldir.root_transport)
        self.tree.add(files)
        self.tree.commit("initial tree")

    def test_unknown(self):
        self.build_tree(["tree/unknown"])
        # Unknowns are not reported by changes_from
        d = self.tree.changes_from(self.tree.basis_tree())
        self.assertEqual([], d.added)
        self.assertEqual([], d.removed)
        self.assertEqual([], d.renamed)
        self.assertEqual([], d.copied)
        self.assertEqual([], d.modified)

    def test_unknown_specific_file(self):
        self.build_tree(["tree/unknown"])
        empty_tree = self.tree.branch.repository.revision_tree(revision.NULL_REVISION)

        # If a specific_files list is present, even if none of the
        # files are versioned, only paths that are present in the list
        # should be compared
        d = self.tree.changes_from(empty_tree, specific_files=["unknown"])
        self.assertEqual([], d.added)
        self.assertEqual([], d.removed)
        self.assertEqual([], d.renamed)
        self.assertEqual([], d.copied)
        self.assertEqual([], d.modified)

    def test_socket(self):
        if not hasattr(socket, "AF_UNIX"):
            from breezy.tests import TestNotApplicable

            raise TestNotApplicable("platform does not support AF_UNIX sockets")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind("tree/socketpath")
        s.listen(1)
        empty_tree = self.tree.branch.repository.revision_tree(revision.NULL_REVISION)
        d = self.tree.changes_from(
            empty_tree, specific_files=["socketpath"], want_unversioned=True
        )
        self.assertEqual([], d.added)
        self.assertEqual([], d.removed)
        self.assertEqual([], d.renamed)
        self.assertEqual([], d.copied)
        self.assertEqual([], d.modified)
        self.assertIn([x.path[1] for x in d.unversioned], [["socketpath"], []])

    def test_dir_replaced_by_file(self):
        osutils.rmtree("tree/b")
        self.build_tree(["tree/b"])
        d = self.tree.changes_from(self.tree.basis_tree(), want_unversioned=False)
        if self.tree.has_versioned_directories():
            self.assertEqual(["b"], [c.path[1] for c in d.kind_changed])
            self.assertEqual([("directory", "file")], [c.kind for c in d.kind_changed])
            self.assertEqual(["b/c"], [c.path[0] for c in d.removed])
        else:
            self.assertEqual(["b/c"], [c.path[0] for c in d.removed])
            self.assertEqual([], d.kind_changed)
        self.assertEqual([], d.unversioned)
        self.assertEqual([], d.added)
        self.assertEqual([], d.renamed)
        self.assertEqual([], d.copied)
        self.assertEqual([], d.modified)

        d = self.tree.changes_from(self.tree.basis_tree(), want_unversioned=True)
        if self.tree.has_versioned_directories():
            self.assertEqual(["b"], [c.path[1] for c in d.kind_changed])
            self.assertEqual([("directory", "file")], [c.kind for c in d.kind_changed])
            self.assertEqual(["b/c"], [c.path[0] for c in d.removed])
            self.assertEqual([], d.unversioned)
        else:
            self.assertEqual(["b"], [c.path[1] for c in d.unversioned])
            self.assertEqual(["b", "b/c"], [c.path[0] for c in d.removed])
            self.assertEqual([], d.kind_changed)
        self.assertEqual([], d.added)
        self.assertEqual([], d.renamed)
        self.assertEqual([], d.copied)
        self.assertEqual([], d.modified)

    def test_dir_replaced_by_added_file(self):
        osutils.rmtree("tree/b")
        self.build_tree(["tree/b"])
        if not self.tree.has_versioned_directories():
            self.tree.add(["b"])
        d = self.tree.changes_from(self.tree.basis_tree(), want_unversioned=True)
        if self.tree.has_versioned_directories():
            self.assertEqual(["b"], [c.path[1] for c in d.kind_changed])
            self.assertEqual([("directory", "file")], [c.kind for c in d.kind_changed])
            self.assertEqual(["b/c"], [c.path[0] for c in d.removed])
            self.assertEqual([], d.added)
        else:
            self.assertEqual(["b"], [c.path[1] for c in d.added])
            self.assertEqual(["b", "b/c"], [c.path[0] for c in d.removed])
            self.assertEqual([], d.kind_changed)
        self.assertEqual([], d.unversioned)
        self.assertEqual([], d.renamed)
        self.assertEqual([], d.copied)
        self.assertEqual([], d.modified)
