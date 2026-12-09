# Copyright (C) 2018 Breezy Developers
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

"""Export trees to tarballs, zipfiles, etc."""

from collections.abc import Iterator
from typing import cast

from .. import errors, registry


class ArchiveFormatInfo:
    """Information about an archive format."""

    def __init__(self, extensions):
        """Initialize ArchiveFormatInfo.

        Args:
            extensions: List of file extensions for this archive format.
        """
        self.extensions = extensions


class ArchiveFormatRegistry(registry.Registry):
    """Registry of archive formats."""

    def __init__(self):
        """Initialize the archive format registry."""
        self._extension_map = {}
        super().__init__()

    @property
    def extensions(self):
        """Get all registered file extensions.

        Returns:
            Keys of the extension map.
        """
        return self._extension_map.keys()

    def register(self, key, factory, extensions, help=None):
        """Register an archive format."""
        registry.Registry.register(
            self, key, factory, help, ArchiveFormatInfo(extensions)
        )
        self._register_extensions(key, extensions)

    def register_lazy(self, key, module_name, member_name, extensions, help=None):
        """Register an archive format lazily.

        Args:
            key: Unique identifier for the format.
            module_name: Name of the module containing the format.
            member_name: Name of the format class/function in the module.
            extensions: List of file extensions for this format.
            help: Optional help text for the format.
        """
        registry.Registry.register_lazy(
            self, key, module_name, member_name, help, ArchiveFormatInfo(extensions)
        )
        self._register_extensions(key, extensions)

    def _register_extensions(self, name, extensions):
        for ext in extensions:
            self._extension_map[ext] = name

    def get_format_from_filename(self, filename):
        """Determine the archive format from an extension.

        :param filename: Filename to guess from
        :return: A format name, or None
        """
        for ext, format in self._extension_map.items():
            if filename.endswith(ext):
                return format
        else:
            return None


def create_archive(
    format,
    tree,
    name,
    root=None,
    subdir=None,
    force_mtime=None,
    recurse_nested=False,
    exclude=None,
) -> Iterator[bytes]:
    """Create an archive of the specified format.

    Args:
        format: The archive format to use.
        tree: The tree to archive.
        name: The name for the archive.
        root: Optional root directory.
        subdir: Optional subdirectory to archive.
        force_mtime: Optional modification time to force.
        recurse_nested: Whether to recurse into nested trees.

    Returns:
        Iterator yielding archive data as bytes.

    Raises:
        NoSuchExportFormat: If the specified format is not supported.
    """
    try:
        archive_fn = format_registry.get(format)
    except KeyError as exc:
        raise errors.NoSuchExportFormat(format) from exc
    return cast(
        "Iterator[bytes]",
        archive_fn(
            tree,
            name,
            root=root,
            subdir=subdir,
            force_mtime=force_mtime,
            recurse_nested=recurse_nested,
            exclude=exclude,
        ),
    )


format_registry = ArchiveFormatRegistry()
format_registry.register_lazy(
    "tar",
    "breezy.archive.tar",
    "plain_tar_generator",
    [".tar"],
)
format_registry.register_lazy(
    "tgz", "breezy.archive.tar", "tgz_generator", [".tar.gz", ".tgz"]
)
format_registry.register_lazy(
    "tbz2", "breezy.archive.tar", "tbz_generator", [".tar.bz2", ".tbz2"]
)
format_registry.register_lazy(
    "tlzma", "breezy.archive.tar", "tar_lzma_generator", [".tar.lzma"]
)
format_registry.register_lazy(
    "txz", "breezy.archive.tar", "tar_xz_generator", [".tar.xz"]
)
format_registry.register_lazy(
    "zip", "breezy.archive.zip", "zip_archive_generator", [".zip"]
)
