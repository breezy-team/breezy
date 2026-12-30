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

from breezy.doc_generate.autodoc_man import man_escape
from breezy.tests import TestCase


class TestManEscape(TestCase):
    def test_apostrophe(self):
        self.assertEqual("don\\*(Aqt", man_escape("don't"))

    def test_backtick(self):
        self.assertEqual("\\*(Aqhi\\*(Aq", man_escape("`hi`"))

    def test_double_backtick_no_double_escape(self):
        """``…`` must not leave literal backslashes in the output."""
        self.assertEqual(
            "\\*(Aq\\*(Aqbrz help hooks\\*(Aq\\*(Aq",
            man_escape("``brz help hooks``"),
        )

    def test_hyphen(self):
        self.assertEqual("a\\-b", man_escape("a-b"))

    def test_backslash(self):
        self.assertEqual("a\\\\b", man_escape("a\\b"))
