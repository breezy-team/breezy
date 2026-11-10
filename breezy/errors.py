"""Exception classes and error handling for Breezy."""
# Copyright (C) 2005-2013, 2016 Canonical Ltd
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

__docformat__ = "google"

"""Exceptions for bzr, and reporting of them.

This module defines the exception hierarchy used throughout Breezy. All Breezy-specific
exceptions inherit from BzrError, which provides a consistent interface for formatting
error messages.

The module includes exceptions for:
- General errors (BzrError and its subclasses)
- Path and filesystem errors (PathError and subclasses)
- Version control errors (NotBranchError, NoSuchRevision, etc.)
- Lock-related errors (LockError and subclasses)
- Transport and network errors (TransportError and subclasses)
- Repository and format errors
- User interface errors (CommandError)
"""

import errno
from builtins import ConnectionError
from typing import TYPE_CHECKING

# Moved to dromedary and vcsgraph, still importable from here
from dromedary.errors import NotADirectory, NotLocalUrl, PermissionDenied  # noqa: F401
from vcsgraph.errors import (  # noqa: F401
    GraphCycleError,
    NoCommonAncestor,
    RevisionNotPresent,
)

if TYPE_CHECKING:
    from .branch import Branch, InterBranch
    from .bzr.smart.medium import SmartClientMediumRequest as MediumRequest
    from .controldir import ControlDir
    from .repository import InterRepository, Repository
    from .transport import Transport
    from .tree import Tree
    from .workingtree import WorkingTree

# TODO: is there any value in providing the .args field used by standard
# python exceptions?   A list of values with no names seems less useful
# to me.

# TODO: Perhaps convert the exception to a string at the moment it's
# constructed to make sure it will succeed.  But that says nothing about
# exceptions that are never raised.

# TODO: selftest assertRaises should probably also check that every error
# raised can be formatted as a string successfully, and without giving
# 'unprintable'.


# return codes from the brz program
EXIT_OK = 0
EXIT_ERROR = 3
EXIT_INTERNAL_ERROR = 4


class BzrError(Exception):
    """Base class for errors raised by breezy.

    Attributes:
      internal_error: if True this was probably caused by a brz bug and
                      should be displayed with a traceback; if False (or
                      absent) this was probably a user or environment error
                      and they don't need the gory details.  (That can be
                      overridden by -Derror on the command line.)

      _fmt: Format string to display the error; this is expanded
            by the instance's dict.
    """

    internal_error: bool = False

    _preformatted_string: str | None

    def __init__(self, msg: str | None = None, **kwds) -> None:
        """Construct a new BzrError.

        There are two alternative forms for constructing these objects.
        Either a preformatted string may be passed, or a set of named
        arguments can be given.  The first is for generic "user" errors which
        are not intended to be caught and so do not need a specific subclass.
        The second case is for use with subclasses that provide a _fmt format
        string to print the arguments.

        Keyword arguments are taken as parameters to the error, which can
        be inserted into the format string template.  It's recommended
        that subclasses override the __init__ method to require specific
        parameters.

        Args:
          msg: If given, this is the literal complete text for the error, not
               subject to expansion. 'msg' is used instead of 'message' because
               python evolved and, in 2.6, forbids the use of 'message'.
          **kwds: Additional keyword arguments to be stored as instance attributes.
        """
        Exception.__init__(self)
        if msg is not None:
            # I was going to deprecate this, but it actually turns out to be
            # quite handy - mbp 20061103.
            self._preformatted_string = msg
        else:
            self._preformatted_string = None
            for key, value in kwds.items():
                setattr(self, key, value)

    def _format(self) -> str:
        s = getattr(self, "_preformatted_string", None)
        if s is not None:
            # contains a preformatted message
            return s
        err = None
        try:
            fmt = self._get_format_string()
            if fmt:
                d = dict(self.__dict__)
                s = fmt % d
                # __str__() should always return a 'str' object
                # never a 'unicode' object.
                return s
        except Exception as e:
            err = e
        return "Unprintable exception {}: dict={!r}, fmt={!r}, error={!r}".format(
            self.__class__.__name__, self.__dict__, getattr(self, "_fmt", None), err
        )

    __str__ = _format

    def __repr__(self) -> str:
        """Return a developer-friendly string representation of the exception."""
        return f"{self.__class__.__name__}({self!s})"

    def _get_format_string(self) -> str | None:
        """Return format string for this exception or None."""
        fmt = getattr(self, "_fmt", None)
        if fmt is not None:
            from .i18n import gettext

            return gettext(fmt)  # _fmt strings should be ascii
        return None

    def __eq__(self, other: object) -> bool:
        """Check equality between two BzrError instances."""
        if self.__class__ is not other.__class__:
            return NotImplemented
        return self.__dict__ == other.__dict__

    def __hash__(self) -> int:
        """Return hash of the exception instance."""
        return id(self)


class InternalBzrError(BzrError):
    """Base class for errors that are internal in nature.

    This is a convenience class for errors that are internal. The
    internal_error attribute can still be altered in subclasses, if needed.
    Using this class is simply an easy way to get internal errors.
    """

    internal_error = True


class BranchError(BzrError):
    """Base class for concrete 'errors about a branch'."""

    def __init__(self, branch: "Branch") -> None:
        """Initialize BranchError with the given branch.

        Args:
            branch: The branch that caused the error.
        """
        BzrError.__init__(self, branch=branch)


class IncompatibleVersion(BzrError):
    """Incompatible API version error.

    Raised when an API version mismatch is detected between components.
    """

    _fmt = (
        "API %(api)s is not compatible; one of versions %(wanted)r "
        "is required, but current version is %(current)r."
    )

    def __init__(self, api: str, wanted, current) -> None:
        """Initialize with version compatibility information.

        Args:
            api: Name of the API with the version mismatch.
            wanted: List of acceptable version numbers.
            current: The current version number.
        """
        self.api = api
        self.wanted = wanted
        self.current = current


class InvalidRevisionNumber(BzrError):
    """Invalid revision number specified.

    Raised when a revision number is invalid or out of range.
    """

    _fmt = "Invalid revision number %(revno)s"

    def __init__(self, revno: int) -> None:
        """Initialize with the invalid revision number.

        Args:
            revno: The invalid revision number.
        """
        BzrError.__init__(self)
        self.revno = revno


class InvalidRevisionId(BzrError):
    """Invalid revision ID specified.

    Raised when a revision ID is not valid or not found in the branch.
    """

    _fmt = "Invalid revision-id {%(revision_id)s} in %(branch)s"

    def __init__(self, revision_id: bytes, branch: "Branch") -> None:
        """Initialize with the invalid revision ID and branch.

        Args:
            revision_id: The invalid revision ID.
            branch: The branch where the revision ID was not found.
        """
        # branch can be any string or object with __str__ defined
        BzrError.__init__(self)
        self.revision_id = revision_id
        self.branch = branch


class ReservedId(BzrError):
    """Reserved revision ID used.

    Raised when attempting to use a revision ID that is reserved by the system.
    """

    _fmt = "Reserved revision-id {%(revision_id)s}"

    def __init__(self, revision_id: bytes) -> None:
        """Initialize with the reserved revision ID.

        Args:
            revision_id: The reserved revision ID that was attempted to be used.
        """
        self.revision_id = revision_id


class RootMissing(InternalBzrError):
    """Root entry missing from tree.

    The root entry of a tree must be the first entry supplied to the commit builder.
    This is an internal consistency error.
    """

    _fmt = (
        "The root entry of a tree must be the first entry supplied to "
        "the commit builder."
    )


class NoPublicBranch(BzrError):
    """No public branch configured.

    Raised when trying to access the public branch but none has been configured.
    """

    _fmt = 'There is no public branch set for "%(branch_url)s".'

    def __init__(self, branch: "Branch") -> None:
        """Initialize with the branch that has no public branch set.

        Args:
            branch: The branch object that lacks a public branch setting.
        """
        from . import urlutils

        public_location = urlutils.unescape_for_display(branch.base, "ascii")
        BzrError.__init__(self, branch_url=public_location)


class NotStacked(BranchError):
    """Branch is not stacked.

    Raised when trying to perform a stacking operation on a branch that is not stacked.
    """

    _fmt = "The branch '%(branch)s' is not stacked."


class NoWorkingTree(BzrError):
    """No working tree exists.

    Raised when a working tree is required but none exists at the given location.
    """

    _fmt = 'No WorkingTree exists for "%(base)s".'

    def __init__(self, base: str) -> None:
        """Initialize with the base path where no working tree exists.

        Args:
            base: The path where a working tree was expected but not found.
        """
        BzrError.__init__(self)
        self.base = base


class WorkingTreeAlreadyPopulated(InternalBzrError):
    """Working tree is already populated.

    Raised when attempting to populate a working tree that already contains files.
    """

    _fmt = 'Working tree already populated in "%(base)s"'

    def __init__(self, base: str) -> None:
        """Initialize with the base path of the already populated working tree.

        Args:
            base: The path to the working tree that is already populated.
        """
        self.base = base


class NoWhoami(BzrError):
    """User identity not configured.

    Raised when the user's name and email address are not configured and are needed
    for an operation like committing.
    """

    _fmt = (
        "Unable to determine your name.\n"
        'Please set your identity with: brz whoami "Your Name <name@example.com>"\n'
        "or, for a single invocation, set BRZ_EMAIL in the environment."
    )


class CommandError(BzrError):
    """Error from user command.

    Raised when there is an error in user input or command usage.
    This is for malformed user commands; avoid raising this as a generic
    exception not caused by user input.
    """

    # Error from malformed user command; please avoid raising this as a
    # generic exception not caused by user input.
    #
    # I think it's a waste of effort to differentiate between errors that
    # are not intended to be caught anyway.  UI code need not subclass
    # CommandError, and non-UI code should not throw a subclass of
    # CommandError.  ADHB 20051211


# Provide the old name as backup, for the moment.
BzrCommandError = CommandError


class NotWriteLocked(BzrError):
    """Object is not write locked but needs to be.

    Raised when an operation requires a write lock but the object is not
    currently write locked.
    """

    _fmt = """%(not_locked)r is not write locked but needs to be."""

    def __init__(self, not_locked) -> None:
        """Initialize with the object that is not write locked.

        Args:
            not_locked: The object that needs to be write locked.
        """
        self.not_locked = not_locked


class StrictCommitFailed(BzrError):
    """Strict commit failed due to unknown files.

    Raised when a commit in strict mode is attempted but there are unknown
    files in the working tree.
    """

    _fmt = "Commit refused because there are unknown files in the tree"


