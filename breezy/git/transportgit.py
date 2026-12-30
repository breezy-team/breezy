# Copyright (C) 2010-2018 Jelmer Vernooij <jelmer@jelmer.uk>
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

"""A Git repository implementation that uses a Bazaar transport."""

import contextlib
import os
import posixpath
import sys

from dromedary.errors import (
    FileExists,
    NoSuchFile,
    NotLocalUrl,
    ReadError,
    TransportNotPossible,
)
from dulwich.errors import NoIndexPresent
from dulwich.file import FileLocked, _GitFile
from dulwich.object_store import (
    PACK_MODE,
    PACKDIR,
    PackBasedObjectStore,
    read_packs_file,
)
from dulwich.objects import ShaFile
from dulwich.pack import (
    Pack,
    PackData,
    PackIndexer,
    PackStreamCopier,
    extend_pack,
    iter_sha1,
    load_pack_index_file,
    write_pack_index,
)
from dulwich.protocol import split_peeled_refs
from dulwich.refs import (
    SYMREF,
    DictRefsContainer,
    ObjectID,
    Ref,
    RefsContainer,
    SymrefLoop,
    check_ref_format,
    read_packed_refs,
    read_packed_refs_with_peeled,
    write_packed_refs,
)
from dulwich.repo import (
    BASE_DIRECTORIES,
    COMMONDIR,
    CONTROLDIR,
    INDEX_FILENAME,
    OBJECTDIR,
    BaseRepo,
)

from breezy.errors import LockContention

from .. import osutils, urlutils
from .. import transport as _mod_transport
from ..errors import (
    AlreadyControlDirError,
    LockBroken,
)
from ..lock import LogicalLockResult
from ..trace import warning
from .mapping import decode_git_path


class _TransportGitFile:
    """Git file that is written to a transport on close, without a lock file."""

    def __init__(self, transport, filename, mode, bufsize, mask):
        self.transport = transport
        self.filename = filename
        self.mode = mode
        self.bufsize = bufsize
        self.mask = mask
        import tempfile

        self._file = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
        self._closed = False
        for method in _GitFile.PROXY_METHODS:
            if hasattr(self._file, method):
                setattr(self, method, getattr(self._file, method))

    def abort(self):
        self._file.close()
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is not None:
            self.abort()
        else:
            self.close()

    def __getattr__(self, name):
        """Proxy property calls to the underlying file."""
        if name in _GitFile.PROXY_PROPERTIES:
            return getattr(self._file, name)
        raise AttributeError(name)

    def close(self):
        if self._closed:
            return
        self._file.flush()
        self._file.seek(0)
        self.transport.put_file(self.filename, self._file, mode=self.mask)
        self._file.close()
        self._closed = True

    # Implement IO methods by delegating to the underlying file
    def read(self, size=-1):
        return self._file.read(size)

    def write(self, data):
        return self._file.write(data)

    def readline(self, size=-1):
        return self._file.readline(size)

    def readlines(self, hint=-1):
        return self._file.readlines(hint)

    def writelines(self, lines):
        return self._file.writelines(lines)

    def seek(self, offset, whence=0):
        return self._file.seek(offset, whence)

    def tell(self):
        return self._file.tell()

    def flush(self):
        return self._file.flush()

    def truncate(self, size=None):
        return self._file.truncate(size)

    def fileno(self):
        return self._file.fileno()

    def isatty(self):
        return self._file.isatty()

    def readable(self):
        return self._file.readable()

    def writable(self):
        return self._file.writable()

    def seekable(self):
        return self._file.seekable()

    def __iter__(self):
        return iter(self._file)

    def __next__(self):
        return next(iter(self._file))


def TransportGitFile(transport, filename, mode="rb", bufsize=-1, mask=None, lock=True):
    """Create a GitFile-like object that works with transports.

    On a local transport a write takes ``<filename>.lock``. Pass
    ``lock=False`` for callers that already hold it.

    Args:
        transport: The transport to use for file operations.
        filename: Name of the file to operate on.
        mode: File open mode (default: "rb").
        bufsize: Buffer size for file operations (default: -1).
        mask: Mode of the new file. With ``lock=True`` the umask still
            applies on a local transport, and ``mask`` is ignored on a
            non-local one. None means the default.
        lock: Whether to take ``<filename>.lock`` for writes on a local
            transport.

    Returns:
        A file-like object for Git operations.

    Raises:
        OSError: If unsupported modes are used (append, read/write, text).
    """
    if "a" in mode:
        raise OSError("append mode not supported for Git files")
    if "+" in mode:
        raise OSError("read/write mode not supported for Git files")
    if "b" not in mode:
        raise OSError("text mode not supported for Git files")
    if "w" in mode:
        if lock:
            try:
                return _GitFile(
                    transport.local_abspath(filename),
                    mode,
                    bufsize,
                    0o644 if mask is None else mask,
                )
            except NotLocalUrl:
                # Non-local writes with a lock keep the default mode.
                mask = None
        return _TransportGitFile(transport, filename, mode, bufsize, mask)
    else:
        return transport.get(filename)


