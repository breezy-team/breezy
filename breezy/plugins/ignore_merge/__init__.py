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

"""Union-merge hook for ``.bzrignore`` and ``.gitignore`` files.

Both halves of a merge are typically just adding new patterns; the
line-based merger resolves that as a conflict whenever both sides
grew the file.  Union the two sides instead, preserving order and
deduplicating repeated patterns.
"""

from ... import version_info  # noqa: F401
from ...merge import per_file_merger_registry


per_file_merger_registry.register_lazy(
    "ignore", __name__ + ".ignore_merge", "IgnoreMerger"
)


def test_suite():
    from . import tests

    return tests.test_suite()
