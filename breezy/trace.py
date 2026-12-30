# Copyright (C) 2005-2011 Canonical Ltd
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

"""Messages and logging.

Messages are supplied by callers as a string-formatting template, plus values
to be inserted into it.  The actual %-formatting is deferred to the log
library so that it doesn't need to be done for messages that won't be emitted.

Messages are classified by severity levels: critical, error, warning, info,
and debug.

They can be sent to two places: stderr, and `$XDG_CACHE_HOME/breezy/brz.log`.
For purposes such as running the test suite, they can also be redirected away
from both of those two places to another location.

`brz.log` gets all messages, and full tracebacks for uncaught exceptions.
This trace file is always in UTF-8, regardless of the user's default encoding,
so that we can always rely on writing any message.

Output to stderr depends on the mode chosen by the user.  By default, messages
of info and above are sent out, which results in progress messages such as the
list of files processed by add and commit.  In debug mode, stderr gets debug messages too.

Errors that terminate an operation are generally passed back as exceptions;
others may be just emitted as messages.

Exceptions are reported in a brief form to stderr so as not to look scary.
BzrErrors are required to be able to format themselves into a properly
explanatory message.  This is not true for builtin exceptions such as
KeyError, which typically just str to "0".  They're printed in a different
form.
"""

# FIXME: Unfortunately it turns out that python's logging module
# is quite expensive, even when the message is not printed by any handlers.
# We should perhaps change back to just simply doing it here.
#
# On the other hand, as of 1.2 we generally only call the mutter() statement
# if (according to debug_flags) we actually intend to write it.  So the
# increased cost of logging.py is not so bad, and we could standardize on
# that.

import errno
import logging
import os
import sys
from io import StringIO

from .lazy_import import lazy_import

lazy_import(
    globals(),
    """
from breezy import (
    ui,
    )
""",
)
from . import _cmd_rs, debug, errors

# global verbosity for breezy; controls the log level for stderr; 0=normal; <0
# is quiet; >0 is verbose.
_verbosity_level = 0

# held in a global for quick reference
_brz_logger = logging.getLogger("brz")

_trace_handler = None


def note(*args, **kwargs):
    """Output a note to the user.

    Takes the same parameters as logging.info.

    :return: None
    """
    # FIXME: clearing the ui and then going through the abstract logging
    # framework is whack; we should probably have a logging Handler that
    # deals with terminal output if needed.
    ui.ui_factory.clear_term()
    _brz_logger.info(*args, **kwargs)


def warning(*args, **kwargs):
    """Output a warning message to the user.

    Takes the same parameters as logging.warning.

    Args:
        *args: Positional arguments for warning message formatting.
        **kwargs: Keyword arguments for warning message formatting.

    Returns:
        None
    """
    ui.ui_factory.clear_term()
    _brz_logger.warning(*args, **kwargs)


def show_error(*args, **kwargs):
    """Show an error message to the user.

    Don't use this for exceptions, use report_exception instead.
    """
    _brz_logger.error(*args, **kwargs)


def mutter(fmt, *args):
    """Log a debug message to the trace file.

    This only outputs to the trace file, not to stderr.
    If no trace handler is active, the message is discarded.

    Args:
        fmt: Format string for the message.
        *args: Arguments for format string interpolation.

    Returns:
        None
    """
    global _trace_handler
    if _trace_handler is None:
        return

    # Let format strings be specified as ascii bytes to help Python 2
    if isinstance(fmt, bytes):
        fmt = fmt.decode("ascii", "replace")

    out = fmt % args if args else fmt

    _trace_handler.mutter(out)


def mutter_callsite(stacklevel, fmt, *args):
    """Perform a mutter of fmt and args, logging the call trace.

    :param stacklevel: The number of frames to show. None will show all
        frames.
    :param fmt: The format string to pass to mutter.
    :param args: A list of substitution variables.
    """
    import traceback

    outf = StringIO()
    limit = None if stacklevel is None else stacklevel + 1
    traceback.print_stack(limit=limit, file=outf)
    formatted_lines = outf.getvalue().splitlines()
    formatted_stack = "\n".join(formatted_lines[:-2])
    mutter(fmt + "\nCalled from:\n%s", *(args + (formatted_stack,)))


_rollover_trace_maybe = _cmd_rs.rollover_trace_maybe
_initialize_brz_log_filename = _cmd_rs.initialize_brz_log_filename
_open_brz_log = _cmd_rs.open_brz_log
get_brz_log_filename = _cmd_rs.get_brz_log_filename
set_brz_log_filename = _cmd_rs.set_brz_log_filename


