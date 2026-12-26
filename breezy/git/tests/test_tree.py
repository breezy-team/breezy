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


"""Tests for breezy.git.tests."""

import stat

from dulwich.diff_tree import TreeChange as DulwichTreeChange
from dulwich.objects import ZERO_SHA, Blob, Tree, TreeEntry

from breezy.bzr.inventorytree import InventoryTreeChange as TreeChange
from breezy.delta import TreeDelta
from breezy.errors import PathsNotVersionedError
from breezy.git.mapping import default_mapping
from breezy.git.tree import changes_from_git_changes, tree_delta_from_git_changes
from breezy.tests import TestCase, TestCaseWithTransport
from breezy.workingtree import WorkingTree

REG_MODE = stat.S_IFREG | 0o644


class ChangesFromGitChangesTests(TestCase):
    def setUp(self):
        super().setUp()
        self.maxDiff = None
        self.mapping = default_mapping

    def transform(
        self,
        changes,
        specific_files=None,
        include_unchanged=False,
        source_extras=None,
        target_extras=None,
    ):
        return list(
            changes_from_git_changes(
                changes,
                self.mapping,
                specific_files=specific_files,
                include_unchanged=include_unchanged,
                source_extras=source_extras,
                target_extras=target_extras,
            )
        )

    def test_empty(self):
        self.assertEqual([], self.transform([]))

    def test_modified(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"b")
        self.assertEqual(
            [
                TreeChange(
                    b"git:a",
                    ("a", "a"),
                    True,
                    (True, True),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("a", "a"),
                    ("file", "file"),
                    (False, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="modify",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    )
                ]
            ),
        )

    def test_kind_changed(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"target")
        self.assertEqual(
            [
                TreeChange(
                    b"git:a",
                    ("a", "a"),
                    True,
                    (True, True),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("a", "a"),
                    ("file", "symlink"),
                    (False, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="modify",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                        new=TreeEntry(b"a", stat.S_IFLNK, b.id),
                    )
                ]
            ),
        )

    def test_dir_replaced_by_file(self):
        oldf = Blob.from_string(b"f")
        oldd = Tree()
        oldd.add(b"f", REG_MODE, oldf.id)
        newd = Blob.from_string(b"d")
        changes = [
            DulwichTreeChange(
                type="delete",
                old=TreeEntry(b"d", stat.S_IFDIR, oldd.id),
                new=None,
            ),
            DulwichTreeChange(
                type="delete",
                old=TreeEntry(b"d/f", REG_MODE, oldf.id),
                new=None,
            ),
            DulwichTreeChange(
                type="add",
                old=None,
                new=TreeEntry(b"d", REG_MODE, newd.id),
            ),
        ]
        self.assertEqual(
            [
                TreeChange(
                    b"git:d",
                    ("d", None),
                    True,
                    (True, False),
                    (b"TREE_ROOT", None),
                    ("d", None),
                    ("directory", None),
                    (False, None),
                    False,
                ),
                TreeChange(
                    b"git:d/f",
                    ("d/f", None),
                    True,
                    (True, False),
                    (b"git:d", None),
                    ("f", None),
                    ("file", None),
                    (False, None),
                    False,
                ),
                TreeChange(
                    b"git:d",
                    (None, "d"),
                    True,
                    (False, True),
                    (None, b"TREE_ROOT"),
                    (None, "d"),
                    (None, "file"),
                    (None, False),
                    False,
                ),
            ],
            self.transform(changes),
        )
        self.assertEqual(
            [
                TreeChange(
                    b"git:d",
                    ("d", None),
                    True,
                    (True, False),
                    (b"TREE_ROOT", None),
                    ("d", None),
                    ("directory", None),
                    (False, None),
                    False,
                ),
                TreeChange(
                    b"git:d/f",
                    ("d/f", None),
                    True,
                    (True, False),
                    (b"git:d", None),
                    ("f", None),
                    ("file", None),
                    (False, None),
                    False,
                ),
                TreeChange(
                    None,
                    (None, "d"),
                    True,
                    (False, False),
                    (None, b"TREE_ROOT"),
                    (None, "d"),
                    (None, "file"),
                    (None, False),
                    False,
                ),
            ],
            self.transform(changes, target_extras={b"d"}),
        )

    def test_rename_no_changes(self):
        a = Blob.from_string(b"a")
        self.assertEqual(
            [
                TreeChange(
                    b"git:old",
                    ("old", "a"),
                    False,
                    (True, True),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("old", "a"),
                    ("file", "file"),
                    (False, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="rename",
                        old=TreeEntry(b"old", stat.S_IFREG | 0o644, a.id),
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    )
                ]
            ),
        )

    def test_rename_and_modify(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"b")
        self.assertEqual(
            [
                TreeChange(
                    b"git:a",
                    ("a", "b"),
                    True,
                    (True, True),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("a", "b"),
                    ("file", "file"),
                    (False, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="rename",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                        new=TreeEntry(b"b", stat.S_IFREG | 0o644, b.id),
                    )
                ]
            ),
        )

    def test_copy_no_changes(self):
        a = Blob.from_string(b"a")
        self.assertEqual(
            [
                TreeChange(
                    b"git:a",
                    ("old", "a"),
                    False,
                    (True, True),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("old", "a"),
                    ("file", "file"),
                    (False, False),
                    True,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="copy",
                        old=TreeEntry(b"old", stat.S_IFREG | 0o644, a.id),
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    )
                ]
            ),
        )

    def test_copy_and_modify(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"b")
        self.assertEqual(
            [
                TreeChange(
                    b"git:b",
                    ("a", "b"),
                    True,
                    (True, True),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("a", "b"),
                    ("file", "file"),
                    (False, False),
                    True,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="copy",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                        new=TreeEntry(b"b", stat.S_IFREG | 0o644, b.id),
                    )
                ]
            ),
        )

    def test_add(self):
        b = Blob.from_string(b"b")
        self.assertEqual(
            [
                TreeChange(
                    b"git:a",
                    (None, "a"),
                    True,
                    (False, True),
                    (None, b"TREE_ROOT"),
                    (None, "a"),
                    (None, "file"),
                    (None, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="add",
                        old=None,
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    )
                ]
            ),
        )

    def test_delete(self):
        b = Blob.from_string(b"b")
        self.assertEqual(
            [
                TreeChange(
                    b"git:a",
                    ("a", None),
                    True,
                    (True, False),
                    (b"TREE_ROOT", None),
                    ("a", None),
                    ("file", None),
                    (False, None),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="remove",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                        new=None,
                    )
                ]
            ),
        )

    def test_unchanged(self):
        b = Blob.from_string(b"b")
        self.assertEqual(
            [
                TreeChange(
                    b"git:a",
                    ("a", "a"),
                    False,
                    (True, True),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("a", "a"),
                    ("file", "file"),
                    (False, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="unchanged",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    )
                ],
                include_unchanged=True,
            ),
        )
        self.assertEqual(
            [],
            self.transform(
                [
                    DulwichTreeChange(
                        type="unchanged",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    )
                ],
                include_unchanged=False,
            ),
        )

    def test_unversioned(self):
        b = Blob.from_string(b"b")
        self.assertEqual(
            [
                TreeChange(
                    None,
                    (None, "a"),
                    True,
                    (False, False),
                    (None, b"TREE_ROOT"),
                    (None, "a"),
                    (None, "file"),
                    (None, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="add",
                        old=None,
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    )
                ],
                target_extras={b"a"},
            ),
        )
        self.assertEqual(
            [
                TreeChange(
                    None,
                    ("a", "a"),
                    False,
                    (False, False),
                    (b"TREE_ROOT", b"TREE_ROOT"),
                    ("a", "a"),
                    ("file", "file"),
                    (False, False),
                    False,
                )
            ],
            self.transform(
                [
                    DulwichTreeChange(
                        type="add",
                        old=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                        new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    )
                ],
                source_extras={b"a"},
                target_extras={b"a"},
            ),
        )


