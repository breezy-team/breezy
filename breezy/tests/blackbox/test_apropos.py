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

"""Black-box tests for 'brz apropos'."""

from breezy.tests import TestCaseWithTransport


class TestApropos(TestCaseWithTransport):

    def test_finds_command_by_name(self):
        out, _err = self.run_bzr(["apropos", "commit"])
        self.assertContainsRe(out, r"(?m)^commit\b")

    def test_finds_command_by_summary(self):
        out, _err = self.run_bzr(["apropos", "working tree"])
        self.assertContainsRe(out, r"(?m)^(diff|update|revert)\b")

    def test_no_match_exits_nonzero(self):
        _out, _err = self.run_bzr(
            ["apropos", "zzznotamatch"], retcode=1
        )

    def test_regex_prefix(self):
        out, _err = self.run_bzr(["apropos", "RE:^(ci|commit)$"])
        self.assertContainsRe(out, r"(?m)^commit\b")
