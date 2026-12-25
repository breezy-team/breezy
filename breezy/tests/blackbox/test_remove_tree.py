# Copyright (C) 2006-2012 Canonical Ltd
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


"""Black-box tests for brz remove-tree."""

import os
import shutil

from breezy import shelf
from breezy.tests import TestCaseWithTransport


class TestRemoveTree(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.tree = self.make_branch_and_tree("branch1")
        self.build_tree(["branch1/foo"])
        self.tree.add("foo")
        self.tree.commit("1")
        self.assertPathExists("branch1/foo")

    # Success modes

    def test_remove_tree_original_branch(self):
        self.run_bzr("remove-tree", working_dir="branch1")
        self.assertPathDoesNotExist("branch1/foo")

    def test_remove_tree_original_branch_explicit(self):
        self.run_bzr("remove-tree branch1")
        self.assertPathDoesNotExist("branch1/foo")

    def test_remove_tree_multiple_branch_explicit(self):
        self.tree.controldir.sprout("branch2")
        self.run_bzr("remove-tree branch1 branch2")
        self.assertPathDoesNotExist("branch1/foo")
        self.assertPathDoesNotExist("branch2/foo")

    def test_remove_tree_sprouted_branch(self):
        self.tree.controldir.sprout("branch2")
        self.assertPathExists("branch2/foo")
        self.run_bzr("remove-tree", working_dir="branch2")
        self.assertPathDoesNotExist("branch2/foo")

    def test_remove_tree_sprouted_branch_explicit(self):
        self.tree.controldir.sprout("branch2")
        self.assertPathExists("branch2/foo")
        self.run_bzr("remove-tree branch2")
        self.assertPathDoesNotExist("branch2/foo")

    def test_remove_tree_checkout(self):
        self.tree.branch.create_checkout("branch2", lightweight=False)
        self.assertPathExists("branch2/foo")
        self.run_bzr("remove-tree", working_dir="branch2")
        self.assertPathDoesNotExist("branch2/foo")
        self.assertPathExists("branch1/foo")

    def test_remove_tree_checkout_explicit(self):
        self.tree.branch.create_checkout("branch2", lightweight=False)
        self.assertPathExists("branch2/foo")
        self.run_bzr("remove-tree branch2")
        self.assertPathDoesNotExist("branch2/foo")
        self.assertPathExists("branch1/foo")

    # Failure modes

    def test_remove_tree_lightweight_checkout(self):
        self.tree.branch.create_checkout("branch2", lightweight=True)
        self.assertPathExists("branch2/foo")
        _out, err = self.run_bzr(
            "remove-tree",
            retcode=3,
            working_dir="branch2",
        )
        self.assertEqual(
            "brz: ERROR: You cannot remove the working tree from a "
            "lightweight checkout: .\n",
            err,
        )
        self.assertPathExists("branch2/foo")
        self.assertPathExists("branch1/foo")

    def test_remove_tree_lightweight_checkout_explicit(self):
        self.tree.branch.create_checkout("branch2", lightweight=True)
        self.assertPathExists("branch2/foo")
        _out, err = self.run_bzr(
            "remove-tree branch2",
            retcode=3,
        )
        self.assertEqual(
            "brz: ERROR: You cannot remove the working tree from a "
            "lightweight checkout: branch2\n",
            err,
        )
        self.assertPathExists("branch2/foo")
        self.assertPathExists("branch1/foo")

    def test_remove_tree_empty_dir(self):
        os.mkdir("branch2")
        self.run_bzr_error(
            ["Not a branch"], "remove-tree", retcode=3, working_dir="branch2"
        )

    def test_remove_tree_repeatedly(self):
        self.run_bzr("remove-tree branch1")
        self.assertPathDoesNotExist("branch1/foo")
        _out, err = self.run_bzr("remove-tree branch1", retcode=3)
        self.assertEqual("brz: ERROR: No working tree to remove at branch1\n", err)

    def test_remove_tree_names_each_bad_location(self):
        # When multiple locations are given, the error names which one
        # failed, instead of a bare "No working tree to remove".
        self.run_bzr("remove-tree branch1")
        self.assertPathDoesNotExist("branch1/foo")
        self.tree.controldir.sprout("branch2")
        _out, err = self.run_bzr("remove-tree branch1 branch2", retcode=3)
        self.assertEqual("brz: ERROR: No working tree to remove at branch1\n", err)

    def test_remove_tree_remote_path(self):
        # TODO: I can't think of a way to implement this...
        pass

    def test_remove_tree_uncommitted_changes(self):
        self.build_tree(["branch1/bar"])
        self.tree.add("bar")
        self.run_bzr_error(
            ["Working tree .* has uncommitted changes"],
            "remove-tree branch1",
            retcode=3,
        )

    def test_remove_tree_uncommitted_changes_force(self):
        self.build_tree(["branch1/bar"])
        self.tree.add("bar")
        self.run_bzr("remove-tree branch1 --force")
        self.assertPathDoesNotExist("branch1/foo")
        self.assertPathExists("branch1/bar")

    def test_remove_tree_pending_merges(self):
        self.run_bzr(["branch", "branch1", "branch2"])
        self.build_tree(["branch1/bar"])
        self.tree.add("bar")
        self.tree.commit("2")
        self.assertPathExists("branch1/bar")
        self.run_bzr(["merge", "../branch1"], working_dir="branch2")
        self.assertPathExists("branch2/bar")
        self.run_bzr(["revert", "."], working_dir="branch2")
        self.assertPathDoesNotExist("branch2/bar")
        self.run_bzr_error(
            ["Working tree .* has uncommitted changes"],
            "remove-tree branch2",
            retcode=3,
        )

    def test_remove_tree_pending_merges_force(self):
        self.run_bzr(["branch", "branch1", "branch2"])
        self.build_tree(["branch1/bar"])
        self.tree.add("bar")
        self.tree.commit("2")
        self.assertPathExists("branch1/bar")
        self.run_bzr(["merge", "../branch1"], working_dir="branch2")
        self.assertPathExists("branch2/bar")
        self.run_bzr(["revert", "."], working_dir="branch2")
        self.assertPathDoesNotExist("branch2/bar")
        self.run_bzr("remove-tree branch2 --force")
        self.assertPathDoesNotExist("branch2/foo")
        self.assertPathDoesNotExist("branch2/bar")

    def test_remove_tree_shelved_changes(self):
        # https://bugs.launchpad.net/bzr/+bug/586639
        tree = self.make_branch_and_tree(".")
        creator = shelf.ShelfCreator(tree, tree.basis_tree(), [])
        self.addCleanup(creator.finalize)
        tree.get_shelf_manager().shelve_changes(creator, "Foo")
        self.run_bzr_error(
            ["Working tree .* has shelved changes"], "remove-tree", retcode=3
        )

    def test_remove_tree_shelved_changes_force(self):
        tree = self.make_branch_and_tree(".")
        creator = shelf.ShelfCreator(tree, tree.basis_tree(), [])
        self.addCleanup(creator.finalize)
        tree.get_shelf_manager().shelve_changes(creator, "Foo")
        self.run_bzr("remove-tree --force")
        self.run_bzr("checkout")
        # Ensure shelf is empty
        self.assertIs(None, tree.get_shelf_manager().last_shelf())

    def test_remove_tree_no_branch_force(self):
        """Drop working-tree metadata with --force even if the branch is gone."""
        shutil.rmtree("branch1/.bzr/branch")
        self.run_bzr("remove-tree --force branch1")
        self.assertPathDoesNotExist("branch1/.bzr/checkout")

    def test_remove_tree_no_branch_without_force(self):
        """Refuse remove-tree without --force when the branch is missing."""
        shutil.rmtree("branch1/.bzr/branch")
        self.run_bzr("remove-tree branch1", retcode=3)
        self.assertPathExists("branch1/.bzr/checkout")

    def test_remove_tree_notes_unversioned_leftovers(self):
        """Brz remove-tree hints about clean-tree on non-empty dir conflicts."""
        self.build_tree(["branch1/subdir/", "branch1/subdir/tracked"])
        self.tree.add(["subdir", "subdir/tracked"])
        self.tree.commit("add subdir")
        self.build_tree(["branch1/subdir/stray.pyc"])
        _out, err = self.run_bzr("remove-tree branch1")
        self.assertEqual(
            "Conflict: can't delete subdir because it is not empty.  "
            "Not deleting.\n"
            "remove-tree: 1 directory could not be deleted because it "
            "contains unversioned files; run "
            "'brz clean-tree --unknown --ignored' before 'brz remove-tree' "
            "if you want them gone.\n",
            err,
        )
        self.assertPathExists("branch1/subdir/stray.pyc")
        self.assertPathDoesNotExist("branch1/subdir/tracked")

    def test_remove_tree_notes_multiple_non_empty_dirs(self):
        """Pluralize the hint when multiple directories cannot be deleted."""
        self.build_tree(
            [
                "branch1/sub1/",
                "branch1/sub1/tracked",
                "branch1/sub2/",
                "branch1/sub2/tracked",
            ]
        )
        self.tree.add(["sub1", "sub1/tracked", "sub2", "sub2/tracked"])
        self.tree.commit("add subdirs")
        self.build_tree(["branch1/sub1/stray.pyc", "branch1/sub2/stray.pyc"])
        _out, err = self.run_bzr("remove-tree branch1")
        self.assertEqual(
            "Conflict: can't delete sub1 because it is not empty.  "
            "Not deleting.\n"
            "Conflict: can't delete sub2 because it is not empty.  "
            "Not deleting.\n"
            "remove-tree: 2 directories could not be deleted because they "
            "contain unversioned files; run "
            "'brz clean-tree --unknown --ignored' before 'brz remove-tree' "
            "if you want them gone.\n",
            err,
        )