class DeltaFromGitChangesTests(TestCase):
    def setUp(self):
        super().setUp()
        self.maxDiff = None
        self.mapping = default_mapping

    def transform(
        self,
        changes,
        specific_files=None,
        require_versioned=False,
        include_root=False,
        source_extras=None,
        target_extras=None,
    ):
        return tree_delta_from_git_changes(
            changes,
            (self.mapping, self.mapping),
            specific_files=specific_files,
            require_versioned=require_versioned,
            include_root=include_root,
            source_extras=source_extras,
            target_extras=target_extras,
        )

    def test_empty(self):
        self.assertEqual(TreeDelta(), self.transform([]))

    def test_modified(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"b")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.modified.append(
            TreeChange(
                b"git:a",
                ("a", "a"),
                True,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("a", "a"),
                ("file", "file"),
                (False, False),
                False,
            )
        )
        self.assertEqual(expected_delta, delta)

    def test_rename_no_changes(self):
        a = Blob.from_string(b"a")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="rename",
                    old=TreeEntry(b"old", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.renamed.append(
            TreeChange(
                b"git:old",
                ("old", "a"),
                False,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("old", "a"),
                ("file", "file"),
                (False, False),
                False,
            )
        )
        self.assertEqual(expected_delta, delta)

    def test_rename_and_modify(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"b")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="rename",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"b", stat.S_IFREG | 0o644, b.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.renamed.append(
            TreeChange(
                b"git:a",
                ("a", "b"),
                True,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("a", "b"),
                ("file", "file"),
                (False, False),
                False,
            )
        )
        self.assertEqual(delta, expected_delta)

    def test_copy_no_changes(self):
        a = Blob.from_string(b"a")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="copy",
                    old=TreeEntry(b"old", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.copied.append(
            TreeChange(
                b"git:a",
                ("old", "a"),
                False,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("old", "a"),
                ("file", "file"),
                (False, False),
                True,
            )
        )
        self.assertEqual(expected_delta, delta)

    def test_copy_and_modify(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"b")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="copy",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"b", stat.S_IFREG | 0o644, b.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.copied.append(
            TreeChange(
                b"git:b",
                ("a", "b"),
                True,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("a", "b"),
                ("file", "file"),
                (False, False),
                True,
            )
        )
        self.assertEqual(expected_delta, delta)

    def test_add(self):
        b = Blob.from_string(b"b")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.added.append(
            TreeChange(
                b"git:a",
                (None, "a"),
                True,
                (False, True),
                (None, b"TREE_ROOT"),
                (None, "a"),
                (None, "file"),
                (None, False),
                False,
            )
        )
        self.assertEqual(delta, expected_delta)

    def test_delete(self):
        b = Blob.from_string(b"b")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="remove",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    new=None,
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.removed.append(
            TreeChange(
                b"git:a",
                ("a", None),
                True,
                (True, False),
                (b"TREE_ROOT", None),
                ("a", None),
                ("file", None),
                (False, None),
                False,
            )
        )
        self.assertEqual(delta, expected_delta)

    def test_unchanged(self):
        b = Blob.from_string(b"b")
        self.transform(
            [
                DulwichTreeChange(
                    type="unchanged",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.unchanged.append(
            TreeChange(
                b"git:a",
                ("a", "a"),
                False,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("a", "a"),
                ("file", "file"),
                (False, False),
                False,
            )
        )

    def test_unversioned(self):
        b = Blob.from_string(b"b")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                )
            ],
            target_extras={b"a"},
        )
        expected_delta = TreeDelta()
        expected_delta.unversioned.append(
            TreeChange(
                None,
                (None, "a"),
                True,
                (False, False),
                (None, b"TREE_ROOT"),
                (None, "a"),
                (None, "file"),
                (None, False),
                False,
            )
        )
        self.assertEqual(delta, expected_delta)
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="add",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                    new=TreeEntry(b"a", stat.S_IFREG | 0o644, b.id),
                )
            ],
            source_extras={b"a"},
            target_extras={b"a"},
        )
        expected_delta = TreeDelta()
        expected_delta.unversioned.append(
            TreeChange(
                None,
                ("a", "a"),
                False,
                (False, False),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("a", "a"),
                ("file", "file"),
                (False, False),
                False,
            )
        )
        self.assertEqual(delta, expected_delta)

    def test_kind_change(self):
        a = Blob.from_string(b"a")
        b = Blob.from_string(b"target")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="modify",
                    old=TreeEntry(b"a", stat.S_IFREG | 0o644, a.id),
                    new=TreeEntry(b"a", stat.S_IFLNK, b.id),
                )
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.kind_changed.append(
            TreeChange(
                b"git:a",
                ("a", "a"),
                True,
                (True, True),
                (b"TREE_ROOT", b"TREE_ROOT"),
                ("a", "a"),
                ("file", "symlink"),
                (False, False),
                False,
            )
        )
        self.assertEqual(expected_delta, delta)

    def test_ephemeral_missing_entry_ignored(self):
        oldf = Blob.from_string(b"f")
        delta = self.transform(
            [
                DulwichTreeChange(
                    type="delete",
                    old=TreeEntry(b"d/f", REG_MODE, oldf.id),
                    new=None,
                ),
                DulwichTreeChange(
                    type="add",
                    old=None,
                    new=TreeEntry(b"d/f", 0, ZERO_SHA),
                ),
            ]
        )
        expected_delta = TreeDelta()
        expected_delta.removed.append(
            TreeChange(
                b"git:d/f",
                ("d/f", None),
                True,
                (True, False),
                (b"git:d", None),
                ("f", None),
                ("file", None),
                (False, None),
                False,
            )
        )
        self.assertEqual(expected_delta, delta)