class RenameFailedFilesExist(BzrError):
    """Rename failed because both source and destination exist.

    Raised when attempting to rename a file but both the source and destination
    files already exist, creating a conflict.
    """

    _fmt = (
        "Could not rename %(source)s => %(dest)s because both files exist."
        " (Use --after to tell brz about a rename that has already"
        " happened)%(extra)s"
    )

    def __init__(self, source: str, dest: str, extra: str | None = None) -> None:
        """Initialize with source and destination paths.

        Args:
            source: The source file path.
            dest: The destination file path.
            extra: Optional additional error information.
        """
        BzrError.__init__(self)
        self.source = str(source)
        self.dest = str(dest)
        if extra:
            self.extra = " " + str(extra)
        else:
            self.extra = ""


from dromedary.errors import PathError


class NotInWorkingDirectory(PathError):
    """Path is not in the working directory.

    Raised when a path is outside the working directory when it should be inside.
    """

    _fmt = '"%(path)s" is not in the working directory %(extra)s'


class HardLinkNotSupported(PathError):
    """Hard linking is not supported.

    Raised when attempting to create a hard link on a filesystem that doesn't support it.
    """

    _fmt = 'Hard-linking "%(path)s" is not supported'


class ReadingCompleted(InternalBzrError):
    """Reading from request already completed.

    Raised when attempting to read from a MediumRequest that has already
    completed reading.
    """

    _fmt = (
        "The MediumRequest '%(request)s' has already had finish_reading "
        "called upon it - the request has been completed and no more "
        "data may be read."
    )

    def __init__(self, request: "MediumRequest") -> None:
        """Initialize with the completed request.

        Args:
            request: The MediumRequest that has already completed reading.
        """
        self.request = request


class UnstackableLocationError(BzrError):
    """Branch cannot be stacked on the specified target.

    Raised when attempting to stack a branch on a target that is not
    suitable for stacking.
    """

    _fmt = "The branch '%(branch_url)s' cannot be stacked on '%(target_url)s'."

    def __init__(self, branch_url: str, target_url: str) -> None:
        """Initialize with branch and target URLs.

        Args:
            branch_url: URL of the branch to be stacked.
            target_url: URL of the target that cannot be stacked on.
        """
        BzrError.__init__(self)
        self.branch_url = branch_url
        self.target_url = target_url


class UnstackableRepositoryFormat(BzrError):
    """Repository format does not support stacking.

    Raised when attempting to use stacking features with a repository format
    that does not support stacking.
    """

    _fmt = (
        "The repository '%(url)s'(%(format)s) is not a stackable format. "
        "You will need to upgrade the repository to permit branch stacking."
    )

    def __init__(self, format, url: str) -> None:
        """Initialize with format and URL information.

        Args:
            format: The repository format that doesn't support stacking.
            url: URL of the repository.
        """
        BzrError.__init__(self)
        self.format = format
        self.url = url


class InvalidNormalization(PathError):
    """Path is not unicode normalized.

    Raised when a path contains characters that are not in unicode normalized form.
    """

    _fmt = 'Path "%(path)s" is not unicode normalized'


# TODO: This is given a URL; we try to unescape it but doing that from inside
# the exception object is a bit undesirable.
# TODO: Probably this behavior of should be a common superclass
class NotBranchError(BzrError):
    """Location is not a branch.

    Raised when an operation expects a branch but the location does not contain one.
    """

    _fmt = 'Not a branch: "%(path)s": %(detail)s.'

    def __init__(
        self,
        path: str,
        detail: str | None = None,
        controldir: "ControlDir | None" = None,
    ) -> None:
        """Initialize with path and optional detail information.

        Args:
            path: The path that is not a branch.
            detail: Optional detail about why it's not a branch.
            controldir: Optional control directory object.
        """
        from . import osutils, urlutils

        BzrError.__init__(self)
        # Decode ``%xx`` escapes with the terminal encoding so paths
        # with non-ASCII characters show up as readable text rather
        # than ``%D0%A2...`` percent-escapes.
        self.path = urlutils.unescape_for_display(path, osutils.get_terminal_encoding())
        self.detail = detail
        self.controldir = controldir

    def __repr__(self) -> str:
        """Return developer-friendly string representation of the error."""
        return f"<{self.__class__.__name__} {self.__dict__!r}>"

    def _get_format_string(self) -> str | None:
        # GZ 2017-06-08: Not the best place to lazy fill detail in.
        if self.detail is None:
            self.detail = self._get_detail()
        if not self.detail:
            from .i18n import gettext

            return gettext('Not a branch: "%(path)s".')
        return super()._get_format_string()

    def _get_detail(self) -> str:
        if self.controldir is not None:
            try:
                self.controldir.open_repository()
            except NoRepositoryPresent:
                return ""
            except Exception as e:
                # Just ignore unexpected errors.  Raising arbitrary errors
                # during str(err) can provoke strange bugs.  Concretely
                # Launchpad's codehosting managed to raise NotBranchError
                # here, and then get stuck in an infinite loop/recursion
                # trying to str() that error.  All this error really cares
                # about that there's no working repository there, and if
                # open_repository() fails, there probably isn't.
                return e.__class__.__name__
            else:
                return "location is a repository"
        return ""


class NoSubmitBranch(PathError):
    """No submit branch configured.

    Raised when trying to access the submit branch but none has been configured.
    """

    _fmt = 'No submit branch available for branch "%(path)s"'

    def __init__(self, branch: "Branch") -> None:
        """Initialize with the branch that has no submit branch.

        Args:
            branch: The branch object that lacks a submit branch setting.
        """
        from . import urlutils

        self.path = urlutils.unescape_for_display(branch.base, "ascii")


class AlreadyControlDirError(PathError):
    """Control directory already exists.

    Raised when attempting to initialize a control directory where one already exists.
    """

    _fmt = 'A control directory already exists: "%(path)s".'


class AlreadyBranchError(PathError):
    """Location already contains a branch.

    Raised when attempting to create a branch where one already exists.
    """

    _fmt = 'Already a branch: "%(path)s".'


class InvalidBranchName(PathError):
    """Invalid branch name specified.

    Raised when a branch name contains invalid characters or format.
    """

    _fmt = "Invalid branch name: %(name)s"

    def __init__(self, name: str) -> None:
        """Initialize with the invalid branch name.

        Args:
            name: The invalid branch name.
        """
        PathError.__init__(self, name)
        self.name = name


class ParentBranchExists(AlreadyBranchError):
    """Parent branch already exists.

    Raised when attempting to create a parent branch that already exists.
    """

    _fmt = 'Parent branch already exists: "%(path)s".'


class BranchExistsWithoutWorkingTree(PathError):
    """Directory contains a branch but no working tree.

    Raised when a directory contains a branch but no working tree,
    and a working tree is expected or required.
    """

    _fmt = 'Directory contains a branch, but no working tree \
(use brz checkout if you wish to build a working tree): "%(path)s"'


class InaccessibleParent(PathError):
    """Parent directory is not accessible.

    Raised when a parent directory cannot be accessed given a base path
    and relative path.
    """

    _fmt = 'Parent not accessible given base "%(base)s" and relative path "%(path)s"'

    def __init__(self, path: str, base: str) -> None:
        """Initialize with path and base information.

        Args:
            path: The relative path that cannot be accessed.
            base: The base path used for resolution.
        """
        PathError.__init__(self, path)
        self.base = base


class NoRepositoryPresent(BzrError):
    """No repository present at location.

    Raised when a repository is expected but none is found at the given location.
    """

    _fmt = 'No repository present: "%(path)s"'

    def __init__(self, controldir: "ControlDir") -> None:
        """Initialize with the control directory that has no repository.

        Args:
            controldir: The control directory object that lacks a repository.
        """
        BzrError.__init__(self)
        # BzrDir-like controldirs expose a ``.transport`` attribute pointing
        # at the metadata directory; walk up one level for the user path.
        self.path = controldir.transport.clone("..").base  # type: ignore[attr-defined]


class UnsupportedFormatError(BzrError):
    """Unsupported branch format.

    Raised when encountering a branch format that is not supported by this version.
    """

    _fmt = (
        "Unsupported branch format: %(format)s\n"
        "If this is an older format, run 'brz upgrade'; if it is newer "
        "(created by a later Breezy or a plugin), upgrade Breezy or "
        "install the plugin."
    )


class UnsupportedVcs(UnsupportedFormatError):
    """Unsupported version control system.

    Raised when encountering a VCS that is not supported.
    """

    vcs: str

    _fmt = "Unsupported version control system: %(vcs)s"


class UnknownFormatError(BzrError):
    """Unknown format encountered.

    Raised when encountering a format that is not recognized.
    """

    _fmt = (
        "Unknown %(kind)s format: %(format)r.  This running Breezy "
        "(%(brz_version)s) does not know how to read it; the "
        "repository may have been created with a newer Breezy or by "
        "a plugin that is not installed here."
    )

    def __init__(self, format, kind: str = "branch") -> None:
        """Initialize with the unknown format information.

        Args:
            format: The unrecognized format.
            kind: The type of object with the unknown format.
        """
        import breezy as _breezy

        self.kind = kind
        self.format = format
        self.brz_version = _breezy.__version__


class IncompatibleFormat(BzrError):
    """Format is not compatible with control directory version.

    Raised when a format is not compatible with the control directory
    version being used.
    """

    _fmt = "Format %(format)s is not compatible with .bzr version %(controldir)s."

    def __init__(self, format, controldir_format) -> None:
        """Initialize with format compatibility information.

        Args:
            format: The format that is incompatible.
            controldir_format: The control directory format.
        """
        BzrError.__init__(self)
        self.format = format
        self.controldir = controldir_format


class ParseFormatError(BzrError):
    """Parse error in format file.

    Raised when a format file cannot be parsed due to syntax errors or
    invalid content.
    """

    _fmt = "Parse error on line %(lineno)d of %(format)s format: %(line)s"

    def __init__(self, format, lineno: int, line: str, text: str) -> None:
        """Initialize with parse error details.

        Args:
            format: The format being parsed.
            lineno: The line number where the error occurred.
            line: The problematic line content.
            text: The full text being parsed.
        """
        BzrError.__init__(self)
        self.format = format
        self.lineno = lineno
        self.line = line
        self.text = text


class IncompatibleRepositories(BzrError):
    """Two repositories are not compatible.

    Raised when attempting an operation between two repositories that have
    incompatible formats or features.

    Note:
        The source and target repositories are permitted to be strings:
        this exception is thrown from the smart server and may refer to a
        repository the client hasn't opened.
    """

    _fmt = "%(target)s\nis not compatible with\n%(source)s\n%(details)s"

    def __init__(self, source, target, details: str | None = None) -> None:
        """Initialize with repository compatibility information.

        Args:
            source: The source repository (may be a string).
            target: The target repository (may be a string).
            details: Optional details about the incompatibility.
        """
        if details is None:
            details = "(no details)"
        BzrError.__init__(self, target=target, source=source, details=details)