def enable_default_logging():
    """Configure default logging: messages to stderr and debug to brz.log.

    This should only be called once per process.

    Non-command-line programs embedding breezy do not need to call this.  They
    can instead either pass a file to _push_log_file, or act directly on
    logging.getLogger("brz").

    Output can be redirected away by calling _push_log_file.

    :return: A memento from push_log_file for restoring the log state.
    """
    brz_log_file = _open_brz_log()
    if brz_log_file is None:
        # brz.log could not be opened; still show messages on stderr.
        brz_log_file = _cmd_rs.open_or_create_log_file(os.devnull)
    memento = push_log_file(brz_log_file, short=False)
    # after hooking output into brz_log, we also need to attach a stderr
    # handler, writing only at level info and with encoding. DEBUG-level
    # records can also arrive through the "brz" logger (e.g. from Rust via
    # log::debug!); like mutter() output they belong only in brz.log.
    stderr_handler = logging.StreamHandler(stream=sys.stderr)
    stderr_handler.setLevel(logging.INFO)
    logging.getLogger("brz").addHandler(stderr_handler)
    return memento


class _MutterRelayHandler(logging.Handler):
    """Logging handler that relays records through breezy.trace.mutter.

    Used to capture dromedary's logger.* calls into breezy's trace stream so
    that test fixtures monkey-patching breezy.trace.mutter (e.g. to inspect
    log output) see them just as if they had been muttered directly.
    """

    def emit(self, record):
        # Look up mutter at call time so monkey-patches in tests are seen.
        from breezy import trace as _trace_module

        try:
            msg = record.getMessage()
        except Exception:
            self.handleError(record)
            return
        try:
            _trace_module.mutter("%s", msg)
        except Exception:
            self.handleError(record)


class _RootCaptureHandler(logging.Handler):
    """Write every log record reaching the root logger to a byte stream."""

    def __init__(self, to_file, short):
        super().__init__(level=logging.DEBUG)
        self._file = to_file
        if short:
            self.setFormatter(logging.Formatter("%(levelname)8s  %(message)s"))
        else:
            self.setFormatter(
                logging.Formatter(
                    "[%(process)5d] %(asctime)s.%(msecs)03d %(levelname)s: %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S",
                )
            )

    def emit(self, record):
        try:
            msg = self.format(record)
        except Exception:
            import traceback

            tb = traceback.format_exc()
            try:
                args_repr = repr(record.args)
            except Exception:
                args_repr = "<unrepresentable>"
            msg = (
                f"Logging record unformattable: {record.msg!r} % {args_repr}\n{tb}"
            ).rstrip("\n")
        try:
            self._file.write((msg + "\n").encode("utf-8", "replace"))
        except Exception:
            self.handleError(record)


def push_log_file(to_file, short=True, capture_root=False):
    """Intercept log and trace messages and send them to a file.

    :param to_file: A file-like object to which messages will be sent.
    :param capture_root: Also send records from any other logger to the file,
        replacing the handlers of the root logger until the file is popped.
        The test framework uses this to capture everything a test logs.

    :returns: A memento that should be passed to _pop_log_file to restore the
        previously active logging.
    """
    global _trace_handler
    old_trace_handler = _trace_handler
    # mutter() writes through _trace_handler directly.
    _trace_handler = new_handler = _cmd_rs.BreezyTraceHandler(to_file, short=short)
    root_logger = logging.getLogger()
    old_root_handlers = root_logger.handlers[:]
    old_root_level = root_logger.level
    root_capture = None
    if capture_root:
        # Also keeps a library's logging.warning() from calling basicConfig(),
        # which would install a stderr handler on root for good.
        del root_logger.handlers[:]
        root_capture = _RootCaptureHandler(to_file, short=short)
        root_logger.addHandler(root_capture)
        root_logger.setLevel(logging.DEBUG)
    # Suppress any pre-existing handlers on the brz/dromedary loggers (e.g.
    # the stderr handler installed by enable_default_logging) so that output
    # goes only to the new file.
    brz_logger = logging.getLogger("brz")
    dromedary_logger = logging.getLogger("dromedary")
    old_handlers = brz_logger.handlers[:]
    old_dromedary_handlers = dromedary_logger.handlers[:]
    del brz_logger.handlers[:]
    del dromedary_logger.handlers[:]
    if root_capture is None:
        brz_logger.addHandler(new_handler)
    brz_logger.setLevel(logging.DEBUG)
    # Relay dromedary's logger output through breezy.trace.mutter so that the
    # trace stream sees it AND tests that monkey-patch mutter still observe
    # those records.
    dromedary_relay = _MutterRelayHandler()
    dromedary_logger.addHandler(dromedary_relay)
    dromedary_logger.setLevel(logging.DEBUG)
    return (
        "log_memento",
        old_handlers,
        new_handler,
        old_trace_handler,
        old_dromedary_handlers,
        dromedary_relay,
        old_root_handlers,
        old_root_level,
        root_capture,
    )


