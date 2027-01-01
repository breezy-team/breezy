# Copyright (C) 2010-2018 Jelmer Vernooij <jelmer@jelmer.uk>
# Copyright (C) 2011 Canonical Ltd.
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

"""Tests for Git working trees."""

import os
import shutil
import stat

from dulwich.diff_tree import RenameDetector, tree_changes
from dulwich.diff_tree import TreeChange as DulwichTreeChange
from dulwich.index import ConflictedIndexEntry, IndexEntry
from dulwich.object_store import OverlayObjectStore
from dulwich.objects import S_IFGITLINK, ZERO_SHA, Blob, Tree, TreeEntry

from ... import conflicts as _mod_conflicts
from ... import errors, osutils
from ... import workingtree as _mod_workingtree
from ...bzr.inventorytree import InventoryTreeChange as TreeChange
from ...delta import TreeDelta
from ...tests import TestCase, TestCaseWithTransport, TestNotApplicable
from ...tests.features import SymlinkFeature, not_running_as_root
from ...tree import MissingNestedTree
from ..mapping import default_mapping
from ..tree import GitTreeFile, tree_delta_from_git_changes


def changes_between_git_tree_and_working_copy(
    source_store,
    from_tree_sha,
    target,
    want_unchanged=False,
    want_unversioned=False,
    rename_detector=None,
    include_trees=True,
):
    """Determine the changes between a git tree and a working tree with index."""
    to_tree_sha, extras = target.git_snapshot(want_unversioned=want_unversioned)
    store = OverlayObjectStore([source_store, target.store])
    return tree_changes(
        store,
        from_tree_sha,
        to_tree_sha,
        include_trees=include_trees,
        rename_detector=rename_detector,
        want_unchanged=want_unchanged,
        change_type_same=True,
    ), extras


class GitWorkingTreeTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.tree = self.make_branch_and_tree(".", format="git")

    def test_conflict_list(self):
        self.assertIsInstance(self.tree.conflicts(), _mod_conflicts.ConflictList)

    def test_add_conflict(self):
        self.build_tree(["conflicted"])
        self.tree.add(["conflicted"])
        with self.tree.lock_tree_write():
            self.tree.index[b"conflicted"] = ConflictedIndexEntry(
                this=self.tree.index[b"conflicted"]
            )
            self.tree._index_dirty = True
        conflicts = self.tree.conflicts()
        self.assertEqual(1, len(conflicts))

    def test_revert_empty(self):
        self.build_tree(["a"])
        self.tree.add(["a"])
        self.assertTrue(self.tree.is_versioned("a"))
        self.tree.revert(["a"])
        self.assertFalse(self.tree.is_versioned("a"))

    def test_is_ignored_directory(self):
        self.assertFalse(self.tree.is_ignored("a"))
        self.build_tree(["a/"])
        self.assertFalse(self.tree.is_ignored("a"))
        self.build_tree_contents([(".gitignore", "a\n")])
        self.tree._ignoremanager = None
        self.assertTrue(self.tree.is_ignored("a"))
        self.build_tree_contents([(".gitignore", "a/\n")])
        self.tree._ignoremanager = None
        self.assertTrue(self.tree.is_ignored("a"))

    def test_add_submodule_dir(self):
        subtree = self.make_branch_and_tree("asub", format="git")
        subtree.commit("Empty commit")
        self.tree.add(["asub"])
        with self.tree.lock_read():
            entry = self.tree.index[b"asub"]
            self.assertEqual(entry.mode, S_IFGITLINK)
        self.assertEqual([], list(subtree.unknowns()))

    def test_recurse_nested_own_control_dir(self):
        subtree = self.make_branch_and_tree("asub", format="git")
        self.build_tree(["asub/file"])
        subtree.add(["file"])
        subtree.commit("Add file")
        self.build_tree_contents(
            [
                (
                    ".gitmodules",
                    '[submodule "sub"]\n\tpath = asub\n\turl = http://example.com/\n',
                )
            ]
        )
        self.tree.add([".gitmodules", "asub"])
        with self.tree.lock_read():
            self.assertEqual(
                ["", ".gitmodules", "asub", "asub/file"],
                [
                    path
                    for path, _entry in self.tree.iter_entries_by_dir(
                        recurse_nested=True
                    )
                ],
            )

    def test_recurse_nested_missing(self):
        self.make_branch_and_tree("asub", format="git").commit("Empty commit")
        self.tree.add(["asub"])
        osutils.rmtree("asub")
        os.mkdir("asub")
        with self.tree.lock_read():
            e = self.assertRaises(
                MissingNestedTree,
                lambda: list(self.tree.iter_entries_by_dir(recurse_nested=True)),
            )
        self.assertEqual("asub", e.path)

    def test_add_submodule_file(self):
        os.mkdir(".git/modules")
        self.make_branch(".git/modules/asub", format="git-bare")
        os.mkdir("asub")
        with open("asub/.git", "wb") as f:
            f.write(b"gitdir: ../.git/modules/asub\n")
        subtree = _mod_workingtree.WorkingTree.open("asub")
        subtree.commit("Empty commit")
        self.tree.add(["asub"])
        with self.tree.lock_read():
            entry = self.tree.index[b"asub"]
            self.assertEqual(entry.mode, S_IFGITLINK)
        self.assertEqual([], list(subtree.unknowns()))

    def test_flush_keeps_the_index_on_a_write_error(self):
        self.requireFeature(not_running_as_root)
        if not osutils.supports_posix_readonly():
            raise TestNotApplicable("cannot make the control directory read-only")
        self.build_tree(["a"])
        self.tree.add(["a"])
        control = self.tree.control_transport
        index = control.get_bytes("index")
        with self.tree.lock_write():
            osutils.make_readonly(control.local_abspath("."))
            try:
                self.assertRaises(errors.PermissionDenied, self.tree.flush)
            finally:
                osutils.make_writable(control.local_abspath("."))
        self.assertEqual(index, control.get_bytes("index"))

    def test_flush_leaves_the_tree_lock_alone(self):
        self.build_tree(["a"])
        with self.tree.lock_write():
            self.tree.add(["a"])
            self.tree.flush()
            control = self.tree.control_transport
            self.assertTrue(control.has("index.lock"))
            self.assertEqual(
                [], [n for n in control.list_dir(".") if n.endswith(".tmp")]
            )
        self.assertFalse(self.tree.control_transport.has("index.lock"))

    def test_flush_keeps_the_index_mode(self):
        self.addCleanup(os.umask, os.umask(0o022))
        self.build_tree(["a"])
        self.tree.add(["a"])
        control = self.tree.control_transport
        os.chmod(control.local_abspath("index"), 0o600)
        with self.tree.lock_write():
            self.tree.flush()
            self.assertTransportMode(control, "index", 0o600)

    def test_flush_does_not_copy_a_symlink_mode(self):
        self.requireFeature(SymlinkFeature(self.test_dir))
        self.addCleanup(os.umask, os.umask(0o022))
        control = self.tree.control_transport
        index = control.local_abspath("index")
        os.rename(index, index + ".real")
        os.symlink("index.real", index)
        with self.tree.lock_write():
            self.tree.flush()
            self.assertTransportMode(control, "index", 0o644)

    def test_update_basis_by_delta_dir_replaced_by_file(self):
        self.build_tree(["d/", "d/f", "g"])
        self.tree.add(["d", "d/f", "g"])
        revid = self.tree.commit("initial")
        shutil.rmtree("d")
        self.build_tree(["d"])
        file_ie = GitTreeFile(b"git:d", "d", b"TREE_ROOT")
        delta = [
            (None, "d", b"git:d", file_ie),
            ("d", None, b"git:d", None),
            ("d/f", None, b"git:d/f", None),
        ]
        with self.tree.lock_write():
            self.tree.update_basis_by_delta(revid, delta)
            self.assertEqual([b"d", b"g"], sorted(self.tree.index))
        self.assertTrue(self.tree.is_versioned("d"))
        self.assertFalse(self.tree.is_versioned("d/f"))
        self.assertTrue(self.tree.is_versioned("g"))

    def test_update_basis_by_delta_nested_dir_replaced_by_file(self):
        self.build_tree(["d/", "d/sub/", "d/sub/f", "g"])
        self.tree.add(["d", "d/sub", "d/sub/f", "g"])
        revid = self.tree.commit("initial")
        shutil.rmtree("d")
        self.build_tree(["d"])
        file_ie = GitTreeFile(b"git:d", "d", b"TREE_ROOT")
        delta = [
            (None, "d", b"git:d", file_ie),
            ("d", None, b"git:d", None),
            ("d/sub", None, b"git:d/sub", None),
            ("d/sub/f", None, b"git:d/sub/f", None),
        ]
        with self.tree.lock_write():
            self.tree.update_basis_by_delta(revid, delta)
            self.assertEqual([b"d", b"g"], sorted(self.tree.index))
        self.assertTrue(self.tree.is_versioned("d"))
        self.assertFalse(self.tree.is_versioned("d/sub"))
        self.assertFalse(self.tree.is_versioned("d/sub/f"))
        self.assertTrue(self.tree.is_versioned("g"))


class GitWorkingTreeFileTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.tree = self.make_branch_and_tree("actual", format="git")
        self.build_tree_contents(
            [("linked/",), ("linked/.git", "gitdir: ../actual/.git")]
        )
        self.wt = _mod_workingtree.WorkingTree.open("linked")

    def test_add(self):
        self.build_tree(["linked/somefile"])
        self.wt.add(["somefile"])
        self.wt.commit("Add somefile")


class TreeDeltaFromGitChangesTests(TestCase):
    def test_empty(self):
        delta = TreeDelta()
        changes = []
        self.assertEqual(
            delta,
            tree_delta_from_git_changes(changes, (default_mapping, default_mapping)),
        )

    def test_missing(self):
        delta = TreeDelta()
        delta.removed.append(
            TreeChange(
                b"git:a",
                ("a", "a"),
                False,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("a", "a"),
                ("file", None),
                (True, False),
            )
        )
        changes = [
            DulwichTreeChange(
                type="remove",
                old=TreeEntry(b"a", stat.S_IFREG | 0o755, b"a" * 40),
                new=TreeEntry(b"a", 0, b"a" * 40),
            )
        ]
        self.assertEqual(
            delta,
            tree_delta_from_git_changes(changes, (default_mapping, default_mapping)),
        )


class ChangesBetweenGitTreeAndWorkingCopyTests(TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.wt = self.make_branch_and_tree(".", format="git")
        self.store = self.wt.branch.repository._git.object_store

    def expectDelta(
        self,
        expected_changes,
        expected_extras=None,
        want_unversioned=False,
        tree_id=None,
        rename_detector=None,
    ):
        if tree_id is None:
            try:
                tree_id = self.store[self.wt.branch.repository._git.head()].tree
            except KeyError:
                tree_id = None
        with self.wt.lock_read():
            changes, extras = changes_between_git_tree_and_working_copy(
                self.store,
                tree_id,
                self.wt,
                want_unversioned=want_unversioned,
                rename_detector=rename_detector,
            )
            self.assertEqual(expected_changes, list(changes))
        if expected_extras is None:
            expected_extras = set()
        self.assertEqual(set(expected_extras), set(extras))

    def test_unsupported_executable(self):
        self.build_tree(["a"])
        self.wt.add(["a"])
        self.wt.commit("add a")
        os.chmod("a", 0o755)
        self.overrideAttr(self.wt, "_supports_executable", lambda: False)
        self.expectDelta([])

    def test_empty(self):
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="add", old=None, new=TreeEntry(b"", stat.S_IFDIR, Tree().id)
                )
            ]
        )

    def test_added_file(self):
        self.build_tree(["a"])
        self.wt.add(["a"])
        a = Blob.from_string(b"contents of a\n")
        t = Tree()
        t.add(b"a", stat.S_IFREG | 0o644, a.id)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="add", old=None, new=TreeEntry(b"", stat.S_IFDIR, t.id)
                ),
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                ),
            ]
        )

    def test_renamed_file(self):
        self.build_tree(["a"])
        self.wt.add(["a"])
        self.wt.rename_one("a", "b")
        a = Blob.from_string(b"contents of a\n")
        self.store.add_object(a)
        oldt = Tree()
        oldt.add(b"a", stat.S_IFREG | 0o644, a.id)
        self.store.add_object(oldt)
        newt = Tree()
        newt.add(b"b", stat.S_IFREG | 0o644, a.id)
        self.store.add_object(newt)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="delete",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=None,
                ),
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"b", stat.S_IFREG | 0o644, a.id),
                ),
            ],
            tree_id=oldt.id,
        )
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="rename",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"b", stat.S_IFREG | 0o644, a.id),
                ),
            ],
            tree_id=oldt.id,
            rename_detector=RenameDetector(self.store),
        )

    def test_copied_file(self):
        self.build_tree(["a"])
        self.wt.add(["a"])
        self.wt.copy_one("a", "b")
        a = Blob.from_string(b"contents of a\n")
        self.store.add_object(a)
        oldt = Tree()
        oldt.add(b"a", stat.S_IFREG | 0o644, a.id)
        self.store.add_object(oldt)
        newt = Tree()
        newt.add(b"a", stat.S_IFREG | 0o644, a.id)
        newt.add(b"b", stat.S_IFREG | 0o644, a.id)
        self.store.add_object(newt)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"b", stat.S_IFREG | 0o644, a.id),
                ),
            ],
            tree_id=oldt.id,
        )

        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="copy",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"b", stat.S_IFREG | 0o644, a.id),
                ),
            ],
            tree_id=oldt.id,
            rename_detector=RenameDetector(self.store, find_copies_harder=True),
        )
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"b", stat.S_IFREG | 0o644, a.id),
                ),
            ],
            tree_id=oldt.id,
            rename_detector=RenameDetector(self.store, find_copies_harder=False),
        )

    def test_added_unknown_file(self):
        self.build_tree(["a"])
        t = Tree()
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="add", old=None, new=TreeEntry(b"", stat.S_IFDIR, t.id)
                )
            ]
        )
        a = Blob.from_string(b"contents of a\n")
        t = Tree()
        t.add(b"a", stat.S_IFREG | 0o644, a.id)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="add", old=None, new=TreeEntry(b"", stat.S_IFDIR, t.id)
                ),
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                ),
            ],
            [b"a"],
            want_unversioned=True,
        )

    def test_missing_added_file(self):
        self.build_tree(["a"])
        self.wt.add(["a"])
        os.unlink("a")
        Blob.from_string(b"contents of a\n")
        t = Tree()
        t.add(b"a", 0, ZERO_SHA)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="add", old=None, new=TreeEntry(b"", stat.S_IFDIR, t.id)
                ),
                DulwichTreeChange(
                    type="add", old=None, new=TreeEntry(b"a", 0, ZERO_SHA)
                ),
            ],
            [],
        )

    def test_missing_versioned_file(self):
        self.build_tree(["a"])
        self.wt.add(["a"])
        self.wt.commit("")
        os.unlink("a")
        a = Blob.from_string(b"contents of a\n")
        oldt = Tree()
        oldt.add(b"a", stat.S_IFREG | 0o644, a.id)
        newt = Tree()
        newt.add(b"a", 0, ZERO_SHA)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"a", 0, ZERO_SHA),
                ),
            ]
        )

    def test_versioned_replace_by_dir(self):
        self.build_tree(["a"])
        self.wt.add(["a"])
        self.wt.commit("")
        os.unlink("a")
        os.mkdir("a")
        olda = Blob.from_string(b"contents of a\n")
        oldt = Tree()
        oldt.add(b"a", stat.S_IFREG | 0o644, olda.id)
        newt = Tree()
        newa = Tree()
        newt.add(b"a", stat.S_IFDIR, newa.id)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, olda.id),
                    new=TreeEntry(b"a", stat.S_IFDIR, newa.id),
                ),
            ],
            want_unversioned=False,
        )
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, olda.id),
                    new=TreeEntry(b"a", stat.S_IFDIR, newa.id),
                ),
            ],
            want_unversioned=True,
        )

    def test_versioned_dir_replaced_by_file(self):
        self.build_tree(["d/", "d/f"])
        self.wt.add(["d", "d/f"])
        self.wt.commit("")
        shutil.rmtree("d")
        self.build_tree(["d"])
        oldf = Blob.from_string(b"contents of d/f\n")
        oldd = Tree()
        oldd.add(b"f", stat.S_IFREG | 0o644, oldf.id)
        oldt = Tree()
        oldt.add(b"d", stat.S_IFDIR, oldd.id)
        missingd = Tree()
        missingd.add(b"f", 0, ZERO_SHA)
        missingt = Tree()
        missingt.add(b"d", stat.S_IFDIR, missingd.id)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, missingt.id),
                ),
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"d", stat.S_IFDIR, oldd.id),
                    new=TreeEntry(b"d", stat.S_IFDIR, missingd.id),
                ),
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"d/f", stat.S_IFREG | 0o644, oldf.id),
                    new=TreeEntry(b"d/f", 0, ZERO_SHA),
                ),
            ],
            want_unversioned=False,
        )
        newd = Blob.from_string(b"contents of d\n")
        newt = Tree()
        newt.add(b"d", stat.S_IFREG | 0o644, newd.id)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                    new=TreeEntry(b"", stat.S_IFDIR, newt.id),
                ),
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"d", stat.S_IFDIR, oldd.id),
                    new=TreeEntry(b"d", stat.S_IFREG | 0o644, newd.id),
                ),
                DulwichTreeChange(
                    type="delete",
                    old=TreeEntry(b"d/f", stat.S_IFREG | 0o644, oldf.id),
                    new=None,
                ),
            ],
            expected_extras=[b"d"],
            want_unversioned=True,
        )

    def test_versioned_dir_replaced_by_added_file(self):
        self.build_tree(["d/", "d/f"])
        self.wt.add(["d", "d/f"])
        self.wt.commit("")
        shutil.rmtree("d")
        self.build_tree(["d"])
        self.wt.add(["d"])
        oldf = Blob.from_string(b"contents of d/f\n")
        oldd = Tree()
        oldd.add(b"f", stat.S_IFREG | 0o644, oldf.id)
        oldt = Tree()
        oldt.add(b"d", stat.S_IFDIR, oldd.id)
        newd = Blob.from_string(b"contents of d\n")
        newt = Tree()
        newt.add(b"d", stat.S_IFREG | 0o644, newd.id)
        expected = [
            DulwichTreeChange(
                type="modify",
                old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                new=TreeEntry(b"", stat.S_IFDIR, newt.id),
            ),
            DulwichTreeChange(
                type="modify",
                old=TreeEntry(b"d", stat.S_IFDIR, oldd.id),
                new=TreeEntry(b"d", stat.S_IFREG | 0o644, newd.id),
            ),
            DulwichTreeChange(
                type="delete",
                old=TreeEntry(b"d/f", stat.S_IFREG | 0o644, oldf.id),
                new=None,
            ),
        ]
        self.expectDelta(expected, want_unversioned=False)
        self.expectDelta(expected, want_unversioned=True)

    def test_versioned_nested_dir_replaced_by_file(self):
        self.build_tree(["d/", "d/sub/", "d/sub/f"])
        self.wt.add(["d", "d/sub", "d/sub/f"])
        self.wt.commit("")
        shutil.rmtree("d")
        self.build_tree(["d"])
        oldf = Blob.from_string(b"contents of d/sub/f\n")
        oldsub = Tree()
        oldsub.add(b"f", stat.S_IFREG | 0o644, oldf.id)
        oldd = Tree()
        oldd.add(b"sub", stat.S_IFDIR, oldsub.id)
        oldt = Tree()
        oldt.add(b"d", stat.S_IFDIR, oldd.id)
        newd = Blob.from_string(b"contents of d\n")
        newt = Tree()
        newt.add(b"d", stat.S_IFREG | 0o644, newd.id)
        expected = [
            DulwichTreeChange(
                type="modify",
                old=TreeEntry(b"", stat.S_IFDIR, oldt.id),
                new=TreeEntry(b"", stat.S_IFDIR, newt.id),
            ),
            DulwichTreeChange(
                type="modify",
                old=TreeEntry(b"d", stat.S_IFDIR, oldd.id),
                new=TreeEntry(b"d", stat.S_IFREG | 0o644, newd.id),
            ),
            DulwichTreeChange(
                type="delete",
                old=TreeEntry(b"d/sub", stat.S_IFDIR, oldsub.id),
                new=None,
            ),
            DulwichTreeChange(
                type="delete",
                old=TreeEntry(b"d/sub/f", stat.S_IFREG | 0o644, oldf.id),
                new=None,
            ),
        ]
        self.expectDelta(expected, expected_extras=[b"d"], want_unversioned=True)
        self.wt.add(["d"])
        self.expectDelta(expected, want_unversioned=False)

    def test_extra(self):
        self.build_tree(["a"])
        newa = Blob.from_string(b"contents of a\n")
        newt = Tree()
        newt.add(b"a", stat.S_IFREG | 0o644, newa.id)
        self.expectDelta(
            [
                DulwichTreeChange(
                    type="add", old=None, new=TreeEntry(b"", stat.S_IFDIR, newt.id)
                ),
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, newa.id),
                ),
            ],
            [b"a"],
            want_unversioned=True,
        )

    def test_submodule(self):
        self.subtree = self.make_branch_and_tree("a", format="git")
        a = Blob.from_string(b"irrelevant\n")
        self.build_tree_contents([("a/.git/HEAD", a.id)])
        with self.wt.lock_tree_write():
            (index, _index_path) = self.wt._lookup_index(b"a")
            index[b"a"] = IndexEntry(0, 0, 0, 0, S_IFGITLINK, 0, 0, 0, a.id)
            self.wt._index_dirty = True
        t = Tree()
        t.add(b"a", S_IFGITLINK, a.id)
        self.store.add_object(t)
        self.expectDelta([], tree_id=t.id)

    def test_submodule_not_checked_out(self):
        a = Blob.from_string(b"irrelevant\n")
        with self.wt.lock_tree_write():
            (index, _index_path) = self.wt._lookup_index(b"a")
            index[b"a"] = IndexEntry(0, 0, 0, 0, S_IFGITLINK, 0, 0, 0, a.id)
            self.wt._index_dirty = True
        os.mkdir(self.wt.abspath("a"))
        t = Tree()
        t.add(b"a", S_IFGITLINK, a.id)
        self.store.add_object(t)
        self.expectDelta([], tree_id=t.id)