class IncompatibleRevision(BzrError):
    """Revision is not compatible with repository format.

    Raised when a revision cannot be processed by the current repository
    format, typically during format upgrades or downgrades.
    """

    _fmt = "Revision is not compatible with %(repo_format)s"

    def __init__(self, repo_format) -> None:
        """Initialize with repository format information.

        Args:
            repo_format: The repository format that is incompatible.
        """
        BzrError.__init__(self)
        self.repo_format = repo_format


class AlreadyVersionedError(BzrError):
    """Path is already versioned but was expected not to be.

    Raised when attempting to add a path to version control that is
    already under version control.
    """

    _fmt = "%(context_info)s%(path)s is already versioned."

    def __init__(self, path: str, context_info: str | None = None) -> None:
        """Initialize with path and context information.

        Args:
            path: The path which is versioned, in user-friendly form.
            context_info: Optional context information explaining why this
                path was expected not to be versioned.
        """
        BzrError.__init__(self)
        self.path = path
        if context_info is None:
            self.context_info = ""
        else:
            self.context_info = context_info + ". "


class PathsNotVersionedError(BzrError):
    """Multiple paths are not versioned.

    Raised when reporting that several paths are not under version control
    when they were expected to be.
    """

    _fmt = "%(path_prefix)s not versioned: %(paths_as_string)s"

    def __init__(self, paths: list) -> None:
        """Initialize with a list of non-versioned paths.

        Args:
            paths: List of paths that are not versioned.
        """
        from .osutils import quotefn

        BzrError.__init__(self)
        self.paths = paths
        self.path_prefix = "Path is" if len(paths) == 1 else "Paths are"
        self.paths_as_string = " ".join([quotefn(p) for p in paths])


class PathsDoNotExist(BzrError):
    """Multiple paths do not exist.

    Raised when reporting that paths are neither versioned nor present in
    the working tree.
    """

    _fmt = "Path(s) do not exist: %(paths_as_string)s%(extra)s"

    def __init__(self, paths: list, extra: str | None = None) -> None:
        """Initialize with a list of non-existent paths.

        Args:
            paths: List of paths that do not exist.
            extra: Optional additional error information.
        """
        # circular import
        from .osutils import quotefn

        BzrError.__init__(self)
        self.paths = paths
        self.paths_as_string = " ".join([quotefn(p) for p in paths])
        if extra:
            self.extra = ": " + str(extra)
        else:
            self.extra = ""


class BadFileKindError(BzrError):
    """Cannot operate on file of unsupported kind.

    Raised when attempting to perform an operation on a file whose type
    (kind) is not supported by the current operation.
    """

    _fmt = 'Cannot operate on "%(filename)s" of unsupported kind "%(kind)s"'

    def __init__(self, filename: str, kind: str) -> None:
        """Initialize with filename and file kind.

        Args:
            filename: The name of the file with unsupported kind.
            kind: The unsupported file kind.
        """
        BzrError.__init__(self, filename=filename, kind=kind)


class ForbiddenControlFileError(BzrError):
    """Cannot operate on a control file.

    Raised when attempting to perform a user operation on a file that is
    part of the version control system's internal control structure.
    """

    _fmt = 'Cannot operate on "%(filename)s" because it is a control file'


class LockError(BzrError):
    """A lock-related error in breezy.

    This is the breezy concept of a lock error: it covers repository,
    branch and working-tree locks. Transport-level file lock contention
    raised by dromedary (LockContention/LockFailed) is intentionally a
    separate hierarchy and is translated at the boundary by callers
    that operate on a transport directly (see TransportLock).
    """

    _fmt = "Lock error: %(msg)s"

    internal_error = False

    def __init__(self, msg: str = "") -> None:
        """Create a lock error with an optional message."""
        BzrError.__init__(self)
        self.msg = msg


class LockContention(LockError):
    """A lock could not be acquired because something else holds it."""

    _fmt = (
        'Could not acquire lock "%(lock)s"%(msg)s.\n'
        'Try "brz break-lock" after confirming no other process holds it.'
    )

    internal_error = False

    def __init__(self, lock, msg: str | OSError = "") -> None:
        """Create a lock contention error for ``lock``."""
        BzrError.__init__(self)
        self.lock = lock
        # Keep ``msg`` as a trailing clause, so blank msgs don't produce a
        # dangling colon.
        self.msg = f": {self._friendly_msg(msg)}" if msg else ""

    @staticmethod
    def _friendly_msg(msg):
        """Translate an EAGAIN/EACCES OSError into an actionable hint.

        Turns an OSError like ``[Errno 11] Resource temporarily unavailable``
        into something an end user can act on: another ``brz`` process (or a
        plugin running in the same tree) is already holding the lock.
        """
        if isinstance(msg, OSError) and msg.errno in (errno.EAGAIN, errno.EACCES):
            return "another brz process is holding this lock"
        return msg


class LockFailed(LockError):
    """A lock could not be created."""

    _fmt = "Cannot lock %(lock)s: %(why)s"

    internal_error = False

    def __init__(self, lock, why) -> None:
        """Create a lock failed error for ``lock`` with reason ``why``."""
        BzrError.__init__(self)
        self.lock = lock
        self.why = why
        self.msg = ""


class LockActive(LockError):
    """Lock is currently active and cannot be broken.

    Raised when attempting to break a lock that is still in use.
    """

    _fmt = "The lock for '%(lock_description)s' is in use and cannot be broken."

    internal_error = False

    def __init__(self, lock_description: str) -> None:
        """Initialize with a description of the active lock.

        Args:
            lock_description: Description of the lock that is active.
        """
        self.lock_description = lock_description


class CommitNotPossible(LockError):
    """Commit attempted without write lock.

    Raised when a commit is attempted but no write lock is held.
    """

    _fmt = "A commit was attempted but we do not have a write lock open."

    def __init__(self) -> None:
        """Initialize the CommitNotPossible exception."""
        pass


class AlreadyCommitted(LockError):
    """Rollback requested but not possible.

    Raised when a rollback is requested but cannot be accomplished.
    """

    _fmt = "A rollback was requested, but is not able to be accomplished."

    def __init__(self) -> None:
        """Initialize the AlreadyCommitted exception."""
        pass


class UnlockableTransport(LockError):
    """Transport cannot be locked because it is read-only.

    Raised when attempting to acquire a lock on a transport that is
    read-only and therefore cannot be locked.
    """

    internal_error = False

    _fmt = "Cannot lock: transport is read only: %(transport)s"

    def __init__(self, transport: "Transport") -> None:
        """Initialize with the read-only transport.

        Args:
            transport: The transport that cannot be locked.
        """
        self.transport = transport


class LockBroken(LockError):
    """Lock was broken while still open.

    Raised when a lock is forcibly broken while it was still being used,
    which may indicate storage consistency issues.
    """

    _fmt = "Lock was broken while still open: %(lock)s - check storage consistency!"

    internal_error = False

    def __init__(self, lock) -> None:
        """Initialize with the broken lock.

        Args:
            lock: The lock that was broken while open.
        """
        self.lock = lock


class LockBreakMismatch(LockError):
    """Lock break attempted on wrong lock holder.

    Raised when attempting to break a lock that was released and re-acquired
    by a different holder than the one being targeted for breaking.
    """

    _fmt = (
        "Lock was released and re-acquired before being broken:"
        " %(lock)s: held by %(holder)r, wanted to break %(target)r"
    )

    internal_error = False

    def __init__(self, lock, holder, target) -> None:
        """Initialize with lock holder information.

        Args:
            lock: The lock that has a holder mismatch.
            holder: The current holder of the lock.
            target: The target holder that was expected to be broken.
        """
        self.lock = lock
        self.holder = holder
        self.target = target


class LockCorrupt(LockError):
    """Lock file is corrupted.

    Raised when a lock appears to be held but the lock file contains
    corrupted or invalid data.
    """

    _fmt = (
        "Lock is apparently held, but corrupted: %(corruption_info)s\n"
        "Use 'brz break-lock' to clear it"
    )

    internal_error = False

    def __init__(self, corruption_info: str, file_data: bytes | None = None) -> None:
        """Initialize with corruption information.

        Args:
            corruption_info: Information about how the lock is corrupted.
            file_data: Optional raw file data from the corrupted lock.
        """
        self.corruption_info = corruption_info
        self.file_data = file_data


class LockNotHeld(LockError):
    """Lock is not currently held.

    Raised when attempting an operation that requires holding a specific
    lock, but that lock is not currently held by the caller.
    """

    _fmt = "Lock not held: %(lock)s"

    internal_error = False

    def __init__(self, lock) -> None:
        """Initialize with the lock that is not held.

        Args:
            lock: The lock that is not held.
        """
        self.lock = lock


class TokenLockingNotSupported(LockError):
    """Object does not support token-based locking.

    Raised when attempting to use token-based locking on an object that
    does not support this feature.
    """

    _fmt = "The object %(obj)s does not support token specifying a token when locking."

    def __init__(self, obj) -> None:
        """Initialize with the object that doesn't support token locking.

        Args:
            obj: The object that does not support token locking.
        """
        self.obj = obj


class TokenMismatch(LockBroken):
    """Lock token mismatch.

    Raised when the provided lock token does not match the expected
    lock token, indicating that the lock may have been broken and
    re-acquired by another process.
    """

    _fmt = "The lock token %(given_token)r does not match lock token %(lock_token)r."

    internal_error = True

    def __init__(
        self,
        given_token: bytes | str | None,
        lock_token: bytes | str | None,
    ) -> None:
        """Initialize with token information.

        Args:
            given_token: The token that was provided.
            lock_token: The token that was expected.
        """
        self.given_token = given_token
        self.lock_token = lock_token


class UpgradeReadonly(BzrError):
    """Cannot upgrade read-only location.

    Raised when attempting to upgrade a repository or branch at a read-only
    URL where write access is required for the upgrade process.
    """

    _fmt = "Upgrade URL cannot work with readonly URLs."


class UpToDateFormat(BzrError):
    """Control directory format is already up to date.

    Raised when attempting to upgrade a control directory format that is
    already at the most recent version.
    """

    _fmt = "The control directory %(format)s is already at the most recent format."

    def __init__(self, format) -> None:
        """Initialize with the format that is already up to date.

        Args:
            format: The format that is already current.
        """
        BzrError.__init__(self)
        self.format = format