class TransportRefsContainer(RefsContainer):
    """Refs container that reads refs from a transport."""

    # Process-wide registry of currently-held lockfile handles, keyed by the
    # absolute filesystem path of the `.lock` file. Entries are populated by
    # `lock_ref` and consumed by `unlock_ref` so a `break_lock` from another
    # `TransportRefsContainer` instance (e.g. a parallel `Branch.open` of the
    # same on-disk repo) can drop the holder's open file handle before
    # unlinking the lock file. Without this, Windows refuses to delete a
    # file that is still open and `break_lock` fails with `os error 32`.
    _held_locks: dict[str, object] = {}

    def __init__(self, transport, worktree_transport=None):
        """Initialize the TransportRefsContainer.

        Args:
            transport: Transport for accessing refs.
            worktree_transport: Optional separate transport for worktree operations.
                              If None, uses the main transport.
        """
        self.transport = transport
        if worktree_transport is None:
            worktree_transport = transport
        self.worktree_transport = worktree_transport
        self._packed_refs = None
        self._peeled_refs = None

    def __repr__(self):
        """Return string representation of the refs container."""
        return f"{self.__class__.__name__}({self.transport!r})"

    def _ensure_dir_exists(self, path):
        self.transport.clone(posixpath.dirname(path)).create_prefix()

    def subkeys(self, base):
        """Refs present in this container under a base.

        :param base: The base to return refs under.
        :return: A set of valid refs in this container under the base; the base
            prefix is stripped from the ref names returned.
        """
        keys = set()
        base_len = len(base) + 1
        for refname in self.allkeys():
            if refname.startswith(base):
                keys.add(refname[base_len:])
        return keys

    def allkeys(self):
        """Get all reference names available in this container.

        Returns:
            Set of all reference names as bytes.
        """
        keys = set()
        try:
            self.worktree_transport.get_bytes("HEAD")
        except NoSuchFile:
            pass
        else:
            keys.add(b"HEAD")
        try:
            iter_files = list(self.transport.clone("refs").iter_files_recursive())
            for filename in iter_files:
                unquoted_filename = urlutils.unquote_to_bytes(filename)
                refname = osutils.pathjoin(b"refs", unquoted_filename)
                if check_ref_format(refname):
                    keys.add(refname)
        except (TransportNotPossible, NoSuchFile):
            pass
        keys.update(self.get_packed_refs())
        return keys

    def get_packed_refs(self):
        """Get contents of the packed-refs file.

        :return: Dictionary mapping ref names to SHA1s

        :note: Will return an empty dictionary when no packed-refs file is
            present.
        """
        # TODO: invalidate the cache on repacking
        if self._packed_refs is None:
            # set both to empty because we want _peeled_refs to be
            # None if and only if _packed_refs is also None.
            self._packed_refs = {}
            self._peeled_refs = {}
            try:
                f = self.transport.get("packed-refs")
            except NoSuchFile:
                return {}
            try:
                first_line = next(iter(f)).rstrip()
                if first_line.startswith(b"# pack-refs") and b" peeled" in first_line:
                    for sha, name, peeled in read_packed_refs_with_peeled(f):
                        self._packed_refs[name] = sha
                        if peeled:
                            self._peeled_refs[name] = peeled
                else:
                    f.seek(0)
                    for sha, name in read_packed_refs(f):
                        self._packed_refs[name] = sha
            finally:
                f.close()
        return self._packed_refs

    def get_peeled(self, name):
        """Return the cached peeled value of a ref, if available.

        :param name: Name of the ref to peel
        :return: The peeled value of the ref. If the ref is known not point to
            a tag, this will be the SHA the ref refers to. If the ref may point
            to a tag, but no cached information is available, None is returned.
        """
        self.get_packed_refs()
        if self._peeled_refs is None or name not in self._packed_refs:
            # No cache: no peeled refs were read, or this ref is loose
            return None
        if name in self._peeled_refs:
            return self._peeled_refs[name]
        else:
            # Known not peelable
            return self[name]

    def read_loose_ref(self, name):
        """Read a reference file and return its contents.

        If the reference file a symbolic reference, only read the first line of
        the file. Otherwise, only read the first 40 bytes.

        :param name: the refname to read, relative to refpath
        :return: The contents of the ref file, or None if the file does not
            exist.
        :raises IOError: if any other error occurs
        """
        transport = self.worktree_transport if name == b"HEAD" else self.transport
        try:
            f = transport.get(urlutils.quote_from_bytes(name))
        except NoSuchFile:
            return None
        except ReadError:
            # The ref name resolves to a directory rather than a file.
            # On Windows transport.get raises this immediately; on POSIX
            # it surfaces from the subsequent read instead. Either way,
            # there's no ref to read.
            return None
        with f:
            try:
                header = f.read(len(SYMREF))
            except ReadError:
                # probably a directory
                return None
            if header == SYMREF:
                # Read only the first line
                return header + f.read().splitlines()[0].rstrip(b"\r\n")
            else:
                # Read only the first 40 bytes
                return header + f.read(40 - len(SYMREF))

    def _remove_packed_ref(self, name):
        if self._packed_refs is None:
            return
        # reread cached refs from disk, while holding the lock

        self._packed_refs = None
        self.get_packed_refs()

        if name not in self._packed_refs:
            return

        del self._packed_refs[name]
        if name in self._peeled_refs:
            del self._peeled_refs[name]
        with self.transport.open_write_stream("packed-refs") as f:
            write_packed_refs(f, self._packed_refs, self._peeled_refs)

    def set_symbolic_ref(self, name, other):
        """Make a ref point at another ref.

        :param name: Name of the ref to set
        :param other: Name of the ref to point at
        """
        self._check_refname(name)
        self._check_refname(other)
        if name != b"HEAD":
            transport = self.transport
            self._ensure_dir_exists(urlutils.quote_from_bytes(name))
        else:
            transport = self.worktree_transport
        transport.put_bytes(urlutils.quote_from_bytes(name), SYMREF + other + b"\n")

    def set_if_equals(self, name, old_ref, new_ref):
        """Set a refname to new_ref only if it currently equals old_ref.

        This method follows all symbolic references, and can be used to perform
        an atomic compare-and-swap operation.

        :param name: The refname to set.
        :param old_ref: The old sha the refname must refer to, or None to set
            unconditionally.
        :param new_ref: The new sha the refname will refer to.
        :return: True if the set was successful, False otherwise.
        """
        self._check_refname(name)
        try:
            realnames, _ = self.follow(name)
            realname = realnames[-1]
        except (KeyError, IndexError, SymrefLoop):
            realname = name
        if realname == b"HEAD":
            transport = self.worktree_transport
        else:
            transport = self.transport
            self._ensure_dir_exists(urlutils.quote_from_bytes(realname))
        transport.put_bytes(urlutils.quote_from_bytes(realname), new_ref + b"\n")
        return True

    def add_if_new(self, name, ref):
        """Add a new reference only if it does not already exist.

        This method follows symrefs, and only ensures that the last ref in the
        chain does not exist.

        :param name: The refname to set.
        :param ref: The new sha the refname will refer to.
        :return: True if the add was successful, False otherwise.
        """
        try:
            realnames, contents = self.follow(name)
            if contents is not None:
                return False
            realname = realnames[-1]
        except (KeyError, IndexError):
            realname = name
        self._check_refname(realname)
        if realname == b"HEAD":
            transport = self.worktree_transport
        else:
            transport = self.transport
            self._ensure_dir_exists(urlutils.quote_from_bytes(realname))
        transport.put_bytes(urlutils.quote_from_bytes(realname), ref + b"\n")
        return True

    def remove_if_equals(self, name, old_ref):
        """Remove a refname only if it currently equals old_ref.

        This method does not follow symbolic references. It can be used to
        perform an atomic compare-and-delete operation.

        :param name: The refname to delete.
        :param old_ref: The old sha the refname must refer to, or None to
            delete unconditionally.
        :return: True if the delete was successful, False otherwise.
        """
        self._check_refname(name)
        # may only be packed
        transport = self.worktree_transport if name == b"HEAD" else self.transport
        with contextlib.suppress(NoSuchFile):
            transport.delete(urlutils.quote_from_bytes(name))
        self._remove_packed_ref(name)
        return True

    def get(self, name, default=None):
        """Get a reference value with optional default.

        Args:
            name: Reference name to look up.
            default: Value to return if reference doesn't exist.

        Returns:
            Reference value or default if not found.
        """
        try:
            return self[name]
        except KeyError:
            return default

    def unlock_ref(self, name):
        """Unlock a reference.

        Args:
            name: Name of the reference to unlock.
        """
        transport = self.worktree_transport if name == b"HEAD" else self.transport
        lockname = urlutils.quote_from_bytes(name + b".lock")
        # If anyone in this process holds the lock, drop the file handle
        # first; Windows refuses to delete a file with an open handle.
        try:
            lock_key = transport.local_abspath(lockname)
        except NotLocalUrl:
            lock_key = None
        if lock_key is not None:
            held = self._held_locks.pop(lock_key, None)
            if held is not None:
                with contextlib.suppress(Exception):
                    held.abort()
        with contextlib.suppress(NoSuchFile):
            transport.delete(lockname)

    def lock_ref(self, name):
        """Lock a reference for exclusive access.

        Args:
            name: Name of the reference to lock.

        Returns:
            LogicalLockResult that can be used to unlock the reference.

        Raises:
            LockContention: If the reference is already locked.
        """
        transport = self.worktree_transport if name == b"HEAD" else self.transport
        self._ensure_dir_exists(urlutils.quote_from_bytes(name))
        lockname = urlutils.quote_from_bytes(name + b".lock")
        try:
            transport.local_abspath(urlutils.quote_from_bytes(name))
        except NotLocalUrl as err:
            # This is racy, but what can we do?
            if transport.has(lockname):
                raise LockContention(
                    decode_git_path(name), f"{lockname} already exists"
                ) from err
            transport.put_bytes(lockname, b"Locked by Breezy")
            return LogicalLockResult(lambda: transport.delete(lockname))
        else:
            try:
                gf = TransportGitFile(transport, urlutils.quote_from_bytes(name), "wb")
            except FileLocked as e:
                raise LockContention(
                    decode_git_path(name),
                    f"{os.fsdecode(e.lockfilename)} already exists",
                ) from e
            else:
                lock_key = transport.local_abspath(lockname)
                self._held_locks[lock_key] = gf

                def unlock():
                    # gf.abort() closes the file handle AND removes the
                    # lockfile from disk. On Windows we can't delete the
                    # lockfile while the handle is still open, so a prior
                    # `break_lock` will have already popped us from
                    # `_held_locks` and aborted gf to clear the way. Treat
                    # an absent registry entry the same as a missing
                    # lockfile and raise LockBroken.
                    still_registered = self._held_locks.pop(lock_key, None) is not None
                    if not transport.has(lockname):
                        if still_registered:
                            gf.abort()
                        raise LockBroken(lockname)
                    gf.abort()

                return LogicalLockResult(unlock)


