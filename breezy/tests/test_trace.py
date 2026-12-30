# Copyright (C) 2005-2011, 2016 Canonical Ltd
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

# "weren't nothing promised to you.  do i look like i got a promise face?"

"""Tests for trace library."""

import errno
import logging
import os
import re
import sys
import tempfile
from io import BytesIO, StringIO

from .. import debug, errors, trace
from ..trace import (
    _rollover_trace_maybe,
    be_quiet,
    get_verbosity_level,
    is_quiet,
    is_verbose,
    mutter,
    mutter_callsite,
    pop_log_file,
    push_log_file,
    report_exception,
    set_verbosity_level,
    show_error,
)
from . import TestCase, TestCaseInTempDir, TestSkipped, features


def _format_exception():
    """Format an exception as it would normally be displayed to the user."""
    buf = StringIO()
    report_exception(sys.exc_info(), buf)
    return buf.getvalue()


class TestTrace(TestCase):
    def test_format_sys_exception(self):
        # Test handling of an internal/unexpected error that probably
        # indicates a bug in brz.  The details of the message may vary
        # depending on whether apport is available or not.  See test_crash for
        # more.
        try:
            raise NotImplementedError("time travel")
        except NotImplementedError:
            err = _format_exception()
        self.assertContainsRe(err, "^brz: ERROR: NotImplementedError: time travel")
        self.assertContainsRe(err, "Breezy has encountered an internal error.")

    def test_format_dns_failure(self):
        """``socket.gaierror`` is reported as a user error, not a bug."""
        import socket

        try:
            raise socket.gaierror(-2, "Name or service not known")
        except socket.gaierror:
            err = _format_exception()
        self.assertEqual(
            "brz: ERROR: DNS lookup failed: [Errno -2] Name or service not known\n"
            "Check your network connection and the host name.\n",
            err,
        )

    def test_format_interrupt_exception(self):
        try:
            raise KeyboardInterrupt()
        except KeyboardInterrupt:
            # XXX: Some risk that a *real* keyboard interrupt won't be seen
            msg = _format_exception()
        self.assertEqual(msg, "brz: interrupted\n")

    def test_format_memory_error(self):
        try:
            raise MemoryError()
        except MemoryError:
            msg = _format_exception()
        self.assertEqual(
            msg, "brz: out of memory\nUse -Dmem_dump to dump memory to a file.\n"
        )

    def test_format_mem_dump(self):
        self.requireFeature(features.meliae)
        debug.set_debug_flag("mem_dump")
        try:
            raise MemoryError()
        except MemoryError:
            msg = _format_exception()
        self.assertStartsWith(msg, "brz: out of memory\nMemory dumped to ")

    def test_format_os_error(self):
        try:
            os.rmdir("nosuchfile22222")
        except OSError as e:
            e_str = str(e)
            msg = _format_exception()
        # Linux seems to give "No such file" but Windows gives "The system
        # cannot find the file specified".
        self.assertEqual(f"brz: ERROR: {e_str}\n", msg)

    def test_format_io_error(self):
        try:
            open("nosuchfile22222")
        except OSError:
            msg = _format_exception()
        # Even though Windows and Linux differ for 'os.rmdir', they both give
        # 'No such file' for open()
        # However it now gets translated so we can not test for a specific
        # message
        self.assertContainsRe(msg, "^brz: ERROR: \\[Errno .*\\] .*nosuchfile")

    def test_format_pywintypes_error(self):
        self.requireFeature(features.pywintypes)
        import pywintypes
        import win32file

        try:
            win32file.RemoveDirectory("nosuchfile22222")
        except pywintypes.error:
            msg = _format_exception()
        # GZ 2010-05-03: Formatting for pywintypes.error is basic, a 3-tuple
        #                with errno, function name, and locale error message
        self.assertContainsRe(msg, "^brz: ERROR: \\(2, 'RemoveDirectory[AW]?', .*\\)")

    def test_format_sockets_error(self):
        try:
            import socket

            sock = socket.socket()
            sock.send(b"This should fail.")
        except OSError:
            msg = _format_exception()

        self.assertNotContainsRe(msg, "Traceback \\(most recent call last\\):")

    def test_format_unicode_error(self):
        try:
            raise errors.CommandError("argument foo\xb5 does not exist")
        except errors.CommandError:
            msg = _format_exception()
        expected = "brz: ERROR: argument foo\xb5 does not exist\n"
        self.assertEqual(msg, expected)

    def test_format_exception(self):
        """Short formatting of brz exceptions."""
        try:
            raise errors.NotBranchError("wibble")
        except errors.NotBranchError:
            msg = _format_exception()
        self.assertEqual(msg, 'brz: ERROR: Not a branch: "wibble".\n')

    def test_log_exception_quietly_accepts_exc_info(self):
        """Bug #785695: log_exception_quietly uses the given exc_info."""
        calls = []
        self.overrideAttr(
            trace, "mutter", lambda *a, **kw: calls.append(a[0] if a else "")
        )
        try:
            raise errors.NotBranchError("passed-in-marker")
        except errors.NotBranchError:
            passed_info = sys.exc_info()
        try:
            raise errors.NotBranchError("current-marker")
        except errors.NotBranchError:
            trace.log_exception_quietly(passed_info)
        logged = "\n".join(calls)
        self.assertIn("passed-in-marker", logged)
        self.assertNotIn("current-marker", logged)

    def test_log_exception_quietly_no_arg_uses_sys_exc_info(self):
        """Default behaviour (no exc_info arg) unchanged."""
        calls = []
        self.overrideAttr(
            trace, "mutter", lambda *a, **kw: calls.append(a[0] if a else "")
        )
        try:
            raise errors.NotBranchError("sys-marker")
        except errors.NotBranchError:
            trace.log_exception_quietly()
        self.assertIn("sys-marker", "\n".join(calls))

    def test_report_external_import_error(self):
        """Short friendly message for missing system modules."""
        try:
            import ImaginaryModule
        except ModuleNotFoundError:
            msg = _format_exception()
        else:
            self.fail(f"somehow succeeded in importing {ImaginaryModule!r}")
        self.assertContainsRe(
            msg,
            "^brz: ERROR: No module named '?ImaginaryModule'?\n"
            "You may need to install this Python library separately.\n$",
        )

    def test_report_import_syntax_error(self):
        try:
            raise ImportError("syntax error")
        except ImportError:
            msg = _format_exception()
        self.assertContainsRe(msg, "Breezy has encountered an internal error")

    def test_trace_unicode(self):
        """Write Unicode to trace log."""
        self.log("the unicode character for benzene is \N{BENZENE RING}")
        log = self.get_log()
        self.assertContainsRe(log, "the unicode character for benzene is")

    def test_trace_argument_unicode(self):
        """Write a Unicode argument to the trace log."""
        mutter("the unicode character for benzene is %s", "\N{BENZENE RING}")
        log = self.get_log()
        self.assertContainsRe(log, "the unicode character")

    def test_trace_argument_utf8(self):
        """Write a Unicode argument to the trace log."""
        mutter("the unicode character for benzene is %s", "\N{BENZENE RING}".encode())
        log = self.get_log()
        self.assertContainsRe(log, "the unicode character")

    def test_trace_argument_exception(self):
        err = Exception("an error")
        mutter("can format stringable classes %s", err)
        log = self.get_log()
        self.assertContainsRe(log, "can format stringable classes an error")

    def test_report_broken_pipe(self):
        try:
            raise OSError(errno.EPIPE, "broken pipe foofofo")
        except OSError:
            msg = _format_exception()
            self.assertEqual(msg, "brz: broken pipe\n")
        else:
            self.fail("expected error not raised")

    def test_mutter_swallows_closed_trace_file(self):
        """``mutter`` must not re-raise when the trace file is closed."""

        class ClosedFile:
            closed = False

            def write(self, data):
                raise OSError(22, "Invalid argument")

        self.overrideAttr(trace, "_trace_file", ClosedFile())
        mutter("some message")  # must not raise

    def test_mutter_swallows_valueerror_on_closed_io(self):
        """``mutter`` tolerates the ValueError raised by closed BytesIO."""
        import io

        f = io.BytesIO()
        f.close()
        self.overrideAttr(trace, "_trace_file", f)
        mutter("another message")  # must not raise

    def assertLogContainsLine(self, log, string):
        """Assert log contains a line including log timestamp."""
        # Does not check absolute position in log as there may be kipple.
        self.assertContainsRe(log, "(?m)^\\d+\\.\\d+  " + re.escape(string))

    def test_mutter_callsite_1(self):
        """mutter_callsite can capture 1 level of stack frame."""
        mutter_callsite(1, "foo %s", "a string")
        log = self.get_log()
        # begin with the message
        self.assertLogContainsLine(log, "foo a string\nCalled from:\n")
        # should show two frame: this frame and the one above
        self.assertContainsRe(
            log, 'test_trace\\.py", line \\d+, in test_mutter_callsite_1\n'
        )
        # this frame should be the final one
        self.assertEndsWith(log, ' "a string")\n')

    def test_mutter_callsite_2(self):
        """mutter_callsite can capture 2 levels of stack frame."""
        mutter_callsite(2, "foo %s", "a string")
        log = self.get_log()
        # begin with the message
        self.assertLogContainsLine(log, "foo a string\nCalled from:\n")
        # should show two frame: this frame and the one above
        self.assertContainsRe(
            log, 'test_trace.py", line \\d+, in test_mutter_callsite_2\n'
        )
        # this frame should be the final one
        self.assertEndsWith(log, ' "a string")\n')

    def test_mutter_write_failure(self):
        """A failed write is reported, and later messages are still written."""

        class FailingFile(BytesIO):
            failing = False

            def write(self, data):
                if self.failing:
                    raise OSError(errno.ENOSPC, "No space left on device")
                return super().write(data)

        f = FailingFile()
        memento = push_log_file(f)
        self.addCleanup(pop_log_file, memento)
        f.failing = True
        mutter("lost")
        logging.getLogger("brz").debug("lost as well")
        f.failing = False
        mutter("kept")
        self.assertEqual(["kept"], re.findall("lost|kept", f.getvalue().decode()))

    def test_mutter_never_fails(self):
        """Even with unencodable input mutter should not raise errors."""
        mutter("can write unicode \xa7")
        mutter("can interpolate unicode %s", "\xa7")
        mutter(b"can write bytes \xa7")
        mutter("can repr bytes %r", b"\xa7")
        mutter("can interpolate bytes %s", b"\xa7")
        # Log will always be written as utf-8
        log = self.get_log()
        self.assertContainsRe(
            log,
            ".* +can write unicode \xa7\n"
            ".* +can interpolate unicode \xa7\n"
            ".* +can write bytes \ufffd\n"
            ".* +can repr bytes b'\\\\xa7'\n"
            ".* +can interpolate bytes (?:\ufffd|b'\\\\xa7')\n",
        )

    def test_show_error(self):
        show_error("error1")
        show_error("error2 \xb5 blah")
        show_error("arg: %s", "blah")
        show_error("arg2: %(key)s", {"key": "stuff"})
        try:
            raise Exception("oops")
        except BaseException:
            show_error("kwarg", exc_info=True)
        log = self.get_log()
        self.assertContainsRe(log, "error1")
        self.assertContainsRe(log, "error2 \xb5 blah")
        self.assertContainsRe(log, "arg: blah")
        self.assertContainsRe(log, "arg2: stuff")
        self.assertContainsRe(log, "kwarg")
        self.assertContainsRe(log, "Traceback \\(most recent call last\\):")
        self.assertContainsRe(
            log, 'File ".*test_trace.py", line .*, in test_show_error'
        )
        self.assertContainsRe(log, 'raise Exception\\("oops"\\)')
        self.assertContainsRe(log, "Exception: oops")

    def test_push_log_file(self):
        """Can push and pop log file, and this catches mutter messages.

        This is primarily for use in the test framework.
        """
        tmp1 = tempfile.NamedTemporaryFile()
        tmp2 = tempfile.NamedTemporaryFile()
        try:
            memento1 = push_log_file(tmp1, short=True)
            mutter("comment to file1")
            try:
                memento2 = push_log_file(tmp2, short=True)
                try:
                    mutter("comment to file2")
                finally:
                    pop_log_file(memento2)
                mutter("again to file1")
            finally:
                pop_log_file(memento1)
            # the files were opened in binary mode, so should have exactly
            # these bytes.  and removing the file as the log target should
            # have caused them to be flushed out.  need to match using regexps
            # as there's a timestamp at the front.
            tmp1.seek(0)
            self.assertContainsRe(
                tmp1.read(),
                b"\\d+\\.\\d+  comment to file1\n\\d+\\.\\d+  again to file1\n",
            )
            tmp2.seek(0)
            self.assertContainsRe(tmp2.read(), b"\\d+\\.\\d+  comment to file2\n")
        finally:
            tmp1.close()
            tmp2.close()

    def test_push_log_file_leaves_root_logger_alone(self):
        # A program using breezy keeps its own logging configuration.
        records = []

        class Recorder(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        root = logging.getLogger()
        recorder = Recorder()
        root.addHandler(recorder)
        self.addCleanup(root.removeHandler, recorder)
        handlers = root.handlers[:]
        tmp = tempfile.NamedTemporaryFile()
        self.addCleanup(tmp.close)
        memento = push_log_file(tmp, short=True)
        try:
            self.assertEqual(handlers, root.handlers)
            logging.getLogger("some.library").warning("library warning")
        finally:
            pop_log_file(memento)
        self.assertEqual(["library warning"], records)

    def test__open_brz_log_uses_stderr_for_failures(self):
        # If _open_brz_log cannot open the file, the failure is routed through
        # the `brz` logger so the test fixture's in-memory log attachment
        # captures it (rather than leaking to the real stderr).
        self.overrideEnv("BRZ_LOG", "/no-such-dir/brz.log")
        old_brz_log_filename = trace.get_brz_log_filename()
        self.addCleanup(trace.set_brz_log_filename, old_brz_log_filename)
        logf = trace._open_brz_log()
        if os.path.isdir("/no-such-dir"):
            raise TestSkipped("directory creation succeeded")
        self.assertIs(None, logf)
        self.assertContainsRe(
            self.get_log(),
            r"failed to open trace file: /no-such-dir/brz\.log: ",
        )

    def test__open_brz_log_hints_brz_log_on_permission_denied(self):
        """A permission-denied failure hints at BRZ_LOG."""
        import tempfile

        self.overrideAttr(sys, "stderr", StringIO())
        self.overrideAttr(trace, "_brz_log_filename")
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: os.chmod(d, 0o700) or os.rmdir(d))
        # Make directory unreadable/unwritable so opening a new file inside
        # raises EACCES.
        os.chmod(d, 0o500)
        target = os.path.join(d, "brz.log")
        self.overrideEnv("BRZ_LOG", target)
        logf = trace._open_brz_log()
        self.assertIs(None, logf)
        err = sys.stderr.getvalue()
        if "[Errno 13]" not in err:
            raise TestSkipped("platform does not report EACCES for this test")
        self.assertContainsString(err, "BRZ_LOG")

    def test__open_brz_log_ignores_cache_dir_error(self):
        # If the cache directory cannot be created and _open_brz_log thus
        # cannot open the file, the failure is routed through the `brz`
        # logger so the test fixture captures it as part of the test's
        # attached log output.
        self.overrideEnv("BRZ_LOG", None)
        self.overrideEnv("BRZ_HOME", "/no-such-dir")
        self.overrideEnv("XDG_CACHE_HOME", "/no-such-dir")
        old_brz_log_filename = trace.get_brz_log_filename()
        self.addCleanup(trace.set_brz_log_filename, old_brz_log_filename)
        logf = trace._open_brz_log()
        if os.path.isdir("/no-such-dir"):
            raise TestSkipped("directory creation succeeded")
        self.assertIs(None, logf)
        self.assertContainsRe(
            self.get_log(),
            r"failed to open trace file:.*/no-such-dir",
        )


