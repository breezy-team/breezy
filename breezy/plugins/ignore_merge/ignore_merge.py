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

"""Merge logic for ignore_merge plugin."""

from ... import merge


class IgnoreMerger(merge.ConfigurableFileMerger):
    """Union-merge .bzrignore / .gitignore files.

    Lines added on either side are both kept; existing lines in the
    base are kept only if they survive in both sides.  Deduplication
    preserves first-seen order so unrelated reorderings don't
    reshuffle an existing file.
    """

    name_prefix = "ignore"
    default_files = [".bzrignore", ".gitignore"]

    def merge_text(self, params):
        """Merge the lines from both sides."""
        base = _split_lines(params.base_lines)
        this = _split_lines(params.this_lines)
        other = _split_lines(params.other_lines)

        deleted_in_this = set(base) - set(this)
        deleted_in_other = set(base) - set(other)
        deleted = deleted_in_this | deleted_in_other

        seen = set()
        result = []
        # Preserve ``this``'s existing order.
        for line in this:
            if line in deleted or line in seen:
                continue
            seen.add(line)
            result.append(line)
        # Append anything ``other`` adds that wasn't in ``this``.
        for line in other:
            if line in deleted or line in seen:
                continue
            seen.add(line)
            result.append(line)

        if result and not result[-1].endswith((b"\n", b"\r")):
            result[-1] = result[-1] + b"\n"
        return "success", result


def _split_lines(lines):
    """Flatten iterable of byte chunks into a list of line bytes."""
    joined = b"".join(lines)
    if not joined:
        return []
    return joined.splitlines(keepends=True)