# TODO(jelmer): Use upstream read_gitfile; unfortunately that expects strings
# rather than bytes..
def read_gitfile(f):
    """Read a ``.git`` file.

    The first line of the file should start with "gitdir: "

    :param f: File-like object to read from
    :return: A path
    """
    cs = f.read()
    if not cs.startswith(b"gitdir: "):
        raise ValueError("Expected file to start with 'gitdir: '")
    return cs[len(b"gitdir: ") :].rstrip(b"\n")


class TransportRepo(BaseRepo):
    """Git repository implementation using Breezy transports.

    This class provides a Git repository that works with Breezy's transport
    abstraction, allowing access to Git repositories over various protocols.
    """

    def __init__(self, transport, bare, refs_text=None) -> None:
        """Initialize a TransportRepo.

        Args:
            transport: Transport to use for repository access.
            bare: Whether this is a bare repository.
            refs_text: Optional refs data as bytes for info/refs container.
        """
        self.transport = transport
        self.bare = bare
        try:
            with transport.get(CONTROLDIR) as f:
                path = read_gitfile(f)
        except (ReadError, NoSuchFile):
            if self.bare:
                self._controltransport = self.transport
            else:
                self._controltransport = self.transport.clone(".git")
        else:
            self._controltransport = self.transport.clone(
                urlutils.quote_from_bytes(path)
            )
        commondir = self.get_named_file(COMMONDIR)
        if commondir is not None:
            with commondir:
                commondir = os.path.join(
                    self.controldir(),
                    commondir.read()
                    .rstrip(b"\r\n")
                    .decode(sys.getfilesystemencoding()),
                )
                self._commontransport = _mod_transport.get_transport_from_path(
                    commondir
                )
        else:
            self._commontransport = self._controltransport
        config = self.get_config()
        object_store = TransportObjectStore.from_config(
            self._commontransport.clone(OBJECTDIR), config
        )
        refs_container: RefsContainer
        if refs_text is not None:
            # Parse info/refs format manually (InfoRefsContainer was removed in dulwich 0.25)
            refs_dict: dict[Ref, ObjectID] = {}
            for line in refs_text.split(b"\n"):
                line = line.strip()
                if not line:
                    continue
                parts = line.split(b"\t")
                if len(parts) == 2:
                    sha, refname = parts
                    refs_dict[refname] = sha
            refs_dict, peeled = split_peeled_refs(refs_dict)

            # Try to get HEAD
            try:
                head = TransportRefsContainer(self._commontransport).read_loose_ref(
                    b"HEAD"
                )
                refs_dict[Ref(b"HEAD")] = head
            except KeyError:
                pass

            refs_container = DictRefsContainer(dict(refs_dict))
            refs_container._peeled = peeled
        else:
            refs_container = TransportRefsContainer(
                self._commontransport, self._controltransport
            )
        super().__init__(object_store, refs_container)

    def controldir(self):
        """Return the control directory path.

        Returns:
            Local absolute path to the .git directory.
        """
        return self._controltransport.local_abspath(".")

    def commondir(self):
        """Return the common directory path.

        Returns:
            Local absolute path to the common Git directory.
        """
        return self._commontransport.local_abspath(".")

    def close(self):
        """Close any files opened by this repository."""
        self.object_store.close()

    @property
    def path(self):
        """Return the repository root path.

        Returns:
            Local absolute path to the repository root.
        """
        return self.transport.local_abspath(".")

    def _determine_file_mode(self):
        # Be consistent with bzr
        if sys.platform == "win32":
            return False
        return True

    def _determine_symlinks(self):
        try:
            return osutils.supports_symlinks(self.path)
        except NotLocalUrl:
            # Assume yes?
            return True

    def get_named_file(self, path):
        """Get a file from the control dir with a specific name.

        Although the filename should be interpreted as a filename relative to
        the control dir in a disk-baked Repo, the object returned need not be
        pointing to a file in that location.

        :param path: The path to the file, relative to the control dir.
        :return: An open file object, or None if the file does not exist.
        """
        try:
            return self._controltransport.get(path.lstrip("/"))
        except NoSuchFile:
            return None

    def _put_named_file(self, relpath, contents):
        self._controltransport.put_bytes(relpath, contents)

    def _del_named_file(self, relpath):
        try:
            self._controltransport.delete(relpath)
        except NoSuchFile:
            pass

    def index_path(self):
        """Return the path to the index file."""
        return self._controltransport.local_abspath(INDEX_FILENAME)

    def open_index(self):
        """Open the index for this repository."""
        from dulwich.index import Index

        if not self.has_index():
            raise NoIndexPresent()
        return Index(self.index_path())

    def has_index(self):
        """Check if an index is present."""
        # Bare repos must never have index files; non-bare repos may have a
        # missing index file, which is treated as empty.
        return not self.bare

    def get_config(self):
        """Get the repository configuration.

        Returns:
            ConfigFile object with repository configuration.
        """
        from dulwich.config import ConfigFile

        try:
            with self._controltransport.get("config") as f:
                return ConfigFile.from_file(f)
        except NoSuchFile:
            return ConfigFile()

    def get_config_stack(self):
        """Get the stacked configuration including global and system configs.

        Returns:
            StackedConfig object with layered configuration.
        """
        from dulwich.config import StackedConfig

        backends = []
        p = self.get_config()
        if p is not None:
            backends.append(p)
            writable = p
        else:
            writable = None
        backends.extend(StackedConfig.default_backends())
        return StackedConfig(backends, writable=writable)

    def __repr__(self):
        """Return string representation of the repository."""
        return f"<{self.__class__.__name__} for {self.transport!r}>"

    @classmethod
    def init(cls, transport, bare=False):
        """Initialize a new Git repository.

        Args:
            transport: Transport where the repository should be created.
            bare: Whether to create a bare repository.

        Returns:
            New TransportRepo instance.

        Raises:
            AlreadyControlDirError: If repository already exists.
        """
        if not bare:
            try:
                transport.mkdir(".git")
            except FileExists as err:
                raise AlreadyControlDirError(transport.base) from err
            control_transport = transport.clone(".git")
        else:
            control_transport = transport
        for d in BASE_DIRECTORIES:
            with contextlib.suppress(FileExists):
                control_transport.mkdir("/".join(d))
        try:
            control_transport.mkdir(OBJECTDIR)
        except FileExists as err:
            raise AlreadyControlDirError(transport.base) from err
        TransportObjectStore.init(control_transport.clone(OBJECTDIR))
        ret = cls(transport, bare)
        ret.refs.set_symbolic_ref(b"HEAD", b"refs/heads/master")
        ret._init_files(bare)
        return ret


