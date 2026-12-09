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


"""Black-box tests for 'brz root'."""

from breezy.tests import TestCaseWithTransport


class TestRoot(TestCaseWithTransport):
    def test_root(self):
        tree = self.make_branch_and_tree("branch")
        out, err = self.run_bzr("root", working_dir="branch")
        self.assertEqual("", err)
        self.assertIsSameRealPath(tree.basedir, out.rstrip())

    def test_root_show_ids(self):
        tree = self.make_branch_and_tree("branch")
        root_id = tree.path2id("")
        out, err = self.run_bzr("root --show-ids", working_dir="branch")
        self.assertEqual("", err)
        path, _, ids = out.rstrip().rpartition(" ")
        self.assertIsSameRealPath(tree.basedir, path)
        self.assertEqual(root_id.decode("utf-8"), ids)

    def test_root_show_ids_from_subdir(self):
        tree = self.make_branch_and_tree("branch")
        root_id = tree.path2id("")
        self.build_tree(["branch/subdir/"])
        out, err = self.run_bzr(["root", "branch/subdir", "--show-ids"])
        self.assertEqual("", err)
        path, _, ids = out.rstrip().rpartition(" ")
        self.assertIsSameRealPath(tree.basedir, path)
        self.assertEqual(root_id.decode("utf-8"), ids)

    def test_root_filename_argument(self):
        tree = self.make_branch_and_tree("branch")
        self.build_tree(["branch/subdir/"])
        out, err = self.run_bzr(["root", "branch/subdir"])
        self.assertEqual("", err)
        self.assertIsSameRealPath(tree.basedir, out.rstrip())