class NoSuchRevision(InternalBzrError):
    """Revision does not exist in branch.

    Raised when attempting to access a revision that does not exist
    in the specified branch or revision store.
    """

    revision: bytes

    _fmt = "%(branch)s has no revision %(revision)s"

    def __init__(self, branch, revision: bytes | int | str | tuple[bytes, ...]) -> None:
        """Initialize with branch and revision information.

        Args:
            branch: The branch where the revision was not found.
                   May be an internal object like a KnitRevisionStore.
            revision: The revision that was not found.
        """
        BzrError.__init__(self, branch=branch, revision=revision)


class RangeInChangeOption(BzrError):
    """Revision range provided to --change option.

    Raised when a revision range is provided to the --change option
    which only accepts single revisions.
    """

    _fmt = "Option --change does not accept revision ranges"


class NoSuchRevisionSpec(BzrError):
    """No revision specification namespace registered.

    Raised when attempting to parse a revision specification string
    that does not match any registered namespace.
    """

    _fmt = "No namespace registered for string: %(spec)r"

    def __init__(self, spec: str) -> None:
        """Initialize with the invalid revision specification.

        Args:
            spec: The revision specification string that has no namespace.
        """
        BzrError.__init__(self, spec=spec)


class NoSuchRevisionInTree(NoSuchRevision):
    """Revision is not accessible in tree.

    Raised when using Tree.revision_tree() and the requested revision
    is not present or accessible in the tree.
    """

    _fmt = "The revision id {%(revision_id)s} is not present in the tree %(tree)s."

    def __init__(self, tree: "Tree", revision_id: bytes) -> None:
        """Initialize with tree and revision information.

        Args:
            tree: The tree where the revision was not found.
            revision_id: The revision ID that is not present in the tree.
        """
        BzrError.__init__(self)
        self.tree = tree
        self.revision_id = revision_id


class AppendRevisionsOnlyViolation(BzrError):
    """Operation would violate append_revisions_only setting.

    Raised when attempting an operation that would change the main history
    of a branch that has the append_revisions_only setting enabled.
    """

    _fmt = (
        "Operation denied because it would change the main history,"
        " which is not permitted by the append_revisions_only setting on"
        ' branch "%(location)s".'
    )

    def __init__(self, location: str) -> None:
        """Initialize with the branch location.

        Args:
            location: The location of the branch with append_revisions_only set.
        """
        import breezy.urlutils as urlutils

        location = urlutils.unescape_for_display(location, "ascii")
        BzrError.__init__(self, location=location)


class DivergedBranches(BzrError):
    """Branches have diverged.

    Raised when two branches have diverged and no longer share a common
    recent history, requiring a merge to reconcile them.
    """

    _fmt = "%(msg)s"

    _default_msg = (
        "These branches have diverged."
        " Use the missing command to see how.\n"
        "Use the merge command to reconcile them."
    )

    _unrelated_msg = (
        "These branches have no common ancestor and may be unrelated.  "
        "Check that you are operating on the intended branches."
    )

    def __init__(
        self,
        branch1: "Branch | Repository",
        branch2: "Branch | Repository | None",
        msg: str | None = None,
    ) -> None:
        """Initialize with the two diverged branches.

        Args:
            branch1: The first diverged branch.
            branch2: The second diverged branch.
            msg: Message to show, or None to pick one based on whether the
                branches are related.
        """
        self.branch1 = branch1
        self.branch2 = branch2
        if msg is None:
            msg = self._pick_message()
        self.msg = msg

    def _pick_message(self) -> str:
        """Choose a message depending on whether the branches are unrelated.

        If the two branches don't actually share a common ancestor we're
        not talking about classic divergence; say so.
        Failures of the probe fall back to the default message.
        """
        from .branch import Branch

        if not isinstance(self.branch1, Branch) or not isinstance(self.branch2, Branch):
            return self._default_msg
        try:
            graph = self.branch1.repository.get_graph(self.branch2.repository)
            lca = graph.find_lca(
                self.branch1.last_revision(), self.branch2.last_revision()
            )
            # ``find_lca`` returns a set of common ancestors; the NULL
            # revision is "every revision descends from it", not useful
            # ancestry.
            from .revision import NULL_REVISION

            real_lca = {r for r in lca if r != NULL_REVISION}
            if not real_lca:
                return self._unrelated_msg
        except (BzrError, TransportError):
            # Repository or graph trouble; we are only producing an error
            # message so fall through to the plain text.
            pass
        return self._default_msg


class NotLefthandHistory(InternalBzrError):
    """History does not follow left-hand parents.

    Raised when a supplied history does not follow the left-hand parent
    convention, which is required for certain operations.
    """

    _fmt = "Supplied history does not follow left-hand parents"

    def __init__(self, history: list) -> None:
        """Initialize with the invalid history.

        Args:
            history: The history that does not follow left-hand parents.
        """
        BzrError.__init__(self, history=history)


class UnrelatedBranches(BzrError):
    """Branches have no common ancestor.

    Raised when attempting to merge or compare branches that have no
    common ancestor and no merge base revision was specified.
    """

    _fmt = "Branches have no common ancestor, and no merge base revision was specified."


class CannotReverseCherrypick(BzrError):
    """Selected merge cannot perform reverse cherrypicks.

    Raised when the selected merge algorithm does not support reverse
    cherrypick operations. Alternative merge algorithms should be used.
    """

    _fmt = "Selected merge cannot perform reverse cherrypicks.  Try merge3 or diff3."


class NoCommonRoot(BzrError):
    """Revisions are not derived from the same root.

    Raised when attempting an operation on revisions that do not share
    a common root revision.
    """

    _fmt = (
        "Revisions are not derived from the same root: %(revision_a)s %(revision_b)s."
    )

    def __init__(self, revision_a: bytes, revision_b: bytes) -> None:
        """Initialize with the two revisions.

        Args:
            revision_a: The first revision.
            revision_b: The second revision.
        """
        BzrError.__init__(self, revision_a=revision_a, revision_b=revision_b)


class NotAncestor(BzrError):
    """Revision is not an ancestor of another revision.

    Raised when attempting an operation that requires one revision to be
    an ancestor of another, but the ancestry relationship does not exist.
    """

    _fmt = "Revision %(rev_id)s is not an ancestor of %(not_ancestor_id)s"

    def __init__(self, rev_id: bytes, not_ancestor_id: bytes) -> None:
        """Initialize with revision information.

        Args:
            rev_id: The revision that is not an ancestor.
            not_ancestor_id: The revision that was expected to be a descendant.
        """
        BzrError.__init__(self, rev_id=rev_id, not_ancestor_id=not_ancestor_id)


class NoCommits(BranchError):
    """Branch has no commits.

    Raised when attempting an operation that requires commits on a branch
    that has no revision history.
    """

    _fmt = "Branch %(branch)s has no commits."


class UnlistableStore(BzrError):
    """Store is not listable.

    Raised when attempting to list the contents of a store that does
    not support listing operations.
    """

    def __init__(self, store) -> None:
        """Initialize with the non-listable store.

        Args:
            store: The store that is not listable.
        """
        BzrError.__init__(self, f"Store {store} is not listable")


class UnlistableBranch(BzrError):
    """Branch stores are not listable.

    Raised when attempting to list the stores of a branch that does
    not support listing operations.
    """

    def __init__(self, br: "Branch") -> None:
        """Initialize with the branch with non-listable stores.

        Args:
            br: The branch whose stores are not listable.
        """
        BzrError.__init__(self, f"Stores for branch {br} are not listable")


class BoundBranchOutOfDate(BzrError):
    """Bound branch is out of date with master.

    Raised when a bound branch is behind its master branch and needs
    to be updated before certain operations can proceed.
    """

    _fmt = (
        "Bound branch %(branch)s is out of date with master branch"
        " %(master)s.%(extra_help)s"
    )

    def __init__(self, branch: "Branch", master: "Branch") -> None:
        """Initialize with branch and master information.

        Args:
            branch: The bound branch that is out of date.
            master: The master branch that is ahead.
        """
        BzrError.__init__(self)
        self.branch = branch
        self.master = master
        self.extra_help = ""


class BoundBranchAhead(BzrError):
    """Bound branch has commits that its master branch lacks."""

    _fmt = "Local branch is ahead of master."


class CommitToDoubleBoundBranch(BzrError):
    """Cannot commit to a doubly-bound branch.

    Raised when attempting to commit to a branch that is bound to a master
    which is itself bound to another remote branch, creating an unsupported
    double-binding scenario.
    """

    _fmt = (
        "Cannot commit to branch %(branch)s."
        " It is bound to %(master)s, which is bound to %(remote)s."
    )

    def __init__(self, branch: "Branch", master: "Branch", remote: "Branch") -> None:
        """Initialize with branch binding information.

        Args:
            branch: The branch being committed to.
            master: The master branch that the branch is bound to.
            remote: The remote branch that the master is bound to.
        """
        BzrError.__init__(self)
        self.branch = branch
        self.master = master
        self.remote = remote


class OverwriteBoundBranch(BzrError):
    """Cannot overwrite a bound branch.

    Raised when attempting to pull with --overwrite to a branch that is
    bound to a master, which is not allowed.
    """

    _fmt = "Cannot pull --overwrite to a branch which is bound %(branch)s"

    def __init__(self, branch: "Branch") -> None:
        """Initialize with the bound branch.

        Args:
            branch: The bound branch that cannot be overwritten.
        """
        BzrError.__init__(self)
        self.branch = branch


class BoundBranchConnectionFailure(BzrError):
    """Failed to connect to target of bound branch.

    Raised when a bound branch cannot connect to its master branch,
    preventing synchronization operations.
    """

    _fmt = (
        "Unable to connect to target of bound branch %(branch)s"
        " => %(target)s: %(error)s"
        "\nUse ``brz commit --local`` to commit locally without "
        "contacting the master, or ``brz unbind`` to stop mirroring "
        "commits to the master."
    )

    def __init__(self, branch: "Branch", target: str, error: str) -> None:
        """Initialize with connection failure details.

        Args:
            branch: The bound branch that failed to connect.
            target: The target master branch.
            error: The connection error that occurred.
        """
        BzrError.__init__(self)
        self.branch = branch
        self.target = target
        self.error = error


# VersionedFile errors are now owned by bzrformats; re-export so
# existing breezy.errors.X imports keep working.  Same for the
# transaction/read-only lock errors raised by bzrformats.weave and
# bzrformats.versionedfile — keeping a separate copy here would
# break ``assertRaises(breezy.errors.ReadOnlyError, ...)`` against
# exceptions raised inside bzrformats.


class ReadOnlyError(LockError):
    """A write attempt was made in a read-only transaction."""

    _fmt = "A write attempt was made in a read only transaction on %(obj)s"

    def __init__(self, obj) -> None:
        """Create a new ReadOnlyError for obj."""
        BzrError.__init__(self, obj=obj)
        self.obj = obj


