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

import json
from datetime import datetime

from ....config import AuthenticationConfig
from ....errors import UnexpectedHttpStatus
from ....tests import TestCase, TestCaseInTempDir, http_server
from ....transport import get_transport
from .. import _ssh_authentication_hint
from ..forge import GitHub, GitHubMergeProposal, parse_timestring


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


class FakeResponse:
    def __init__(self, status, text="{}"):
        self.status = status
        self.text = text


class FakeTransport:
    base = "https://api.github.com/"

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers=None, body=None, retries=None):
        self.calls.append((method, url, json.loads(body) if body else None))
        return self.responses.pop(0)


class MergeTests(TestCase):
    pr = {
        "url": "https://api.github.com/repos/o/r/pulls/1",
        "node_id": "PR_1",
        "head": {
            "ref": "topic/fix",
            "repo": {"url": "https://api.github.com/repos/fork/r"},
        },
    }

    def merge(self, transport, **kwargs):
        GitHubMergeProposal(GitHub(transport), self.pr).merge(**kwargs)

    def test_default(self):
        transport = FakeTransport(FakeResponse(200))
        self.merge(transport)
        self.assertEqual(
            [("PUT", self.pr["url"] + "/merge", {"merge_method": "merge"})],
            transport.calls,
        )

    def test_squash_and_remove_source_branch(self):
        transport = FakeTransport(FakeResponse(200), FakeResponse(204))
        self.merge(
            transport, commit_message="msg", method="squash", remove_source_branch=True
        )
        self.assertEqual(
            [
                (
                    "PUT",
                    self.pr["url"] + "/merge",
                    {"merge_method": "squash", "commit_message": "msg"},
                ),
                (
                    "DELETE",
                    "https://api.github.com/repos/fork/r/git/refs/heads/topic/fix",
                    None,
                ),
            ],
            transport.calls,
        )

    def test_auto(self):
        transport = FakeTransport(FakeResponse(200, '{"data": {}}'))
        self.merge(
            transport, commit_message="Subject\n\nBody\n", auto=True, method="rebase"
        )
        [(method, url, body)] = transport.calls
        self.assertEqual("POST", method)
        self.assertEqual("https://api.github.com/graphql", url)
        self.assertEqual(
            {
                "pullRequestId": "PR_1",
                "mergeMethod": "REBASE",
                "commitHeadline": "Subject",
                "commitBody": "\nBody\n",
            },
            body["variables"],
        )
        for name in body["variables"]:
            # Once in the declaration, once where it is used.
            self.assertEqual(2, body["query"].count(f"${name}"))

    def test_auto_remove_source_branch(self):
        transport = FakeTransport()
        self.assertRaises(
            NotImplementedError,
            self.merge,
            transport,
            auto=True,
            remove_source_branch=True,
        )
        self.assertEqual([], transport.calls)

    def test_unknown_method(self):
        transport = FakeTransport()
        self.assertRaises(ValueError, self.merge, transport, method="octopus")
        self.assertEqual([], transport.calls)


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
