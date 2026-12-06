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
        out, err = self.run_bzr(["parents"], working_dir="tree")
        self.assertEqual("", err)
        self.assertEqual(revid.decode("utf-8") + "\n", out)

    def test_parents_with_pending_merge(self):
        base = self.make_branch_and_tree("base")
        base_rev = base.commit("base")
        other = base.controldir.sprout("other").open_workingtree()
        other_rev = other.commit("other")
        base.merge_from_branch(other.branch)
        out, err = self.run_bzr(["parents"], working_dir="base")
        self.assertEqual("", err)
        self.assertEqual(
            f"{base_rev.decode('utf-8')}\n{other_rev.decode('utf-8')}\n",
            out,
        )

    def test_parents_directory_option(self):
        tree = self.make_branch_and_tree("tree")
        revid = tree.commit("one")
        out, err = self.run_bzr(["parents", "-d", "tree"])
        self.assertEqual("", err)
        self.assertEqual(revid.decode("utf-8") + "\n", out)

    def test_parents_from_subdir(self):
        tree = self.make_branch_and_tree("tree")
        self.build_tree(["tree/sub/"])
        revid = tree.commit("one")
        out, err = self.run_bzr(["parents"], working_dir="tree/sub")
        self.assertEqual("", err)
        self.assertEqual(revid.decode("utf-8") + "\n", out)

    def test_parents_no_working_tree(self):
        self.make_branch("branch")
        out, err = self.run_bzr(["parents", "-d", "branch"], retcode=3)
        self.assertEqual("", out)
        self.assertEqual('brz: ERROR: No WorkingTree exists for "branch".\n', err)

    def test_parents_non_ascii_revision_id(self):
        tree = self.make_branch_and_tree("tree")
        revid = "r\u00e9v-1".encode("utf-8")
        tree.commit("one", rev_id=revid)
        out, err = self.run_bzr(["parents"], working_dir="tree")
        self.assertEqual("", err)
        self.assertEqual("r\u00e9v-1\n", out)

    def test_parents_revision(self):
        base = self.make_branch_and_tree("base")
        rev1 = base.commit("one")
        other = base.controldir.sprout("other").open_workingtree()
        other_rev = other.commit("other")
        rev2 = base.commit("two")
        base.merge_from_branch(other.branch)
        base.commit("merge")

        out, err = self.run_bzr(["parents", "-r", "0"], working_dir="base")
        self.assertEqual("", err)
        self.assertEqual("", out)

        out, err = self.run_bzr(["parents", "-r", "1"], working_dir="base")
        self.assertEqual("", err)
        self.assertEqual("", out)

        out, err = self.run_bzr(["parents", "-r", "2"], working_dir="base")
        self.assertEqual("", err)
        self.assertEqual(rev1.decode("utf-8") + "\n", out)

        out, err = self.run_bzr(["parents", "-r", "3"], working_dir="base")
        self.assertEqual("", err)
        self.assertEqual(
            f"{rev2.decode('utf-8')}\n{other_rev.decode('utf-8')}\n",
            out,
        )

    def test_parents_revision_treeless_branch(self):
        tree = self.make_branch_and_tree("tree")
        rev1 = tree.commit("one")
        tree.commit("two")
        tree.controldir.destroy_workingtree()
        out, err = self.run_bzr(["parents", "-d", "tree", "-r", "-1"])
        self.assertEqual("", err)
        self.assertEqual(rev1.decode("utf-8") + "\n", out)

    def test_parents_revision_range_rejected(self):
        tree = self.make_branch_and_tree("tree")
        tree.commit("one")
        tree.commit("two")
        out, err = self.run_bzr(
            ["parents", "-r", "1..2"], working_dir="tree", retcode=3
        )
        self.assertEqual("", out)
        self.assertEqual(
            "brz: ERROR: brz parents --revision takes exactly one"
            " revision identifier\n",
            err,
        )