class TransportObjectStore(PackBasedObjectStore):
    """Git-style object store that exists on disk."""

    def __init__(
        self, transport, loose_compression_level=-1, pack_compression_level=-1
    ):
        """Open an object store.

        :param transport: Transport to open data from
        """
        from dulwich.object_format import DEFAULT_OBJECT_FORMAT

        super().__init__(
            pack_compression_level=pack_compression_level,
            object_format=DEFAULT_OBJECT_FORMAT,
        )
        self.loose_compression_level = loose_compression_level
        self.transport = transport
        self.pack_transport = self.transport.clone(PACKDIR)
        self._alternates = None

    @classmethod
    def from_config(cls, path, config):
        """Create a TransportObjectStore from configuration.

        Args:
            path: Transport path to the object store.
            config: Git configuration object.

        Returns:
            New TransportObjectStore instance with compression settings from config.
        """
        try:
            default_compression_level = int(
                config.get((b"core",), b"compression").decode()
            )
        except KeyError:
            default_compression_level = -1
        try:
            loose_compression_level = int(
                config.get((b"core",), b"looseCompression").decode()
            )
        except KeyError:
            loose_compression_level = default_compression_level
        try:
            pack_compression_level = int(
                config.get((b"core",), "packCompression").decode()
            )
        except KeyError:
            pack_compression_level = default_compression_level
        return cls(path, loose_compression_level, pack_compression_level)

    def __eq__(self, other):
        """Check equality with another TransportObjectStore.

        Args:
            other: Object to compare with.

        Returns:
            True if both stores use the same transport.
        """
        if not isinstance(other, TransportObjectStore):
            return False
        return self.transport == other.transport

    def __repr__(self):
        """Return string representation of the object store."""
        return f"{self.__class__.__name__}({self.transport!r})"

    def __del__(self):
        """Ensure object store is closed when garbage collected."""
        if self._pack_cache:
            import warnings

            warnings.warn(
                f"unclosed packs in {self!r}",
                ResourceWarning,
                stacklevel=2,
                source=self,
            )
            self.close()

    @property
    def alternates(self):
        """Get alternate object stores.

        Returns:
            List of alternate TransportObjectStore instances.
        """
        if self._alternates is not None:
            return self._alternates
        self._alternates = []
        for path in self._read_alternate_paths():
            # FIXME: Check path
            t = _mod_transport.get_transport_from_path(path)
            self._alternates.append(self.__class__(t))
        return self._alternates

    def _read_alternate_paths(self):
        try:
            f = self.transport.get("info/alternates")
        except NoSuchFile:
            return []
        ret = []
        with f:
            for l in f.read().splitlines():
                if l[0] == b"#":
                    continue
                if os.path.isabs(l):
                    continue
                ret.append(l)
            return ret

    def _update_pack_cache(self):
        pack_files = set(self._pack_names())
        new_packs = []
        for basename in pack_files:
            pack_name = basename + ".pack"
            if basename not in self._pack_cache:
                try:
                    size = self.pack_transport.stat(pack_name).st_size
                except TransportNotPossible:
                    size = None
                pd = PackData(
                    pack_name,
                    self.object_format,
                    file=self.pack_transport.get(pack_name),
                    size=size,
                )
                idxname = basename + ".idx"
                idx = load_pack_index_file(
                    idxname, self.pack_transport.get(idxname), self.object_format
                )
                pack = Pack.from_objects(pd, idx)
                pack._basename = basename
                self._pack_cache[basename] = pack
                new_packs.append(pack)
        # Remove disappeared pack files
        for n in set(self._pack_cache) - pack_files:
            self._pack_cache.pop(n).close()
        return new_packs

    def _pack_names(self):
        pack_files = []
        try:
            dir_contents = self.pack_transport.list_dir(".")
            for name in dir_contents:
                if name.startswith("pack-") and name.endswith(".pack"):
                    # verify that idx exists first (otherwise the pack was not yet
                    # fully written)
                    idx_name = os.path.splitext(name)[0] + ".idx"
                    if idx_name in dir_contents:
                        pack_files.append(os.path.splitext(name)[0])
        except TransportNotPossible:
            try:
                f = self.transport.get("info/packs")
            except NoSuchFile:
                warning(
                    "No info/packs on remote host;"
                    "run 'git update-server-info' on remote."
                )
            else:
                with f:
                    pack_files = [
                        os.path.splitext(name)[0] for name in read_packs_file(f)
                    ]
        except NoSuchFile:
            pass
        return pack_files

    def _remove_pack(self, pack):
        self.pack_transport.delete(os.path.basename(pack.index.path))
        self.pack_transport.delete(pack.data.filename)
        with contextlib.suppress(KeyError):
            del self._pack_cache[os.path.basename(pack._basename)]

    def _iter_loose_objects(self):
        for base in self.transport.list_dir("."):
            if len(base) != 2:
                continue
            for rest in self.transport.list_dir(base):
                yield (base + rest).encode(sys.getfilesystemencoding())

    def _split_loose_object(self, sha):
        return (sha[:2], sha[2:])

    def _remove_loose_object(self, sha):
        path = osutils.joinpath(self._split_loose_object(sha))
        self.transport.delete(urlutils.quote(path))

    def delete_loose_object(self, sha):
        """Delete a loose object.

        This method is called by dulwich's pack_loose_objects method.
        """
        self._remove_loose_object(sha)

    def _get_loose_object(self, sha):
        path = osutils.joinpath(self._split_loose_object(sha))
        try:
            with self.transport.get(urlutils.quote(path)) as f:
                return ShaFile.from_file(f)
        except NoSuchFile:
            return None

    def add_object(self, obj):
        """Add a single object to this object store.

        :param obj: Object to add
        """
        (dir, file) = self._split_loose_object(obj.id)
        with contextlib.suppress(FileExists):
            self.transport.mkdir(urlutils.quote_from_bytes(dir))
        path = urlutils.quote_from_bytes(osutils.pathjoin(dir, file))
        if self.transport.has(path):
            return  # Already there, no need to write again
        # Backwards compatibility with Dulwich < 0.20, which doesn't support
        # the compression_level parameter.
        if self.loose_compression_level not in (-1, None):
            raw_string = obj.as_legacy_object(
                compression_level=self.loose_compression_level
            )
        else:
            raw_string = obj.as_legacy_object()
        self.transport.put_bytes(path, raw_string)

    @classmethod
    def init(cls, transport):
        """Initialize a new object store.

        Args:
            transport: Transport where the object store should be created.

        Returns:
            New TransportObjectStore instance.
        """
        with contextlib.suppress(FileExists):
            transport.mkdir("info")
        with contextlib.suppress(FileExists):
            transport.mkdir(PACKDIR)
        return cls(transport)

    def _complete_pack(self, f, path, entries, extra_refs, progress=None):
        """Move a specific file containing a pack into the pack directory.

        Note: The file should be on the same file system as the
            packs directory.

        Args:
          f: Open file object for the pack.
          path: Path to the pack file.
          entries: Index entries, already materialised from the indexer.
          extra_refs: External refs the indexer could not resolve.
          progress: Callback for reporting progress while appending base objects.
        """
        pack_sha, extra_entries = extend_pack(
            f,
            extra_refs,
            self.get_raw,
            self.object_format,
            compression_level=self.pack_compression_level,
            progress=progress,
        )
        f.flush()
        try:
            fileno = f.fileno()
        except AttributeError:
            pass
        else:
            os.fsync(fileno)

        entries.extend(extra_entries)

        # Move the pack in.
        entries.sort()
        pack_base_name = "pack-" + iter_sha1(entry[0] for entry in entries).decode(
            "ascii"
        )

        for pack in self.packs:
            if osutils.basename(pack._basename) == pack_base_name:
                f.close()
                return pack

        target_pack_name = pack_base_name + ".pack"
        target_pack_index = pack_base_name + ".idx"
        if sys.platform == "win32":
            # Windows might have the target pack file lingering. Attempt
            # removal, silently passing if the target does not exist.
            with contextlib.suppress(NoSuchFile):
                self.pack_transport.delete(target_pack_name)

        if path:
            f.close()
            self.pack_transport.ensure_base()
            os.rename(
                path,
                self.transport.local_abspath(
                    osutils.pathjoin(PACKDIR, target_pack_name)
                ),
            )
        else:
            f.seek(0)
            self.pack_transport.put_file(target_pack_name, f, mode=PACK_MODE)

        # Write the index.
        with TransportGitFile(
            self.pack_transport, target_pack_index, "wb", mask=PACK_MODE
        ) as index_file:
            write_pack_index(index_file, entries, pack_sha)

        # Add the pack to the store and return it.
        final_pack = Pack.from_objects(
            PackData(
                target_pack_name,
                self.object_format,
                file=self.pack_transport.get(target_pack_name),
            ),
            load_pack_index_file(
                target_pack_index,
                self.pack_transport.get(target_pack_index),
                self.object_format,
            ),
        )
        final_pack._basename = pack_base_name

        final_pack.check_length_and_checksum()
        self._add_cached_pack(pack_base_name, final_pack)
        return final_pack

    def add_thin_pack(self, read_all, read_some, progress=None):
        """Add a new thin pack to this object store.

        Thin packs are packs that contain deltas with parents that exist
        outside the pack. They should never be placed in the object store
        directly, and always indexed and completed as they are copied.

        Args:
          read_all: Read function that blocks until the number of
            requested bytes are read.
          read_some: Read function that returns at least one byte, but may
            not return the number of bytes requested.
        Returns: A Pack object pointing at the now-completed thin pack in the
            objects/pack directory.
        """
        import tempfile

        try:
            dir = self.transport.local_abspath(".")
        except NotLocalUrl:
            f = tempfile.SpooledTemporaryFile(prefix="tmp_pack_")
            path = None
        else:
            f = tempfile.NamedTemporaryFile(dir=dir, prefix="tmp_pack_", delete=False)
            path = f.name

        try:
            indexer = PackIndexer(
                f, self.object_format.hash_func, resolve_ext_ref=self.get_raw
            )
            copier = PackStreamCopier(
                self.object_format.hash_func, read_all, read_some, f, delta_iter=indexer
            )
            copier.verify(progress=progress)
            if f.name:
                os.chmod(f.name, PACK_MODE)
            num_objects = len(copier)
            entries = []
            for i, entry in enumerate(indexer):
                if progress is not None:
                    progress(f"generating index: {i}/{num_objects}\r".encode("ascii"))
                entries.append(entry)
            extra_refs = indexer.ext_refs()
            return self._complete_pack(f, path, entries, extra_refs, progress=progress)
        except BaseException:
            f.close()
            if path:
                # The pack may already have been moved into place.
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)
            raise

    def add_pack(self):
        """Add a new pack to this object store.

        Returns: Fileobject to write to, a commit function to
            call when the pack is finished and an abort
            function.
        """
        import tempfile

        try:
            dir = self.transport.local_abspath(".")
        except NotLocalUrl:
            f = tempfile.SpooledTemporaryFile(prefix="tmp_pack_")
            path = None
        else:
            f = tempfile.NamedTemporaryFile(dir=dir, prefix="tmp_pack_", delete=False)
            path = f.name

        def commit():
            if f.tell() > 0:
                f.seek(0)
                with PackData(path, self.object_format, file=f) as pd:
                    indexer = PackIndexer.for_pack_data(
                        pd, resolve_ext_ref=self.get_raw
                    )
                    # Materialise the index entries while PackData's mmap
                    # is still alive — on Windows the mmap prevents renaming
                    # the pack file, so actual rename must happen after
                    # this context exits.
                    entries = list(indexer)
                    extra_refs = indexer.ext_refs()
                return self._complete_pack(f, path, entries, extra_refs)
            else:
                abort()
                return None

        def abort():
            f.close()
            if path:
                # The pack may already have been moved into place.
                with contextlib.suppress(FileNotFoundError):
                    os.remove(path)

        return f, commit, abort
