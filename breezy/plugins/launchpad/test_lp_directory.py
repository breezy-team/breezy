# Copyright (C) 2007-2012, 2016 Canonical Ltd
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

"""Tests for directory lookup through Launchpad.net."""

from ... import transport
from ...branch import Branch
from ...directory_service import directories
from ...tests import (
    TestCase,
    TestCaseWithMemoryTransport,
)
from ...urlutils import InvalidURL
from . import _register_directory
from .lp_directory import _resolve


class FakeResolveFactory:
    def __init__(self, test, expected_path, result):
        self._test = test
        self._expected_path = expected_path
        self._result = result

    def __call__(self, path, url):
        self._test.assertEqual(self._expected_path, path)
        return self._result


class DirectoryOpenBranchTests(TestCaseWithMemoryTransport):
    def test_directory_open_branch(self):
        # Test that opening an lp: branch redirects to the real location.
        target_branch = self.make_branch("target")

        class FooService:
            """A directory service that maps the name to a FILE url."""

            def look_up(self, name, url, purpose=None):
                if url == "lp:///apt":
                    return target_branch.base.rstrip("/")
                return "!unexpected look_up value!"

        directories.remove("lp:")
        directories.register("lp:", FooService, "Map lp URLs to local urls")
        self.addCleanup(_register_directory)
        self.addCleanup(directories.remove, "lp:")
        t = transport.get_transport("lp:///apt")
        branch = Branch.open_from_transport(t)
        self.assertEqual(target_branch.base, branch.base)


class ResolveMalformedUrlTests(TestCase):
    def test_lp_double_slash_rejected(self):
        self.assertRaises(InvalidURL, _resolve, "lp://my-project")

    def test_lp_empty_path_rejected(self):
        self.assertRaises(InvalidURL, _resolve, "lp:")

    def test_lp_slash_only_rejected(self):
        self.assertRaises(InvalidURL, _resolve, "lp:///")

    def test_missing_project_mentions_path_and_syntax(self):
        """When the project has no git repo, name the path and show the
        full lp:~owner/project/branch syntax so users can fix typos.
        """
        from . import lp_api, lp_directory

        class _Repos:
            def getByPath(self, path):
                return None

        class _Launchpad:
            git_repositories = _Repos()

        self.overrideAttr(lp_api, "connect_launchpad", lambda *a, **kw: _Launchpad())
        e = self.assertRaises(
            InvalidURL,
            lp_directory._resolve_via_api,
            "no-such-project",
            "lp:no-such-project",
        )
        text = str(e)
        self.assertIn("no-such-project", text)
        self.assertIn("lp:~owner/project/branch", text)

    def test_lp_all_login_required_suggests_lp_login(self):
        """If every returned URL requires a login, say so."""
        from . import lp_directory

        self.overrideAttr(
            lp_directory,
            "_resolve_via_api",
            lambda path, url, api_base_url=None: {
                "urls": [
                    "bzr+ssh://bazaar.launchpad.net/+branch/bzr-rewrite",
                    "sftp://bazaar.launchpad.net/+branch/bzr-rewrite",
                ],
            },
        )
        self.overrideAttr(lp_directory, "get_lp_login", lambda: None)
        e = self.assertRaises(InvalidURL, _resolve, "lp:bzr-rewrite")
        self.assertContainsRe(str(e), r"brz launchpad-login")


class ResolveHttpsFallbackHint(TestCase):
    """When resolving an ``lp:`` URL picks http/https and the user has no
    Launchpad login, hint at ``launchpad-login`` so follow-on
    ``Not a branch`` errors are easy to diagnose.
    """

    def test_https_without_login_notes_launchpad_login(self):
        from breezy import trace
        from breezy.plugins.launchpad import lp_directory

        self.overrideAttr(lp_directory, "get_lp_login", lambda: None)
        self.overrideAttr(
            lp_directory,
            "_resolve_via_api",
            lambda path, url, api_base_url=None: {
                "urls": [
                    "git+ssh://git.launchpad.net/~me/proj/+git/repo",
                    "https://git.launchpad.net/~me/proj/+git/repo",
                ]
            },
        )
        notes = []
        self.overrideAttr(trace, "note", lambda msg, *a, **kw: notes.append(msg))
        result = lp_directory._resolve("lp:~me/proj/branch")
        self.assertEqual("https://git.launchpad.net/~me/proj/+git/repo", result)
        self.assertEqual(
            [
                "Using anonymous HTTP(S) access to Launchpad. If you get a "
                '"Not a branch" error for a private repository, try '
                '"brz launchpad-login YOUR_ID" to use SSH.'
            ],
            notes,
        )

    def test_https_with_login_does_not_note(self):
        from breezy import trace
        from breezy.plugins.launchpad import lp_directory

        self.overrideAttr(lp_directory, "get_lp_login", lambda: "alice")
        self.overrideAttr(
            lp_directory,
            "_resolve_via_api",
            lambda path, url, api_base_url=None: {
                "urls": ["https://git.launchpad.net/~me/proj/+git/repo"]
            },
        )
        notes = []
        self.overrideAttr(trace, "note", lambda msg, *a, **kw: notes.append(msg))
        result = lp_directory._resolve("lp:~me/proj/branch")
        self.assertEqual("https://git.launchpad.net/~me/proj/+git/repo", result)
        self.assertEqual([], notes)