def pop_log_file(entry):
    """Undo changes to logging/tracing done by _push_log_file.

    This flushes, but does not close the trace file (so that anything that was
    in it is output.

    Takes the memento returned from _push_log_file.
    """
    (
        _magic,
        old_handlers,
        new_handler,
        old_trace_handler,
        old_dromedary_handlers,
        dromedary_relay,
        old_root_handlers,
        old_root_level,
        root_capture,
    ) = entry
    global _trace_handler
    _trace_handler = old_trace_handler
    root_logger = logging.getLogger()
    brz_logger = logging.getLogger("brz")
    dromedary_logger = logging.getLogger("dromedary")
    dromedary_logger.removeHandler(dromedary_relay)
    # must be closed, otherwise logging will try to close it at exit, and the
    # file will likely already be closed underneath.
    new_handler.close()
    if root_capture is not None:
        root_logger.removeHandler(root_capture)
        root_capture.close()
        root_logger.handlers = old_root_handlers
        root_logger.setLevel(old_root_level)
    brz_logger.handlers = old_handlers
    dromedary_logger.handlers = old_dromedary_handlers


def log_exception_quietly(exc_info=None):
    """Log an exception to the trace file only.

    Used for exceptions that occur internally and that may be
    interesting to developers but not to users.  For example,
    errors loading plugins.

    :param exc_info: Optional ``(exc_type, exc_value, traceback)``
        tuple as returned by ``sys.exc_info()``. If None (the
        default), the currently-handled exception is used, matching
        the historical behaviour.
    """
    import traceback

    if exc_info is None:
        mutter(traceback.format_exc())
    else:
        mutter("".join(traceback.format_exception(*exc_info)))


def set_verbosity_level(level):
    """Set the verbosity level.

    :param level: -ve for quiet, 0 for normal, +ve for verbose
    """
    global _verbosity_level
    _verbosity_level = level
    _update_logging_level(level < 0)
    ui.ui_factory.be_quiet(level < 0)


def get_verbosity_level():
    """Get the verbosity level.

    See set_verbosity_level() for values.
    """
    return _verbosity_level


def be_quiet(quiet=True):
    """Set quiet mode on or off.

    Args:
        quiet: If True, enable quiet mode (verbosity level -1).
               If False, restore normal verbosity (level 0).

    Returns:
        None
    """
    if quiet:
        set_verbosity_level(-1)
    else:
        set_verbosity_level(0)


def _update_logging_level(quiet=True):
    """Hide INFO messages if quiet."""
    if quiet:
        _brz_logger.setLevel(logging.WARNING)
    else:
        _brz_logger.setLevel(logging.INFO)


def is_quiet():
    """Is the verbosity level negative?"""
    return _verbosity_level < 0


def is_verbose():
    """Is the verbosity level positive?"""
    return _verbosity_level > 0


def debug_memory(message="", short=True):
    """Write out a memory dump."""
    if sys.platform == "win32":
        from breezy import win32utils

        win32utils.debug_memory_win32api(message=message, short=short)
    else:
        _debug_memory_proc(message=message, short=short)


_debug_memory_proc = _cmd_rs.debug_memory_proc


def _dump_memory_usage(err_file):
    import tempfile

    try:
        try:
            fd, name = tempfile.mkstemp(prefix="brz_memdump", suffix=".json")
            dump_file = os.fdopen(fd, "w")
            from meliae import scanner

            scanner.dump_gc_objects(dump_file)
            err_file.write(f"Memory dumped to {name}\n")
        except ModuleNotFoundError:
            err_file.write("Dumping memory requires meliae module.\n")
            log_exception_quietly()
        except BaseException:
            err_file.write("Exception while dumping memory.\n")
            log_exception_quietly()
    finally:
        if dump_file is not None:
            dump_file.close()
        elif fd is not None:
            os.close(fd)


def _qualified_exception_name(eclass, unqualified_breezy_errors=False):
    """Give name of error class including module for non-builtin exceptions.

    If `unqualified_breezy_errors` is True, errors specific to breezy will
    also omit the module prefix.
    """
    class_name = eclass.__name__
    module_name = eclass.__module__
    if module_name in ("builtins", "exceptions", "__main__") or (
        unqualified_breezy_errors and module_name == "breezy.errors"
    ):
        return class_name
    return f"{module_name}.{class_name}"