class TestVerbosityLevel(TestCase):
    def test_verbosity_level(self):
        set_verbosity_level(1)
        self.assertEqual(1, get_verbosity_level())
        self.assertTrue(is_verbose())
        self.assertFalse(is_quiet())
        set_verbosity_level(-1)
        self.assertEqual(-1, get_verbosity_level())
        self.assertFalse(is_verbose())
        self.assertTrue(is_quiet())
        set_verbosity_level(0)
        self.assertEqual(0, get_verbosity_level())
        self.assertFalse(is_verbose())
        self.assertFalse(is_quiet())

    def test_be_quiet(self):
        # Confirm the old API still works
        be_quiet(True)
        self.assertEqual(-1, get_verbosity_level())
        be_quiet(False)
        self.assertEqual(0, get_verbosity_level())


class TestLogging(TestCase):
    """Check logging functionality robustly records information."""

    def test_note(self):
        trace.note("Noted")
        self.assertEqual("    INFO  Noted\n", self.get_log())

    def test_warning(self):
        trace.warning("Warned")
        self.assertEqual(" WARNING  Warned\n", self.get_log())

    def test_log(self):
        logging.getLogger("brz").error("Errored")
        self.assertEqual("   ERROR  Errored\n", self.get_log())

    def test_log_sub(self):
        logging.getLogger("brz.test_log_sub").debug("Whispered")
        self.assertEqual("   DEBUG  Whispered\n", self.get_log())

    def test_log_unicode_msg(self):
        logging.getLogger("brz").debug("\xa7")
        self.assertEqual("   DEBUG  \xa7\n", self.get_log())

    def test_log_unicode_arg(self):
        logging.getLogger("brz").debug("%s", "\xa7")
        self.assertEqual("   DEBUG  \xa7\n", self.get_log())

    def test_log_utf8_arg(self):
        logging.getLogger("brz").debug("%s", b"\xc2\xa7")
        expected = "   DEBUG  b'\\xc2\\xa7'\n"
        self.assertEqual(expected, self.get_log())

    def test_log_bytes_arg(self):
        logging.getLogger("brz").debug("%s", b"\xa7")
        self.get_log()
        self.assertEqual("   DEBUG  b'\\xa7'\n", self.get_log())

    def test_log_mixed_strings(self):
        logging.getLogger("brz").debug("%s", b"\xa7")
        self.get_log()
        self.assertEqual("   DEBUG  b'\\xa7'\n", self.get_log())

    def test_log_repr_broken(self):
        class BadRepr:
            def __repr__(self):
                raise ValueError("Broken object")

        logging.getLogger("brz").debug("%s", BadRepr())
        log = self.get_log()
        self.assertContainsRe(log, "ValueError: Broken object\n")
        self.assertContainsRe(log, "Logging record unformattable: '%s' % .*\n")


