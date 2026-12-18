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

"""Blackbox tests for ``brz parents``."""

from breezy.tests import TestCaseWithTransport


class TestParents(TestCaseWithTransport):
    def test_parents_initial(self):
        """A fresh branch with no revisions has no parents."""
        self.make_branch_and_tree("tree")
        out, err = self.run_bzr(["parents"], working_dir="tree")
        self.assertEqual("", err)
        self.assertEqual("", out)

    def test_parents_single_parent(self):
        tree = self.make_branch_and_tree("tree")
        revid = tree.commit("one")
        out, _err = self.run_bzr(["parents"], working_dir="tree")
        self.assertEqual(revid.decode("ascii") + "\n", out)

    def test_parents_with_pending_merge(self):
        base = self.make_branch_and_tree("base")
        base_rev = base.commit("base")
        other = base.controldir.sprout("other").open_workingtree()
        other_rev = other.commit("other")
        base.merge_from_branch(other.branch)
        out, _err = self.run_bzr(["parents"], working_dir="base")
        # Expect both the basis and the pending merge.
        self.assertEqual(
            [base_rev.decode("ascii"), other_rev.decode("ascii")],
            out.strip().split("\n"),
        )