def report_exception(exc_info, err_file):
    """Report an exception to err_file (typically stderr) and to brz.log.

    This will show either a full traceback or a short message as appropriate.

    :return: The appropriate exit code for this error.
    """
    # Log the full traceback to brz.log, using the caller's exc_info
    # so an embedder that caught the exception sees the same tuple in
    # the log as in the stderr message (bug #785695).
    log_exception_quietly(exc_info)
    if debug.debug_flag_enabled("error"):
        print_exception(exc_info, err_file)
        return errors.EXIT_ERROR
    _exc_type, exc_object, _exc_tb = exc_info
    if isinstance(exc_object, KeyboardInterrupt):
        err_file.write("brz: interrupted\n")
        return errors.EXIT_ERROR
    elif isinstance(exc_object, MemoryError):
        err_file.write("brz: out of memory\n")
        if debug.debug_flag_enabled("mem_dump"):
            _dump_memory_usage(err_file)
        else:
            err_file.write("Use -Dmem_dump to dump memory to a file.\n")
        return errors.EXIT_ERROR
    elif isinstance(exc_object, ModuleNotFoundError):
        report_user_error(
            exc_info,
            err_file,
            "You may need to install this Python library separately.",
        )
        return errors.EXIT_ERROR
    elif not getattr(exc_object, "internal_error", True):
        report_user_error(exc_info, err_file)
        return errors.EXIT_ERROR
    elif isinstance(exc_object, EnvironmentError):
        if getattr(exc_object, "errno", None) == errno.EPIPE:
            err_file.write("brz: broken pipe\n")
            return errors.EXIT_ERROR
        import socket as _socket

        if isinstance(exc_object, _socket.gaierror):
            # DNS lookup failure: not a brz bug.
            err_file.write(
                "brz: ERROR: DNS lookup failed: {}\n"
                "Check your network connection and the host name.\n".format(exc_object)
            )
            return errors.EXIT_ERROR
        # Might be nice to catch all of these and show them as something more
        # specific, but there are too many cases at the moment.
        report_user_error(exc_info, err_file)
        return errors.EXIT_ERROR
    else:
        report_bug(exc_info, err_file)
        return errors.EXIT_INTERNAL_ERROR


def print_exception(exc_info, err_file):
    """Print a full exception with traceback to err_file.

    Args:
        exc_info: Exception info tuple from sys.exc_info().
        err_file: File-like object to write the exception to.

    Returns:
        None
    """
    import traceback

    exc_type, exc_object, exc_tb = exc_info
    err_file.write(f"brz: ERROR: {_qualified_exception_name(exc_type)}: {exc_object}\n")
    err_file.write("\n")
    traceback.print_exception(exc_type, exc_object, exc_tb, file=err_file)


# TODO: Should these be specially encoding the output?
def report_user_error(exc_info, err_file, advice=None):
    """Report to err_file an error that's not an internal error.

    These don't get a traceback unless -Derror was given.

    :param exc_info: 3-tuple from sys.exc_info()
    :param advice: Extra advice to the user to be printed following the
        exception.
    """
    err_file.write(f"brz: ERROR: {exc_info[1]!s}\n")
    if advice:
        err_file.write(f"{advice}\n")


def report_bug(exc_info, err_file):
    """Report an exception that probably indicates a bug in brz."""
    from .crash import report_bug

    report_bug(exc_info, err_file)


def _flush_stdout_stderr():
    # called from the breezy library finalizer returned by breezy.initialize()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except ValueError:
        # On Windows, I get ValueError calling stdout.flush() on a closed
        # handle
        pass
    except OSError as e:
        import errno

        if e.errno in [errno.EINVAL, errno.EPIPE]:
            pass
        else:
            raise


def _flush_trace():
    # called from the breezy library finalizer returned by breezy.initialize()
    global _trace_handler
    if _trace_handler:
        _trace_handler.flush()


class Config:
    """Configuration of message tracing in breezy.

    This implements the context manager protocol and should manage any global
    variables still used. The default config used is DefaultConfig, but
    embedded uses of breezy may wish to use a custom manager.
    """

    def __enter__(self):
        """Enter the context manager.

        Returns:
            self: This Config instance.
        """
        return self  # This is bound to the 'as' clause in a with statement.

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Exit the context manager.

        Args:
            exc_type: Exception type if an exception occurred.
            exc_val: Exception value if an exception occurred.
            exc_tb: Exception traceback if an exception occurred.

        Returns:
            False: Always returns False to propagate exceptions.
        """
        return False  # propogate exceptions.


class DefaultConfig(Config):
    """A default configuration for tracing of messages in breezy.

    This implements the context manager protocol.
    """

    def __enter__(self):
        """Enter the context manager and set up default logging.

        Returns:
            self: This DefaultConfig instance.
        """
        self._original_filename = get_brz_log_filename()
        self._original_state = enable_default_logging()
        return self  # This is bound to the 'as' clause in a with statement.

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Exit the context manager and restore original logging state.

        Args:
            exc_type: Exception type if an exception occurred.
            exc_val: Exception value if an exception occurred.
            exc_tb: Exception traceback if an exception occurred.

        Returns:
            False: Always returns False to propagate exceptions.
        """
        pop_log_file(self._original_state)
        _cmd_rs.set_brz_log_filename(self._original_filename)
        return False  # propogate exceptions.