class TestBzrLog(TestCaseInTempDir):
    def test_log_rollover(self):
        temp_log_name = "test-log"
        trace_file = open(temp_log_name, "a")
        trace_file.writelines(["test_log_rollover padding\n"] * 200000)
        trace_file.close()
        _rollover_trace_maybe(temp_log_name)
        # should have been rolled over
        self.assertFalse(os.access(temp_log_name, os.R_OK))


class TestTraceConfiguration(TestCaseInTempDir):
    def test_default_config(self):
        config = trace.DefaultConfig()
        old_brz_log_filename = trace.get_brz_log_filename()
        self.addCleanup(trace.set_brz_log_filename, old_brz_log_filename)
        trace.set_brz_log_filename(None)
        expected_filename = trace._initialize_brz_log_filename()
        self.assertEqual(None, trace.get_brz_log_filename())
        config.__enter__()
        try:
            # Should have entered and setup a default filename.
            self.assertEqual(expected_filename, trace.get_brz_log_filename())
        finally:
            config.__exit__(None, None, None)
            # Should have exited and cleaned up.
            self.assertEqual(None, trace.get_brz_log_filename())

    def test_default_config_log_cannot_be_opened(self):
        self.overrideEnv("BRZ_LOG", "/no-such-dir/brz.log")
        old_brz_log_filename = trace.get_brz_log_filename()
        self.addCleanup(trace.set_brz_log_filename, old_brz_log_filename)
        trace.set_brz_log_filename(None)
        self.overrideAttr(sys, "stderr", StringIO())
        with trace.DefaultConfig():
            trace.note("hello")
        self.assertEqual("hello\n", sys.stderr.getvalue())