class ReadOnlyMaster(ReadOnlyError):
    """The master of a bound branch can not be written to."""

    internal_error = False
    _fmt = "The master branch at %(location)s is read-only."

    def __init__(self, location: str) -> None:
        """Create a new ReadOnlyMaster for the branch at location."""
        super().__init__(location)
        self.location = location


class ReadOnlyObjectDirtiedError(ReadOnlyError):
    """Cannot change object in a read-only transaction."""

    _fmt = "Cannot change object %(obj)r in read only transaction"

    def __init__(self, obj) -> None:
        """Create a new ReadOnlyObjectDirtiedError for obj."""
        ReadOnlyError.__init__(self, obj=obj)


class NoSuchExportFormat(BzrError):
    """Export format not supported.

    Raised when attempting to export to a format that is not
    supported by the export system.
    """

    _fmt = "Export format %(format)r not supported"

    def __init__(self, format) -> None:
        """Initialize with the unsupported format.

        Args:
            format: The export format that is not supported.
        """
        BzrError.__init__(self)
        self.format = format


from dromedary.errors import TransportError


class UnexpectedProtocolVersionMarker(TransportError):
    """Unexpected protocol version marker received.

    Raised when receiving a protocol version marker that is not
    recognized or expected.
    """

    _fmt = "Received bad protocol version marker:\n%(marker)s"

    def __init__(self, marker: bytes | str) -> None:
        """Initialize with the unexpected marker.

        Args:
            marker: The unexpected protocol version marker.
        """
        # The marker often contains the human-readable body of an
        # underlying error from the server (for instance a lock-contention
        # message), which has real newlines in it.  Render those as
        # newlines rather than ``\n`` escape sequences so the user can
        # actually read it.
        if isinstance(marker, bytes):
            marker = marker.decode("utf-8", errors="replace")
        self.marker = marker


class SocketConnectionError(ConnectionError):
    """Socket connection error.

    Raised when a socket connection fails.
    """

    def __init__(
        self,
        host: str,
        port: int | None = None,
        msg: str | None = None,
        orig_error: BaseException | None = None,
    ) -> None:
        """Initialize with connection details.

        Args:
            host: The hostname that connection failed to.
            port: Optional port number.
            msg: Optional error message.
            orig_error: Optional original exception.
        """
        if msg is None:
            msg = "Failed to connect to"
        detail = "" if orig_error is None else f"; {orig_error}"
        self.host = host
        self.port = "" if port is None else f":{port}"
        ConnectionError.__init__(self, f"{msg} {host}{self.port}{detail}")


class ConnectionTimeout(ConnectionError):
    """Connection timeout error.

    Raised when a connection times out.
    """

    _fmt = "Connection Timeout: %(msg)s%(orig_error)s"

    def __init__(self, msg=None, orig_error=None):
        """Initialize with timeout details.

        Args:
            msg: Optional timeout message.
            orig_error: Optional original exception that caused the timeout.
        """
        if orig_error is None:
            orig_error = ""
        else:
            orig_error = "; " + str(orig_error)
        if msg is None:
            msg = "Connection timed out"
        ConnectionError.__init__(self, f"{msg}{orig_error}")


from dromedary.errors import InvalidHttpResponse


class InvalidHttpContentType(InvalidHttpResponse):
    """Invalid HTTP Content-Type header.

    Raised when an HTTP response contains an unexpected or invalid Content-Type header.
    """

    _fmt = 'Invalid http Content-type "%(ctype)s" for %(path)s: %(msg)s'

    def __init__(self, path: str, ctype: str, msg: str) -> None:
        """Initialize with path, content type and error message.

        Args:
            path: The path that returned the invalid content type.
            ctype: The invalid content type header value.
            msg: Error message describing the invalid content type.
        """
        self.ctype = ctype
        InvalidHttpResponse.__init__(self, path, msg)


class DependencyNotPresent(BzrError):
    """Required dependency not present.

    Raised when a required Python library or external dependency is not available.
    """

    _fmt = 'Unable to import library "%(library)s": %(error)s'

    def __init__(self, library: str, error) -> None:
        """Create an error recording that ``library`` failed to import."""
        BzrError.__init__(self, library=library, error=error)


class ConflictsInTree(BzrError):
    """Working tree has unresolved conflicts.

    Raised when attempting an operation that requires no conflicts but
    conflicts are present in the working tree.
    """

    _fmt = "Working tree has conflicts."


class WorkingTreeNotRevision(BzrError):
    """Working tree has changed since last commit.

    Raised when the working tree has uncommitted changes but the operation
    requires it to be unchanged.
    """

    _fmt = (
        "The working tree for %(basedir)s has changed since"
        " the last commit, but weave merge requires that it be"
        " unchanged"
    )

    def __init__(self, tree: "WorkingTree") -> None:
        """Initialize with the changed working tree.

        Args:
            tree: The working tree that has uncommitted changes.
        """
        BzrError.__init__(self, basedir=tree.basedir)


class WritingCompleted(InternalBzrError):
    """Writing to request already completed.

    Raised when attempting to write to a MediumRequest that has already
    finished its writing phase.
    """

    _fmt = (
        "The MediumRequest '%(request)s' has already had finish_writing "
        "called upon it - accept bytes may not be called anymore."
    )

    def __init__(self, request: "MediumRequest") -> None:
        """Initialize with the completed request.

        Args:
            request: The MediumRequest that has already completed writing.
        """
        self.request = request


class WritingNotComplete(InternalBzrError):
    """Writing to request not yet completed.

    Raised when attempting to read from a MediumRequest before the writing
    phase has been completed with finish_writing.
    """

    _fmt = (
        "The MediumRequest '%(request)s' has not has finish_writing "
        "called upon it - until the write phase is complete no "
        "data may be read."
    )

    def __init__(self, request: "MediumRequest") -> None:
        """Initialize with the incomplete request.

        Args:
            request: The MediumRequest that has not completed writing.
        """
        self.request = request


class NotConflicted(BzrError):
    """File is not conflicted.

    Raised when attempting a conflict resolution operation on a file that
    is not actually conflicted.
    """

    _fmt = "File %(filename)s is not conflicted."

    def __init__(self, filename: str) -> None:
        """Initialize with the non-conflicted filename.

        Args:
            filename: Name of the file that is not conflicted.
        """
        BzrError.__init__(self)
        self.filename = filename


class MediumNotConnected(InternalBzrError):
    """Medium is not connected.

    Raised when attempting to use a medium that is not connected.
    """

    _fmt = """The medium '%(medium)s' is not connected."""

    def __init__(self, medium) -> None:
        """Initialize with the disconnected medium.

        Args:
            medium: The medium that is not connected.
        """
        self.medium = medium


class MustUseDecorated(Exception):
    """Decorating function requests original command.

    Raised by a decorating function to indicate that the original command should be used.
    """

    _fmt = "A decorating function has requested its original command be used."


class NoBundleFound(BzrError):
    """No bundle found in file.

    Raised when expecting to find a bundle in a file but none is present.
    """

    _fmt = 'No bundle was found in "%(filename)s".'

    def __init__(self, filename: str) -> None:
        """Initialize with the filename that contains no bundle.

        Args:
            filename: The filename that was expected to contain a bundle.
        """
        BzrError.__init__(self)
        self.filename = filename


class BundleNotSupported(BzrError):
    """Bundle version not supported.

    Raised when encountering a bundle with an unsupported version.
    """

    _fmt = "Unable to handle bundle version %(version)s: %(msg)s"

    def __init__(self, version: str, msg: str) -> None:
        """Initialize with version and message information.

        Args:
            version: The unsupported bundle version.
            msg: Error message describing the issue.
        """
        BzrError.__init__(self)
        self.version = version
        self.msg = msg


class MissingText(BzrError):
    """Text revision missing from branch.

    Raised when a branch is missing a specific text revision for a file that is
    needed for an operation.
    """

    _fmt = "Branch %(base)s is missing revision %(text_revision)s of %(file_id)s"

    def __init__(self, branch: "Branch", text_revision: bytes, file_id: bytes) -> None:
        """Initialize with branch and missing text information.

        Args:
            branch: The branch that is missing the text revision.
            text_revision: The revision ID of the missing text.
            file_id: The file ID of the file that is missing text.
        """
        BzrError.__init__(self)
        self.branch = branch
        self.base = branch.base
        self.text_revision = text_revision
        self.file_id = file_id


class DuplicateKey(BzrError):
    """Duplicate key in map.

    Raised when attempting to add a key that already exists in a map.
    """

    _fmt = "Key %(key)s is already present in map"


class DuplicateHelpPrefix(BzrError):
    """Help prefix appears multiple times in search path.

    Raised when a help prefix is registered multiple times in the help search path.
    """

    _fmt = "The prefix %(prefix)s is in the help search path twice."

    def __init__(self, prefix: str) -> None:
        """Initialize with the duplicate prefix.

        Args:
            prefix: The help prefix that appears multiple times.
        """
        self.prefix = prefix


class BzrBadParameter(InternalBzrError):
    """Base class for bad parameter errors.

    This exception should never be thrown directly, but serves as a base class for all
    parameter-to-function errors.
    """

    _fmt = "Bad parameter: %(param)r"

    def __init__(self, param) -> None:
        """Initialize with the bad parameter.

        Args:
            param: The parameter that is invalid.
        """
        BzrError.__init__(self)
        self.param = param


class BzrBadParameterNotUnicode(BzrBadParameter):
    """Parameter is not unicode or UTF-8.

    Raised when a parameter that must be unicode or UTF-8 encoded is provided
    in a different encoding.
    """

    _fmt = "Parameter %(param)s is neither unicode nor utf8."


class BzrMoveFailedError(BzrError):
    """File move operation failed.

    Raised when a file or directory move operation cannot be completed.
    """

    _fmt = "Could not move %(from_path)s%(operator)s %(to_path)s%(_has_extra)s%(extra)s"

    def __init__(
        self,
        from_path: str = "",
        to_path: str = "",
        extra: str | None = None,
    ) -> None:
        """Initialize with move operation details.

        Args:
            from_path: The source path for the move operation.
            to_path: The destination path for the move operation.
            extra: Optional additional error information.
        """
        from .osutils import splitpath

        BzrError.__init__(self)
        if extra:
            self.extra, self._has_extra = extra, ": "
        else:
            self.extra = self._has_extra = ""

        has_from = len(from_path) > 0
        has_to = len(to_path) > 0
        if has_from:
            self.from_path = splitpath(from_path)[-1]
        else:
            self.from_path = ""

        if has_to:
            self.to_path = splitpath(to_path)[-1]
        else:
            self.to_path = ""

        self.operator = ""
        if has_from and has_to:
            self.operator = " =>"
        elif has_from:
            self.from_path = "from " + from_path
        elif has_to:
            self.operator = "to"
        else:
            self.operator = "file"


