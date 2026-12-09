# Copyright (C) 2008, 2009, 2010, 2016 Canonical Ltd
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


"""Black-box tests for 'brz modified', which shows modified files."""

from breezy.tests import TestCaseWithTransport


class TestModified(TestCaseWithTransport):
    def test_modified(self):
        """Test that 'modified' command reports modified files."""
        self._test_modified("a", "a")

    def test_modified_with_spaces(self):
        """Test that 'modified' command reports filenames with spaces verbatim."""
        self._test_modified("a filename with spaces", "a filename with spaces")

    def test_modified_shell_chars_not_quoted(self):
        """Filenames with ``+``, ``#`` etc. are printed verbatim.

        ``brz modified`` is newline-separated by design; use ``--null`` for
        shell-safe output.
        """
        self._test_modified("20_memtest86+", "20_memtest86+")

    def _test_modified(self, name, output):
        def check_modified(expected, null=False):
            command = "modified"
            if null:
                command += " --null"
            out, err = self.run_bzr(command)
            self.assertEqual(out, expected)
            self.assertEqual(err, "")

        # in empty directory, nothing modified
        tree = self.make_branch_and_tree(".")
        check_modified("")

        # with unknown file, still nothing modified
        self.build_tree_contents([(name, b"contents of %s\n" % (name.encode("utf-8")))])
        check_modified("")

        # after add, not modified
        tree.add(name)
        check_modified("")

        # after commit, not modified
        tree.commit(message="add {}".format(output))
        check_modified("")

        # modify the file
        self.build_tree_contents([(name, b"changed\n")])
        check_modified(output + "\n")

        # check null seps - use the unquoted raw name here
        check_modified(name + "\0", null=True)

        # now commit the file and it's no longer modified
        tree.commit(message="modified {}".format(name))
        check_modified("")

    def test_modified_directory(self):
        """Test --directory option."""
        tree = self.make_branch_and_tree("a")
        self.build_tree(["a/README"])
        tree.add("README")
        tree.commit("r1")
        self.build_tree_contents([("a/README", b"changed\n")])
        out, _err = self.run_bzr(["modified", "--directory=a"])
        self.assertEqual("README\n", out)

    def test_modified_with_revision(self):
        """'brz modified -r N' compares against revision N rather than basis."""
        tree = self.make_branch_and_tree(".")
        self.build_tree_contents([("a", b"one\n")])
        tree.add("a")
        tree.commit("r1")
        self.build_tree_contents([("a", b"two\n")])
        tree.commit("r2")
        # No change against basis.
        out, _err = self.run_bzr("modified")
        self.assertEqual("", out)
        # Against revision 1 there's a difference.
        out, _err = self.run_bzr("modified -r 1")
        self.assertEqual("a\n", out)

    def test_modified_rejects_range_revision(self):
        tree = self.make_branch_and_tree(".")
        self.build_tree_contents([("a", b"one\n")])
        tree.add("a")
        tree.commit("r1")
        _out, err = self.run_bzr("modified -r 1..2", retcode=3)
        self.assertContainsRe(err, "exactly one revision")
