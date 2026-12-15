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

"""Tests for branch.has_revision."""

from breezy.revision import NULL_REVISION
from breezy.tests.per_branch import TestCaseWithBranch


class TestHasRevision(TestCaseWithBranch):

    def test_null_revision(self):
        branch = self.make_branch("branch")
        self.assertTrue(branch.has_revision(NULL_REVISION))

    def test_absent_revision(self):
        branch = self.make_branch("branch")
        self.assertFalse(branch.has_revision(b"no-such-revid"))

    def test_mainline_revision(self):
        tree, revmap = self.create_tree_with_merge()
        branch = tree.branch
        self.assertTrue(branch.has_revision(revmap["1"]))
        self.assertTrue(branch.has_revision(revmap["3"]))

    def test_merged_revision(self):
        tree, revmap = self.create_tree_with_merge()
        branch = tree.branch
        # 1.1.1 was committed on a side branch and merged into mainline
        # at revision 3; ``has_revision`` should still find it.
        self.assertTrue(branch.has_revision(revmap["1.1.1"]))