class BzrRenameFailedError(BzrMoveFailedError):
    """File rename operation failed.

    Raised when a file or directory rename operation cannot be completed.
    """

    _fmt = (
        "Could not rename %(from_path)s%(operator)s %(to_path)s%(_has_extra)s%(extra)s"
    )

    def __init__(self, from_path: str, to_path: str, extra: str | None = None) -> None:
        """Initialize with rename operation details.

        Args:
            from_path: The source path for the rename operation.
            to_path: The destination path for the rename operation.
            extra: Optional additional error information.
        """
        BzrMoveFailedError.__init__(self, from_path, to_path, extra)


class BzrBadParameterNotString(BzrBadParameter):
    """Parameter is not a string.

    Raised when a parameter that must be a string or unicode string is provided
    with a different type.
    """

    _fmt = "Parameter %(param)s is not a string or unicode string."


class BzrBadParameterMissing(BzrBadParameter):
    """Required parameter is missing.

    Raised when a required parameter is not provided to a function or method.
    """

    _fmt = "Parameter %(param)s is required but not present."


class BzrBadParameterUnicode(BzrBadParameter):
    """Parameter is unicode but bytes expected.

    Raised when a unicode parameter is provided but only byte strings are permitted.
    """

    _fmt = "Parameter %(param)s is unicode but only byte-strings are permitted."


class BzrBadParameterContainsNewline(BzrBadParameter):
    """Parameter contains invalid newline character.

    Raised when a parameter contains a newline character where it is not permitted.
    """

    _fmt = "Parameter %(param)s contains a newline."


class UninitializableFormat(BzrError):
    """Format cannot be initialized by current Breezy version.

    Raised when attempting to initialize a format that is not supported by the current
    version of Breezy.
    """

    _fmt = "Format %(format)s cannot be initialised by this version of brz."

    def __init__(self, format) -> None:
        """Initialize with the uninitializable format.

        Args:
            format: The format that cannot be initialized.
        """
        BzrError.__init__(self)
        self.format = format


class BadConversionTarget(BzrError):
    """Invalid conversion target format.

    Raised when attempting to convert from one format to another format that is
    not a valid conversion target.
    """

    _fmt = (
        "Cannot convert from format %(from_format)s to format %(format)s."
        "    %(problem)s"
    )

    def __init__(self, problem: str, format, from_format=None) -> None:
        """Initialize with conversion problem details.

        Args:
            problem: Description of the conversion problem.
            format: The target format that cannot be converted to.
            from_format: Optional source format being converted from.
        """
        BzrError.__init__(self)
        self.problem = problem
        self.format = format
        self.from_format = from_format or "(unspecified)"


class NoDiffFound(BzrError):
    """No appropriate diff tool found for file.

    Raised when no suitable diff tool can be found to generate differences for a specific file.
    """

    _fmt = 'Could not find an appropriate Differ for file "%(path)s"'

    def __init__(self, path: str) -> None:
        """Initialize with the path that has no diff tool.

        Args:
            path: The file path for which no diff tool was found.
        """
        BzrError.__init__(self, path)


class ExecutableMissing(BzrError):
    """Required executable not found on system.

    Raised when a required external executable cannot be found in the system PATH.
    """

    _fmt = "%(exe_name)s could not be found on this machine"

    def __init__(self, exe_name: str) -> None:
        """Initialize with the missing executable name.

        Args:
            exe_name: Name of the executable that could not be found.
        """
        BzrError.__init__(self, exe_name=exe_name)


class NoDiff(BzrError):
    """Diff tool is not installed.

    Raised when the diff utility is not installed on the system but is required for an operation.
    """

    _fmt = "Diff is not installed on this machine: %(msg)s"

    def __init__(self, msg: str) -> None:
        """Initialize with error message.

        Args:
            msg: Description of the diff installation issue.
        """
        BzrError.__init__(self, msg=msg)


class NoDiff3(BzrError):
    """Diff3 tool is not installed.

    Raised when the diff3 utility is not installed on the system but is required for three-way merging.
    """

    _fmt = "Diff3 is not installed on this machine."


class ExistingLimbo(BzrError):
    """Tree contains leftover limbo directory.

    Raised when a tree contains a leftover limbo directory from a failed operation
    that needs to be cleaned up before proceeding.
    """

    _fmt = """This tree contains left-over files from a failed operation.
    Please examine %(limbo_dir)s to see if it contains any files you wish to
    keep, and delete it when you are done."""

    def __init__(self, limbo_dir: str) -> None:
        """Initialize with limbo directory path.

        Args:
            limbo_dir: Path to the leftover limbo directory.
        """
        BzrError.__init__(self)
        self.limbo_dir = limbo_dir


class ExistingPendingDeletion(BzrError):
    """Tree contains leftover pending deletion directory.

    Raised when a tree contains a leftover pending deletion directory from a failed
    operation that needs to be cleaned up before proceeding.
    """

    _fmt = """This tree contains left-over files from a failed operation.
    Please examine %(pending_deletion)s to see if it contains any files you
    wish to keep, and delete it when you are done."""

    def __init__(self, pending_deletion: str) -> None:
        """Initialize with pending deletion directory path.

        Args:
            pending_deletion: Path to the leftover pending deletion directory.
        """
        BzrError.__init__(self, pending_deletion=pending_deletion)


class ImmortalPendingDeletion(BzrError):
    """Cannot delete transform temporary directory.

    Raised when a transform temporary directory cannot be deleted, possibly due to
    permission issues or files being in use.
    """

    _fmt = (
        "Unable to delete transform temporary directory "
        "%(pending_deletion)s.  Please examine %(pending_deletion)s to see if it "
        "contains any files you wish to keep, and delete it when you are done."
    )

    def __init__(self, pending_deletion: str) -> None:
        """Initialize with pending deletion directory path.

        Args:
            pending_deletion: Path to the transform temporary directory that cannot be deleted.
        """
        BzrError.__init__(self, pending_deletion=pending_deletion)


class OutOfDateTree(BzrError):
    """Working tree is out of date.

    Raised when the working tree is behind its branch and needs to be updated
    before an operation can proceed.
    """

    _fmt = "Working tree is out of date, please run 'brz update'.%(more)s"

    def __init__(self, tree: "WorkingTree", more: str | None = None) -> None:
        """Initialize with tree and optional additional information.

        Args:
            tree: The working tree that is out of date.
            more: Optional additional information to include in the error message.
        """
        more = "" if more is None else " " + more
        BzrError.__init__(self)
        self.tree = tree
        self.more = more


class PublicBranchOutOfDate(BzrError):
    """Public branch is missing required revision.

    Raised when the public branch is missing a revision that is needed for an operation.
    """

    _fmt = 'Public branch "%(public_location)s" lacks revision "%(revstring)s".'

    def __init__(self, public_location: str, revstring: str | bytes) -> None:
        """Initialize with public branch location and revision string.

        Args:
            public_location: The URL of the public branch that is out of date.
            revstring: The revision string that is missing.
        """
        import breezy.urlutils as urlutils

        public_location = urlutils.unescape_for_display(public_location, "ascii")
        BzrError.__init__(self, public_location=public_location, revstring=revstring)


class MergeModifiedFormatError(BzrError):
    """Error in merge modified format.

    Raised when there is a formatting error in merge modified data.
    """

    _fmt = "Error in merge modified format"


class ConflictFormatError(BzrError):
    """Error in conflict listing format.

    Raised when there is a formatting error in conflict listing data.
    """

    _fmt = "Format error in conflict listings"


class CorruptRepository(BzrError):
    """Repository corruption detected.

    Raised when repository corruption is detected that requires reconciliation
    to repair.
    """

    _fmt = (
        "An error has been detected in the repository %(repo_path)s.\n"
        "Please run brz reconcile on this repository."
    )

    def __init__(self, repo: "Repository") -> None:
        """Initialize with corrupted repository.

        Args:
            repo: The repository that has detected corruption.
        """
        BzrError.__init__(self)
        self.repo_path = repo.user_url


class InconsistentDelta(BzrError):
    """Used when we get a delta that is not valid."""

    _fmt = (
        "An inconsistent delta was supplied involving %(path)r,"
        " %(file_id)r\nreason: %(reason)s"
    )

    def __init__(self, path: str, file_id: bytes, reason: str) -> None:
        """Initialize with delta inconsistency details.

        Args:
            path: The path involved in the inconsistent delta.
            file_id: The file ID involved in the inconsistent delta.
            reason: The reason why the delta is inconsistent.
        """
        BzrError.__init__(self)
        self.path = path
        self.file_id = file_id
        self.reason = reason


class InconsistentDeltaDelta(InconsistentDelta):
    """Used when we get a delta that is not valid."""

    _fmt = "An inconsistent delta was supplied: %(delta)r\nreason: %(reason)s"

    def __init__(self, delta, reason: str) -> None:
        """Initialize with delta and inconsistency reason.

        Args:
            delta: The inconsistent delta.
            reason: The reason why the delta is inconsistent.
        """
        BzrError.__init__(self)
        self.delta = delta
        self.reason = reason


class UpgradeRequired(BzrError):
    """Branch upgrade required for feature.

    Raised when a feature requires a newer branch format than what is currently available.
    """

    _fmt = "To use this feature you must upgrade your branch at %(path)s."

    def __init__(self, path: str) -> None:
        """Initialize with path that requires upgrade.

        Args:
            path: The path to the branch that needs upgrading.
        """
        BzrError.__init__(self)
        self.path = path


class RepositoryUpgradeRequired(UpgradeRequired):
    """Repository upgrade required for feature.

    Raised when a feature requires a newer repository format than what is currently available.
    """

    _fmt = "To use this feature you must upgrade your repository at %(path)s."


class RichRootUpgradeRequired(UpgradeRequired):
    """Rich root support upgrade required.

    Raised when a feature requires rich root support but the current format does not support it.
    """

    _fmt = (
        "To use this feature you must upgrade your branch at %(path)s to"
        " a format which supports rich roots."
    )


class LocalRequiresBoundBranch(BzrError):
    """Local-only commit requires bound branch.

    Raised when attempting a local-only commit on a branch that is not bound to a master.
    """

    _fmt = "Cannot perform local-only commits on unbound branches."


class UnsupportedOperation(BzrError):
    """Operation is not supported on this object type.

    Raised when attempting an operation that is not supported by the particular object type.
    """

    _fmt = "The method %(mname)s is not supported on objects of type %(tname)s."

    def __init__(self, method, method_self) -> None:
        """Initialize with method and object information.

        Args:
            method: The method that is not supported.
            method_self: The object on which the method was called.
        """
        self.method = method
        self.mname = method.__name__
        self.tname = type(method_self).__name__


