# Copyright (C) 2006 Canonical Ltd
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


"""Black-box tests for running brz outside of a working tree."""

import tempfile

from breezy import commands, errors, osutils, plugin, tests
from breezy.controldir import ControlDir


class TestOutsideWT(tests.ChrootedTestCase):
    """Test that brz gives proper errors outside of a working tree."""

    def _make_tmp_dir_outside_any_branch(self):
        """Make a scratch directory and skip if Breezy finds a control directory."""
        # Watch out for tricky test dir (on OSX /tmp -> /private/tmp).
        tmp_dir = osutils.realpath(tempfile.mkdtemp())
        self.addCleanup(osutils.rmtree, tmp_dir)
        # Register the format probers that brz loads when running a command.
        commands._register_builtin_commands()
        plugin.load_plugins()
        # Both this probe and the commands under test can search up to the root.
        self.permit_url("file:///")
        try:
            control_dir, _ = ControlDir.open_containing(tmp_dir)
        except errors.NotBranchError:
            return tmp_dir
        except (errors.UnknownFormatError, errors.UnsupportedFormatError) as exc:
            self.skipTest(f"Cannot probe for a containing control directory: {exc}")
        self.skipTest(
            f"Temporary directory is inside {control_dir.root_transport.base}"
        )

    def test_cwd_log(self):
        tmp_dir = self._make_tmp_dir_outside_any_branch()
        _out, err = self.run_bzr("log", retcode=3, working_dir=tmp_dir)
        self.assertEqual('brz: ERROR: Not a branch: "{}/".\n'.format(tmp_dir), err)

    def test_url_log(self):
        url = self.get_readonly_url() + "subdir/"
        _out, err = self.run_bzr(["log", url], retcode=3)
        self.assertEqual('brz: ERROR: Not a branch: "{}".\n'.format(url), err)

    def test_diff_outside_tree(self):
        tree = self.make_branch_and_tree("branch1")
        tree.commit("nothing")
        tree.commit("nothing")
        tmp_dir = self._make_tmp_dir_outside_any_branch()
        expected_error = 'brz: ERROR: Not a branch: "{}/branch2/".\n'.format(tmp_dir)
        # -r X..Y
        out, err = self.run_bzr(
            "diff -r revno:2:branch2..revno:1", retcode=3, working_dir=tmp_dir
        )
        self.assertEqual("", out)
        self.assertEqual(expected_error, err)
        # -r X
        out, err = self.run_bzr(
            "diff -r revno:2:branch2", retcode=3, working_dir=tmp_dir
        )
        self.assertEqual("", out)
        self.assertEqual(expected_error, err)
        # -r X..
        out, err = self.run_bzr(
            "diff -r revno:2:branch2..", retcode=3, working_dir=tmp_dir
        )
        self.assertEqual("", out)
        self.assertEqual(expected_error, err)
        # no -r at all.
        out, err = self.run_bzr("diff", retcode=3, working_dir=tmp_dir)
        self.assertEqual("", out)
        self.assertEqual('brz: ERROR: Not a branch: "{}/".\n'.format(tmp_dir), err)
