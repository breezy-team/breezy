# Copyright (C) 2022 Jelmer Vernooij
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

"""Tests for GitHub."""

from datetime import datetime

from ....config import AuthenticationConfig
from ....errors import UnexpectedHttpStatus
from ....forge import UnsupportedForgeHostname
from ....tests import TestCase, TestCaseInTempDir, http_server
from ....transport import get_transport
from .. import _ssh_authentication_hint
from ..forge import GitHub, parse_timestring


class SSHAuthenticationHintTests(TestCase):
    def test_github_host(self):
        for host in ("github.com", "GitHub.COM."):
            with self.subTest(host=host):
                hint = _ssh_authentication_hint(host)
                self.assertIn("https://github.com/settings/keys", hint)
                self.assertIn("'git' as the SSH username", hint)

    def test_other_hosts(self):
        for host in ("notgithub.com", "github.com.example.net", "", None):
            with self.subTest(host=host):
                self.assertIsNone(_ssh_authentication_hint(host))


class ParseTimestringTests(TestCase):
    def test_simple(self):
        self.assertEqual(
            datetime(2011, 1, 26, 19, 1, 12), parse_timestring("2011-01-26T19:01:12Z")
        )


class UnexpectedStatusTests(TestCase):
    def test_full_url(self):
        class RequestHandler(http_server.TestingHTTPRequestHandler):
            def do_GET(self):
                self.send_error(403)

        server = http_server.HttpServer(RequestHandler)
        self.start_server(server)
        gh = GitHub(get_transport(server.get_url()))
        e = self.assertRaises(UnexpectedHttpStatus, gh._get_repo, "owner", "repo")
        self.assertEqual(server.get_url() + "repos/owner/repo", e.path)
        self.assertEqual(403, e.code)


class ProbeFromHostnameTests(TestCase):
    def test_other_host(self):
        e = self.assertRaises(
            UnsupportedForgeHostname, GitHub.probe_from_hostname, "example.invalid"
        )
        self.assertEqual("example.invalid", e.hostname)


class GitHubLoginTests(TestCaseInTempDir):
    def test_stores_token(self):
        self.run_bzr("github-login", stdin="mytoken\n")
        self.assertEqual(
            {
                "scheme": "https",
                "url": "https://api.github.com",
                "host": "github.com",
                "token": "mytoken",
                "private_token": "mytoken",
            },
            dict(AuthenticationConfig()._get_config()["Github"]),
        )