class FetchDepthUnsupported(UnsupportedOperation):
    """Fetching with a depth limit is not supported by this InterBranch."""

    _fmt = "InterBranch %(interbranch)r does not support fetching depths."

    def __init__(self, interbranch):
        """Initialize with the InterBranch that does not support depth.

        Args:
            interbranch: The InterBranch that does not support fetch depths.
        """
        BzrError.__init__(self, interbranch=interbranch)


class FetchLimitUnsupported(UnsupportedOperation):
    """Fetch limit not supported by interbranch implementation.

    Raised when attempting to use fetch limits on an interbranch implementation that does not support them.
    """

    _fmt = "InterBranch %(interbranch)r does not support fetching limits."

    def __init__(self, interbranch: "InterBranch | InterRepository") -> None:
        """Initialize with the interbranch that doesn't support fetch limits.

        Args:
            interbranch: The interbranch implementation that lacks fetch limit support.
        """
        BzrError.__init__(self, interbranch=interbranch)


class NonAsciiRevisionId(UnsupportedOperation):
    """Raised when a commit is attempting to set a non-ascii revision id.

    This exception is raised when a commit operation tries to set a revision
    ID that contains non-ASCII characters but cannot do so.
    """


class SharedRepositoriesUnsupported(UnsupportedOperation):
    """Shared repositories not supported by format.

    Raised when attempting to use shared repositories with a format that does not support them.
    """

    _fmt = "Shared repositories are not supported by %(format)r."

    def __init__(self, format) -> None:
        """Initialize with format that doesn't support shared repositories.

        Args:
            format: The format that doesn't support shared repositories.
        """
        BzrError.__init__(self, format=format)


class GhostTagsNotSupported(BzrError):
    """Ghost tags not supported by format.

    Raised when attempting to use ghost tags with a format that does not support them.
    """

    _fmt = "Ghost tags not supported by format %(format)r."

    def __init__(self, format) -> None:
        """Initialize with format that doesn't support ghost tags.

        Args:
            format: The format that doesn't support ghost tags.
        """
        self.format = format


class BinaryFile(BzrError):
    """File is binary when text was expected.

    Raised when a binary file is encountered in a context where text is required.
    """

    _fmt = "File is binary but should be text."


class IllegalPath(BzrError):
    """Path contains illegal characters for current platform.

    Raised when a path contains characters or patterns that are not permitted
    on the current operating system platform.
    """

    _fmt = "The path %(path)s is not permitted on this platform"

    def __init__(self, path: str) -> None:
        """Initialize with the illegal path.

        Args:
            path: The path that contains illegal characters.
        """
        BzrError.__init__(self)
        self.path = path


class TestamentMismatch(BzrError):
    """Testament verification failed.

    Raised when a revision's testament does not match its expected value,
    indicating potential data corruption.
    """

    _fmt = """Testament did not match expected value.
       For revision_id {%(revision_id)s}, expected {%(expected)s}, measured
       {%(measured)s}"""

    def __init__(self, revision_id: bytes, expected, measured) -> None:
        """Initialize with testament verification details.

        Args:
            revision_id: The revision ID that failed testament verification.
            expected: The expected testament value.
            measured: The measured testament value.
        """
        self.revision_id = revision_id
        self.expected = expected
        self.measured = measured


class NotABundle(BzrError):
    """Content is not a revision bundle.

    Raised when content that was expected to be a bzr revision bundle does not have the correct format.
    """

    _fmt = "Not a bzr revision-bundle: %(text)r"

    def __init__(self, text: str) -> None:
        """Initialize with the non-bundle text.

        Args:
            text: The text that was expected to be a bundle but isn't.
        """
        BzrError.__init__(self)
        self.text = text


class BadBundle(BzrError):
    """Revision bundle is malformed.

    Raised when a revision bundle contains errors or is corrupted.
    """

    _fmt = "Bad bzr revision-bundle: %(text)r"

    def __init__(self, text: str) -> None:
        """Initialize with the malformed bundle text.

        Args:
            text: The malformed bundle text.
        """
        BzrError.__init__(self)
        self.text = text


class MalformedHeader(BadBundle):
    """Revision bundle header is malformed.

    Raised when a revision bundle has an invalid or corrupted header.
    """

    _fmt = "Malformed bzr revision-bundle header: %(text)r"


class MalformedPatches(BadBundle):
    """Revision bundle patches are malformed.

    Raised when a revision bundle contains invalid or corrupted patch data.
    """

    _fmt = "Malformed patches in bzr revision-bundle: %(text)r"


class MalformedFooter(BadBundle):
    """Revision bundle footer is malformed.

    Raised when a revision bundle has an invalid or corrupted footer.
    """

    _fmt = "Malformed footer in bzr revision-bundle: %(text)r"


class UnsupportedEOLMarker(BadBundle):
    """Unsupported end-of-line marker in bundle.

    Raised when a revision bundle uses an unsupported end-of-line marker
    instead of the expected newline character.
    """

    _fmt = "End of line marker was not \\n in bzr revision-bundle"

    def __init__(self) -> None:
        """Initialize the unsupported EOL marker error.

        Note: BadBundle's constructor assumes there's explanatory text,
        but for this there is not.
        """
        # XXX: BadBundle's constructor assumes there's explanatory text,
        # but for this there is not
        BzrError.__init__(self)


class IncompatibleBundleFormat(BzrError):
    """Bundle format is incompatible.

    Raised when attempting to use bundle formats that are incompatible with each other.
    """

    _fmt = "Bundle format %(bundle_format)s is incompatible with %(other)s"

    def __init__(self, bundle_format, other) -> None:
        """Initialize with incompatible bundle format details.

        Args:
            bundle_format: The bundle format that is incompatible.
            other: The other format or object that is incompatible.
        """
        BzrError.__init__(self)
        self.bundle_format = bundle_format
        self.other = other


class RootNotRich(BzrError):
    """Operation requires rich root data storage.

    Raised when an operation requires rich root support but the current format does not provide it.
    """

    _fmt = """This operation requires rich root data storage"""


class UnknownSSH(BzrError):
    """Unknown SSH implementation specified.

    Raised when the BRZ_SSH environment variable contains an unrecognized value.
    """

    _fmt = "Unrecognised value for BRZ_SSH environment variable: %(vendor)s"

    def __init__(self, vendor: str) -> None:
        """Initialize with the unrecognized SSH vendor.

        Args:
            vendor: The unrecognized SSH vendor from BRZ_SSH.
        """
        BzrError.__init__(self)
        self.vendor = vendor


class SSHVendorNotFound(BzrError):
    """No SSH implementation available.

    Raised when no SSH implementation can be found and the BRZ_SSH environment
    variable is not set to specify one.
    """

    _fmt = (
        "No SSH implementation available.  "
        "Install the paramiko Python library (preferred) or ensure an "
        "OpenSSH/PuTTY plink client is on PATH.  You can also set the "
        "BRZ_SSH environment variable to pick a specific vendor; "
        "see `brz help env-variables`."
    )


class GhostRevisionsHaveNoRevno(BzrError):
    """When searching for revnos, if we encounter a ghost, we are stuck."""

    _fmt = (
        "Could not determine revno for {%(revision_id)s} because"
        " its ancestry shows a ghost at {%(ghost_revision_id)s}"
    )

    def __init__(self, revision_id: bytes, ghost_revision_id: bytes) -> None:
        """Initialize with the revision and the ghost blocking revno lookup."""
        self.revision_id = revision_id
        self.ghost_revision_id = ghost_revision_id


class GhostRevisionUnusableHere(BzrError):
    """Ghost revision cannot be used in this context.

    Raised when a ghost revision is encountered in a context where it cannot be used.
    """

    _fmt = "Ghost revision {%(revision_id)s} cannot be used here."

    def __init__(self, revision_id: bytes) -> None:
        """Initialize with the unusable ghost revision ID.

        Args:
            revision_id: The ghost revision ID that cannot be used here.
        """
        BzrError.__init__(self)
        self.revision_id = revision_id


class NotAMergeDirective(BzrError):
    """Content is not a merge directive.

    Raised when content that was expected to be a merge directive does not have the correct format.
    """

    _fmt = "File starting with %(firstline)r is not a merge directive."

    def __init__(self, firstline: str) -> None:
        """Initialize with the first line of the non-merge-directive content.

        Args:
            firstline: The first line of content that is not a merge directive.
        """
        BzrError.__init__(self, firstline=firstline)


class NoMergeSource(BzrError):
    """No merge source specified for merge directive.

    Raised when a merge directive does not specify either a bundle or a public branch location.
    """

    _fmt = "A merge directive must provide either a bundle or a public branch location."


class PatchVerificationFailed(BzrError):
    """A patch from a merge directive could not be verified."""

    _fmt = "Preview patch does not match requested changes."


class PatchMissing(BzrError):
    """Raise a patch type was specified but no patch supplied."""

    _fmt = "Patch_type was %(patch_type)s, but no patch was supplied."

    def __init__(self, patch_type: str) -> None:
        """Initialize with the patch type that was specified.

        Args:
            patch_type: The patch type that was specified but has no patch.
        """
        BzrError.__init__(self)
        self.patch_type = patch_type


class TargetNotBranch(BzrError):
    """A merge directive's target branch is required, but isn't a branch."""

    _fmt = (
        "Your branch does not have all of the revisions required in "
        "order to merge this merge directive and the target "
        "location specified in the merge directive is not a branch: "
        "%(location)s."
    )

    def __init__(self, location: str) -> None:
        """Initialize with the location that is not a branch.

        Args:
            location: The target location that is not a branch.
        """
        BzrError.__init__(self)
        self.location = location


class BadSubsumeSource(BzrError):
    """Source tree cannot be subsumed into target tree.

    Raised when attempting to subsume a source tree into a target tree
    but the operation cannot be completed.
    """

    _fmt = "Can't subsume %(other_tree)s into %(tree)s. %(reason)s"

    def __init__(self, tree: "Tree", other_tree: "Tree", reason: str) -> None:
        """Initialize with tree subsume details.

        Args:
            tree: The target tree for the subsume operation.
            other_tree: The source tree being subsumed.
            reason: The reason why the subsume cannot be completed.
        """
        self.tree = tree
        self.other_tree = other_tree
        self.reason = reason


