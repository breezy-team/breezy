# Copyright (C) 2020 Jelmer Vernooij <jelmer@jelmer.uk>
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

"""Tests for tree transform."""

import os

from dulwich.repo import Repo as GitRepo

from ...branch import Branch
from ...tests.features import SymlinkFeature
from ...transform import ROOT_PARENT, conflict_pass, resolve_conflicts, revert
from . import GitBranchBuilder, TestCaseWithTransport


class GitTransformTests(TestCaseWithTransport):
    def test_directory_exists(self):
        tree = self.make_branch_and_tree(".", format="git")
        tt = tree.transform()
        dir1 = tt.new_directory("dir", ROOT_PARENT)
        tt.new_file("name1", dir1, [b"content1"])
        dir2 = tt.new_directory("dir", ROOT_PARENT)
        tt.new_file("name2", dir2, [b"content2"])
        raw_conflicts = resolve_conflicts(tt, None, lambda t, c: conflict_pass(t, c))
        conflicts = tt.cook_conflicts(raw_conflicts)
        self.assertEqual([], list(conflicts))
        tt.apply()
        self.assertEqual({"name1", "name2"}, set(os.listdir("dir")))

    def test_preview_tree_unchanged_symlink(self):
        self.requireFeature(SymlinkFeature(self.test_dir))
        tree = self.make_branch_and_tree(".", format="git")
        os.mkdir("dir")
        os.symlink("t\xe4rget", "dir/link")
        tree.add(["dir", "dir/link"])
        tree.commit("start")
        basis = tree.basis_tree()
        with basis.lock_read(), basis.preview_transform() as tt:
            tt.adjust_path("newdir", tt.root, tt.trans_id_tree_path("dir"))
            paths = [c.path for c in tt.get_preview_tree().iter_changes(basis)]
            self.assertIn(("dir/link", "newdir/link"), paths)

    def test_revert_does_not_remove(self):
        tree = self.make_branch_and_tree(".", format="git")
        tt = tree.transform()
        dir1 = tt.new_directory("dir", ROOT_PARENT)
        tid = tt.new_file("name1", dir1, [b"content1"])
        tt.version_file(tid)
        tt.apply()
        tree.commit("start")
        with open("dir/name1", "wb") as f:
            f.write(b"new content2")
        revert(tree, tree.basis_tree())
        self.assertEqual([], list(tree.iter_changes(tree.basis_tree())))

    def test_moved_directory_onto_new_directory(self):
        tree = self.make_branch_and_tree(".", format="git")
        self.build_tree(["src/", "src/dir/", "src/dir/name1", "src/other"])
        tree.add(["src", "src/dir", "src/dir/name1", "src/other"])
        tree.commit("start")
        tt = tree.transform()
        self.addCleanup(tt.finalize)
        new_dir = tt.new_directory("dir", tt.root)
        tt.new_file("name2", new_dir, [b"content2"])
        tt.adjust_path("dir", tt.root, tt.trans_id_tree_path("src/dir"))
        self.assertEqual(set(), resolve_conflicts(tt, None, conflict_pass))
        tt.apply()
        self.assertFileEqual(b"contents of src/dir/name1\n", "dir/name1")
        self.assertFileEqual(b"content2", "dir/name2")
        self.assertPathDoesNotExist("src/dir")


class MissingSubmoduleTests(TestCaseWithTransport):
    """Tests for submodules that are not checked out."""

    submodule_sha = b"102ee7206ebc4227bec8ac02450972e6738f4a33"

    def make_branch_with_submodule(self, gitmodules=None):
        GitRepo.init("other", mkdir=True).close()
        os.chdir("other")
        self.addCleanup(os.chdir, self.test_dir)
        builder = GitBranchBuilder()
        builder.set_file("a", b"contents\n", False)
        builder.commit(b"Somebody <somebody@example.com>", b"base")
        builder.set_submodule("lib", self.submodule_sha)
        if gitmodules is not None:
            builder.set_file(".gitmodules", gitmodules, False)
        builder.commit(b"Somebody <somebody@example.com>", b"Add submodule")
        builder.finish()
        os.chdir(self.test_dir)
        return Branch.open("other")

    def test_revert(self):
        other = self.make_branch_with_submodule(
            b'[submodule "the-lib"]\n\tpath = lib\n\turl = ../lib\n'
        )
        tree = other.controldir.open_workingtree()
        revert(tree, tree.basis_tree())
        with tree.lock_read():
            self.assertEqual(["lib"], list(tree.iter_references()))
        with open("other/lib/.git") as f:
            self.assertEqual("gitdir: ../.git/modules/the-lib\n", f.read())

    def test_merge(self):
        other = self.make_branch_with_submodule()
        self.run_bzr(["branch", "-r1", "other", "this"])
        tree = Branch.open("this").controldir.open_workingtree()
        self.build_tree(["this/b"])
        tree.add(["b"])
        tree.commit("this")
        with tree.lock_write():
            self.assertEqual([], tree.merge_from_branch(other))
            tree.commit("merge")
        basis = tree.basis_tree()
        with basis.lock_read():
            self.assertEqual(
                tree.branch.lookup_foreign_revision_id(self.submodule_sha),
                basis.get_reference_revision("lib"),
            )