class ResolveLoginFallbackTests(TestCase):
    """Test how the requested access affects the public URL fallback."""

    def _patch_resolver(self, urls):
        from breezy.plugins.launchpad import lp_directory

        self.overrideAttr(
            lp_directory,
            "_resolve_via_api",
            lambda path, url, api_base_url=None: {"urls": urls},
        )

    def _notes(self):
        from breezy import trace

        captured = []
        self.overrideAttr(trace, "note", lambda msg, *a, **kw: captured.append(msg))
        warnings = []
        self.overrideAttr(trace, "warning", lambda msg, *a, **kw: warnings.append(msg))
        return captured, warnings

    def test_readonly_fallback_notes_not_warns(self):
        from breezy.plugins.launchpad import lp_directory

        self.overrideAttr(lp_directory, "get_lp_login", lambda: None)
        self._patch_resolver(
            [
                "bzr+ssh://bazaar.launchpad.net/+branch/foo",
                "http://bazaar.launchpad.net/+branch/foo",
            ]
        )
        notes, warnings = self._notes()
        result = _resolve("lp:foo")
        self.assertEqual("http://bazaar.launchpad.net/+branch/foo", result)
        self.assertEqual([], warnings)
        self.assertEqual(1, len(notes))
        self.assertIn("launchpad-login", notes[0])

    def test_read_fallback_is_quiet(self):
        from . import lp_directory

        self.overrideAttr(lp_directory, "get_lp_login", lambda: None)
        public_url = "https://git.launchpad.net/foo"
        self._patch_resolver(["git+ssh://git.launchpad.net/foo", public_url])
        notes, warnings = self._notes()

        self.assertEqual(public_url, directories.dereference("lp:foo", purpose="read"))
        self.assertEqual([], notes)
        self.assertEqual([], warnings)

    def test_write_requires_login(self):
        from . import lp_directory

        self.overrideAttr(lp_directory, "get_lp_login", lambda: None)
        self._patch_resolver(
            ["git+ssh://git.launchpad.net/foo", "https://git.launchpad.net/foo"]
        )
        notes, warnings = self._notes()

        error = self.assertRaises(
            InvalidURL, directories.dereference, "lp:foo", purpose="write"
        )
        self.assertIn("lp:foo", str(error))
        self.assertIn("brz launchpad-login", str(error))
        self.assertEqual([], notes)
        self.assertEqual([], warnings)

    def test_no_note_when_logged_in(self):
        from breezy.plugins.launchpad import lp_directory

        self.overrideAttr(lp_directory, "get_lp_login", lambda: "alice")
        self._patch_resolver(
            [
                "bzr+ssh://bazaar.launchpad.net/+branch/foo",
                "http://bazaar.launchpad.net/+branch/foo",
            ]
        )
        notes, warnings = self._notes()
        result = directories.dereference("lp:foo", purpose="write")
        self.assertIn("bzr+ssh://", result)
        self.assertEqual([], notes)
        self.assertEqual([], warnings)

    def test_no_readonly_note_when_first_url_is_public(self):
        from breezy.plugins.launchpad import lp_directory

        self.overrideAttr(lp_directory, "get_lp_login", lambda: None)
        self._patch_resolver(["http://bazaar.launchpad.net/+branch/foo"])
        notes, warnings = self._notes()
        result = _resolve("lp:foo")
        self.assertEqual("http://bazaar.launchpad.net/+branch/foo", result)
        self.assertEqual(1, len(notes))
        self.assertIn("Using anonymous HTTP(S) access", notes[0])
        self.assertEqual([], warnings)