class SubsumeTargetNeedsUpgrade(BzrError):
    """Subsume target requires format upgrade.

    Raised when attempting to subsume a tree that needs to be upgraded
    to a newer format before the operation can proceed.
    """

    _fmt = """Subsume target %(other_tree)s needs to be upgraded."""

    def __init__(self, other_tree: "Tree") -> None:
        """Initialize with the tree that needs upgrade.

        Args:
            other_tree: The tree that needs to be upgraded.
        """
        self.other_tree = other_tree


class NoSuchTag(BzrError):
    """Specified tag does not exist.

    Raised when trying to access a tag that does not exist in the repository.
    """

    _fmt = "No such tag: %(tag_name)s"

    def __init__(self, tag_name: str) -> None:
        """Initialize with the missing tag name.

        Args:
            tag_name: The name of the tag that does not exist.
        """
        self.tag_name = tag_name


class TagsNotSupported(BzrError):
    """Branch format does not support tags.

    Raised when attempting to use tags with a branch format that does not support them.
    """

    _fmt = (
        "Tags not supported by %(branch)s;"
        " you may be able to use 'brz upgrade %(branch_url)s'."
    )

    def __init__(self, branch: "Branch") -> None:
        """Initialize with the branch that doesn't support tags.

        Args:
            branch: The branch that lacks tag support.
        """
        from . import urlutils

        self.branch = branch
        self.branch_url = urlutils.unescape_for_display(branch.user_url, "utf-8")


class TagAlreadyExists(BzrError):
    """Specified tag already exists.

    Raised when trying to create a tag that already exists in the repository.
    """

    _fmt = "Tag %(tag_name)s already exists."

    def __init__(self, tag_name: str) -> None:
        """Initialize with the existing tag name.

        Args:
            tag_name: The name of the tag that already exists.
        """
        self.tag_name = tag_name


class RepositoryDataStreamError(BzrError):
    """Repository data stream is corrupt or incompatible.

    Raised when a repository data stream cannot be processed due to corruption
    or incompatibility.
    """

    _fmt = "Corrupt or incompatible data stream: %(reason)s"

    def __init__(self, reason: str) -> None:
        """Initialize with the reason for the data stream error.

        Args:
            reason: The reason why the data stream is corrupt or incompatible.
        """
        self.reason = reason


class UncommittedChanges(BzrError):
    """Working tree has uncommitted changes.

    Raised when an operation requires a clean working tree but uncommitted
    changes are present.
    """

    _fmt = (
        'Working tree "%(display_url)s" has uncommitted changes'
        " (See brz status).%(more)s"
    )

    def __init__(self, tree: "WorkingTree", more: str | None = None) -> None:
        """Initialize with the tree containing uncommitted changes.

        Args:
            tree: The working tree with uncommitted changes.
            more: Optional additional information to include in the error message.
        """
        more = "" if more is None else " " + more
        import breezy.urlutils as urlutils

        user_url = getattr(tree, "user_url", None)
        if user_url is None:
            display_url = str(tree)
        else:
            display_url = urlutils.unescape_for_display(user_url, "ascii")
        BzrError.__init__(self, tree=tree, display_url=display_url, more=more)


class StoringUncommittedNotSupported(BzrError):
    """Branch format does not support storing uncommitted changes.

    Raised when attempting to store uncommitted changes in a branch that
    does not support this feature.
    """

    _fmt = 'Branch "%(display_url)s" does not support storing uncommitted changes.'

    def __init__(self, branch: "Branch") -> None:
        """Initialize with the branch that doesn't support storing uncommitted changes.

        Args:
            branch: The branch that lacks support for storing uncommitted changes.
        """
        import breezy.urlutils as urlutils

        user_url = getattr(branch, "user_url", None)
        if user_url is None:
            display_url = str(branch)
        else:
            display_url = urlutils.unescape_for_display(user_url, "ascii")
        BzrError.__init__(self, branch=branch, display_url=display_url)


class ShelvedChanges(UncommittedChanges):
    """Working tree has shelved changes.

    Raised when a working tree has shelved changes that prevent an operation.
    """

    _fmt = (
        'Working tree "%(display_url)s" has shelved changes'
        " (See brz shelve --list).%(more)s"
    )


class UnableEncodePath(BzrError):
    """Path cannot be encoded in user encoding.

    Raised when a path contains characters that cannot be encoded in the
    user's current encoding.
    """

    _fmt = "Unable to encode %(kind)s path %(path)r in user encoding %(user_encoding)s"

    def __init__(self, path: str, kind: str) -> None:
        """Initialize with path and kind details.

        Args:
            path: The path that cannot be encoded.
            kind: The kind of path (e.g. 'file', 'directory').
        """
        from .osutils import get_user_encoding

        self.path = path
        self.kind = kind
        self.user_encoding = get_user_encoding()


class CannotBindAddress(BzrError):
    """Cannot bind to network address.

    Raised when unable to bind to a specific network address and port.
    """

    _fmt = 'Cannot bind address "%(host)s:%(port)i": %(orig_error)s.'

    def __init__(self, host: str, port: int, orig_error: BaseException) -> None:
        """Initialize with address binding details.

        Args:
            host: The host address that could not be bound.
            port: The port number that could not be bound.
            orig_error: The original error that occurred during binding.
        """
        # nb: in python2.4 socket.error doesn't have a useful repr
        BzrError.__init__(self, host=host, port=port, orig_error=repr(orig_error.args))


class TipChangeRejected(BzrError):
    """Branch tip change was rejected by hook.

    A pre_change_branch_tip hook function may raise this to cleanly and
    explicitly abort a change to a branch tip.
    """

    _fmt = "Tip change rejected: %(msg)s"

    def __init__(self, msg: str) -> None:
        """Initialize with the rejection message.

        Args:
            msg: The message from the hook explaining why the tip change was rejected.
        """
        self.msg = msg


class JailBreak(BzrError):
    """Attempt to access URL outside server jail.

    Raised when trying to access a URL that is outside the allowed server jail boundaries.
    """

    _fmt = "An attempt to access a url outside the server jail was made: '%(url)s'."

    def __init__(self, url: str) -> None:
        """Initialize with the forbidden URL.

        Args:
            url: The URL that attempted to break out of the jail.
        """
        BzrError.__init__(self, url=url)


class UserAbort(BzrError):
    """User explicitly aborted the operation.

    Raised when the user cancels or aborts an operation in progress.
    """

    _fmt = "The user aborted the operation."


class UnresumableWriteGroup(BzrError):
    """Repository cannot resume write group.

    Raised when a repository cannot resume a write group that was suspended.
    """

    _fmt = (
        "Repository %(repository)s cannot resume write group "
        "%(write_groups)r: %(reason)s"
    )

    internal_error = True

    def __init__(self, repository: "Repository", write_groups, reason: str) -> None:
        """Initialize with repository and write group details.

        Args:
            repository: The repository that cannot resume the write group.
            write_groups: The write groups that cannot be resumed.
            reason: The reason why the write group cannot be resumed.
        """
        self.repository = repository
        self.write_groups = write_groups
        self.reason = reason


class UnsuspendableWriteGroup(BzrError):
    """Repository cannot suspend write group.

    Raised when a repository cannot suspend an active write group.
    """

    _fmt = "Repository %(repository)s cannot suspend a write group."

    internal_error = True

    def __init__(self, repository: "Repository") -> None:
        """Initialize with repository that cannot suspend write group.

        Args:
            repository: The repository that cannot suspend a write group.
        """
        self.repository = repository


class LossyPushToSameVCS(BzrError):
    """Lossy push attempted within same VCS.

    Raised when attempting a lossy push between branches in the same VCS,
    which should not be necessary.
    """

    _fmt = (
        "Lossy push not possible between %(source_branch)r and "
        "%(target_branch)r that are in the same VCS."
    )

    internal_error = True

    def __init__(
        self,
        source_branch: "Branch | Repository | ControlDir",
        target_branch: "Branch | Repository | ControlDir",
    ) -> None:
        """Initialize with source and target branch details.

        Args:
            source_branch: The source branch for the lossy push.
            target_branch: The target branch for the lossy push.
        """
        self.source_branch = source_branch
        self.target_branch = target_branch


class NoRoundtrippingSupport(BzrError):
    """Roundtripping not supported between branches.

    Raised when roundtripping is not supported between the specified branches.
    """

    _fmt = (
        "It is not possible to losslessly copy revisions from %(source_url)s "
        "to %(target_url)s."
    )

    def __init__(
        self,
        source_branch: "Branch | Repository",
        target_branch: "Branch | Repository",
    ) -> None:
        """Initialize with source and target branch details.

        Args:
            source_branch: The source branch.
            target_branch: The target branch.
        """
        self.source_branch = source_branch
        self.target_branch = target_branch
        self.source_url = source_branch.user_url
        self.target_url = target_branch.user_url


class RecursiveBind(BzrError):
    """Branch is bound to itself.

    Raised when a branch appears to be bound to itself, creating a recursive binding.
    """

    _fmt = (
        'Branch "%(branch_url)s" appears to be bound to itself. '
        "Please use `brz unbind` to fix."
    )

    def __init__(self, branch_url: str) -> None:
        """Initialize with the recursively bound branch URL.

        Args:
            branch_url: The URL of the branch that is bound to itself.
        """
        self.branch_url = branch_url


class UnsupportedKindChange(BzrError):
    """Format does not support the requested kind change.

    Raised when attempting to change the kind of a file in a way that is not
    supported by the current format.
    """

    _fmt = (
        "Kind change from %(from_kind)s to %(to_kind)s for "
        "%(path)s not supported by format %(format)r"
    )

    def __init__(self, path: str, from_kind: str, to_kind: str, format) -> None:
        """Initialize with kind change details.

        Args:
            path: The path of the file whose kind is changing.
            from_kind: The original file kind.
            to_kind: The target file kind.
            format: The format that doesn't support this kind change.
        """
        self.path = path
        self.from_kind = from_kind
        self.to_kind = to_kind
        self.format = format


class ChangesAlreadyStored(CommandError):
    """Branch already stores uncommitted changes.

    Raised when attempting to store uncommitted changes but the branch already
    has stored uncommitted changes.
    """

    _fmt = (
        "Cannot store uncommitted changes because this branch already"
        " stores uncommitted changes."
    )


class RevnoOutOfBounds(BzrError):
    """Revision number is outside expected boundaries.

    Raised when a requested revision number is outside the valid range.
    """

    _fmt = (
        "The requested revision number %(revno)d is outside of the "
        "expected boundaries (%(minimum)d <= %(maximum)d)."
    )

    def __init__(self, revno: int, bounds: "tuple[int, int]") -> None:
        """Initialize with revision number and bounds.

        Args:
            revno: The revision number that is out of bounds.
            bounds: Tuple of (minimum, maximum) valid revision numbers.
        """
        BzrError.__init__(self, revno=revno, minimum=bounds[0], maximum=bounds[1])
