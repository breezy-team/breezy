# Copyright (C) 2009, 2010, 2011 Canonical Ltd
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

"""Tests for breezy.clean_tree module."""

import errno
import os
import shutil
import sys

from .. import tests, ui
from ..clean_tree import clean_tree, iter_deletables
from ..controldir import ControlDir
from ..osutils import supports_symlinks
from . import TestCaseInTempDir


class TestCleanTree(TestCaseInTempDir):
    """Test cases for clean_tree functionality."""

    def test_symlinks(self):
        """Test that clean_tree handles symlinks safely without following them."""
        if supports_symlinks(self.test_dir) is False:
            return
        os.mkdir("branch")
        ControlDir.create_standalone_workingtree("branch")
        os.symlink(os.path.realpath("no-die-please"), "branch/die-please")
        os.mkdir("no-die-please")
        self.assertPathExists("branch/die-please")
        os.mkdir("no-die-please/child")

        clean_tree("branch", unknown=True, no_prompt=True)
        self.assertPathExists("no-die-please")
        self.assertPathExists("no-die-please/child")

    def test_iter_deletable(self):
        """Files are selected for deletion appropriately."""
        os.mkdir("branch")
        tree = ControlDir.create_standalone_workingtree("branch")
        transport = tree.controldir.root_transport
        transport.put_bytes(".bzrignore", b"*~\n*.pyc\n.bzrignore\n")
        transport.put_bytes("file.BASE", b"contents")
        with tree.lock_write():
            self.assertEqual(len(list(iter_deletables(tree, unknown=True))), 1)
            transport.put_bytes("file", b"contents")
            transport.put_bytes("file~", b"contents")
            transport.put_bytes("file.pyc", b"contents")
            dels = sorted([r for a, r in iter_deletables(tree, unknown=True)])
            self.assertEqual(["file", "file.BASE"], dels)

            dels = [r for a, r in iter_deletables(tree, detritus=True)]
            self.assertEqual(sorted(["file~", "file.BASE"]), dels)

            dels = [r for a, r in iter_deletables(tree, ignored=True)]
            self.assertEqual(sorted(["file~", "file.pyc", ".bzrignore"]), dels)

            dels = [r for a, r in iter_deletables(tree, unknown=False)]
            self.assertEqual([], dels)

    def test_delete_items_warnings(self):
        """Ensure delete_items issues warnings on EACCES. (bug #430785)."""

        def _dummy_unlink(path):
            """unlink() files other than files named '0foo'."""
            if path.endswith("0foo"):
                # Simulate 'permission denied' error.
                # This should show up as a warning for the
                # user.
                raise PermissionError()

        def _dummy_rmtree(path, ignore_errors=False, onerror=None):
            """Call user supplied error handler onerror."""
            # Indicate failure in removing 'path' if path is subdir0
            # We later check to ensure that this is indicated
            # to the user as a warning. We raise OSError to construct
            # proper excinfo that needs to be passed to onerror
            try:
                raise PermissionError
            except PermissionError:
                excinfo = sys.exc_info()
                function = os.remove
                if "subdir0" not in path:
                    # onerror should show warning only for os.remove
                    # error. For any other failures the error should
                    # be shown to the user.
                    function = os.listdir
                onerror(function=function, path=path, excinfo=excinfo)

        self.overrideAttr(os, "unlink", _dummy_unlink)
        self.overrideAttr(shutil, "rmtree", _dummy_rmtree)
        ui.ui_factory = tests.TestUIFactory()
        stderr = ui.ui_factory.stderr

        ControlDir.create_standalone_workingtree(".")
        self.build_tree(["0foo", "1bar", "2baz", "subdir0/"])
        clean_tree(".", unknown=True, no_prompt=True)
        self.assertContainsRe(stderr.getvalue(), "bzr: warning: unable to remove.*0foo")
        self.assertContainsRe(
            stderr.getvalue(), "bzr: warning: unable to remove.*subdir0"
        )

        # Ensure that error other than EACCES during os.remove are
        # not turned into warnings.
        self.build_tree(["subdir1/"])
        self.assertRaises(
            PermissionError, clean_tree, ".", unknown=True, no_prompt=True
        )

    def test_clean_tree_read_only_file(self):
        """Only force mode retries deletion of a write-protected file.

        The retry simulates the Windows semantics where ``os.unlink``
        refuses to remove a read-only file until it is chmod'ed writable.
        """
        ControlDir.create_standalone_workingtree(".")
        self.build_tree_contents([("ro-file", b"content")])

        real_unlink = os.unlink
        real_chmod = os.chmod
        chmods = []

        def readonly_unlink(path, **kwargs):
            # Simulate Windows: refuse to delete if we haven't chmod'ed it.
            if path.endswith("ro-file") and "ro-file" not in chmods:
                raise OSError(errno.EACCES, "read-only", path)
            return real_unlink(path, **kwargs)

        def record_chmod(path, mode):
            if path.endswith("ro-file"):
                chmods.append("ro-file")
            return real_chmod(path, mode)

        self.overrideAttr(os, "unlink", readonly_unlink)
        self.overrideAttr(os, "chmod", record_chmod)
        clean_tree(".", unknown=True, no_prompt=True)
        self.assertPathExists("ro-file")
        self.assertEqual([], chmods)
        self.run_bzr("clean-tree --force --dry-run")
        self.assertPathExists("ro-file")
        self.assertEqual([], chmods)
        self.run_bzr("clean-tree --force")
        self.assertPathDoesNotExist("ro-file")
        self.assertEqual(["ro-file"], chmods)

        chmods.clear()
        self.build_tree(["nested/", "nested/ro-file"])
        self.run_bzr("clean-tree --force")
        self.assertPathDoesNotExist("nested")
        self.assertEqual(["ro-file"], chmods)
