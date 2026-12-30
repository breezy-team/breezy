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

"""Tests for ``Repository.is_empty``."""

from .. import tests


class TestRepositoryIsEmpty(tests.TestCaseWithTransport):
    def test_is_empty_fresh(self):
        tree = self.make_branch_and_tree(".")
        self.assertTrue(tree.branch.repository.is_empty())

    def test_is_empty_after_commit(self):
        tree = self.make_branch_and_tree(".")
        tree.commit("first")
        self.assertFalse(tree.branch.repository.is_empty())