class FindRelatedPathsAcrossTrees(TestCaseWithTransport):
    def test_none(self):
        self.make_branch_and_tree("t1", format="git")
        wt = WorkingTree.open("t1")
        self.assertIs(None, wt.find_related_paths_across_trees(None))

    def test_empty(self):
        self.make_branch_and_tree("t1", format="git")
        wt = WorkingTree.open("t1")
        self.assertEqual([], list(wt.find_related_paths_across_trees([])))

    def test_directory(self):
        self.make_branch_and_tree("t1", format="git")
        wt = WorkingTree.open("t1")
        self.build_tree(["t1/dir/", "t1/dir/file"])
        wt.add(["dir", "dir/file"])
        self.assertEqual(
            ["dir/file"], list(wt.find_related_paths_across_trees(["dir/file"]))
        )
        self.assertEqual(["dir"], list(wt.find_related_paths_across_trees(["dir"])))

    def test_empty_directory(self):
        self.make_branch_and_tree("t1", format="git")
        wt = WorkingTree.open("t1")
        self.build_tree(["t1/dir/"])
        wt.add(["dir"])
        self.assertEqual(["dir"], list(wt.find_related_paths_across_trees(["dir"])))
        self.assertRaises(
            PathsNotVersionedError, wt.find_related_paths_across_trees, ["dir/file"]
        )

    def test_missing(self):
        self.make_branch_and_tree("t1", format="git")
        wt = WorkingTree.open("t1")
        self.assertRaises(
            PathsNotVersionedError, wt.find_related_paths_across_trees, ["file"]
        )

    def test_not_versioned(self):
        self.make_branch_and_tree("t1", format="git")
        self.make_branch_and_tree("t2", format="git")
        wt1 = WorkingTree.open("t1")
        wt2 = WorkingTree.open("t2")
        self.build_tree(["t1/file"])
        self.build_tree(["t2/file"])
        self.assertRaises(
            PathsNotVersionedError, wt1.find_related_paths_across_trees, ["file"], [wt2]
        )

    def test_single(self):
        self.make_branch_and_tree("t1", format="git")
        wt = WorkingTree.open("t1")
        self.build_tree(["t1/file"])
        wt.add("file")
        self.assertEqual(["file"], list(wt.find_related_paths_across_trees(["file"])))
