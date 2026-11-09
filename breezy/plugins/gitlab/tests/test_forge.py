# Copyright (C) 2020 Jelmer Vernooij <jelmer@jelmer.uk>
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
# Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  USA

import json
from datetime import datetime

from breezy.errors import (
    PermissionDenied,
    RedirectRequested,
    TooManyRedirections,
    UnexpectedHttpStatus,
)
from breezy.forge import MergeProposalExists, MergeRequestsDisabled, NoSuchProject
from breezy.plugins.gitlab import forge
from breezy.plugins.gitlab.forge import (
    GitLab,
    GitLabConflict,
    GitlabMergeProposalBuilder,
    NotGitLabUrl,
    NotMergeRequestUrl,
    _https_url,
    get_credentials_by_url,
    parse_gitlab_merge_request_url,
    parse_timestring,
    store_gitlab_token,
)
from breezy.tests import TestCase, TestCaseInTempDir, http_server
from breezy.transport import get_transport


class ParseGitLabMergeRequestUrlTests(TestCase):
    def test_invalid(self):
        self.assertRaises(
            NotMergeRequestUrl,
            parse_gitlab_merge_request_url,
            "https://salsa.debian.org/",
        )
        self.assertRaises(
            NotGitLabUrl, parse_gitlab_merge_request_url, "bzr://salsa.debian.org/"
        )
        self.assertRaises(
            NotGitLabUrl, parse_gitlab_merge_request_url, "https:///salsa.debian.org/"
        )
        self.assertRaises(
            NotMergeRequestUrl,
            parse_gitlab_merge_request_url,
            "https://salsa.debian.org/jelmer/salsa",
        )

    def test_old_style(self):
        self.assertEqual(
            ("salsa.debian.org", "jelmer/salsa", 4),
            parse_gitlab_merge_request_url(
                "https://salsa.debian.org/jelmer/salsa/merge_requests/4"
            ),
        )

    def test_new_style(self):
        self.assertEqual(
            ("salsa.debian.org", "jelmer/salsa", 4),
            parse_gitlab_merge_request_url(
                "https://salsa.debian.org/jelmer/salsa/-/merge_requests/4"
            ),
        )


class ParseTimestringTests(TestCase):
    def test_simple(self):
        self.assertEqual(
            datetime(2018, 9, 7, 11, 16, 17, 520000),
            parse_timestring("2018-09-07T11:16:17.520Z"),
        )


class FakeResponse:
    def __init__(self, status, data=b"", headers=None):
        self.status = status
        self.data = data
        self.headers = headers or {}

    def getheaders(self):
        return self.headers

    def getheader(self, name):
        return self.headers.get(name)

    @property
    def text(self):
        return self.data.decode()


class FakeTransport:
    """Transport answering requests from a table of canned responses."""

    base = "https://gitlab.example.com/"

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def request(self, method, url, headers=None, fields=None, body=None):
        self.calls.append((method, url))
        response = self.responses[url]
        if isinstance(response, list):
            response = response.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class GetProjectTests(TestCase):
    def test_found(self):
        transport = FakeTransport(
            {
                "https://gitlab.example.com/api/v4/projects/foo%2Fbar": (
                    FakeResponse(200, b'{"path_with_namespace": "foo/bar"}')
                ),
            }
        )
        gl = GitLab(transport, "token")
        self.assertEqual(
            {"path_with_namespace": "foo/bar"},
            gl._get_project("foo/bar"),
        )

    def test_missing_without_redirect(self):
        transport = FakeTransport(
            {
                "https://gitlab.example.com/api/v4/projects/foo%2Fbar": (
                    FakeResponse(404)
                ),
                "https://gitlab.example.com/foo/bar": FakeResponse(200),
            }
        )
        gl = GitLab(transport, "token")
        e = self.assertRaises(NoSuchProject, gl._get_project, "foo/bar")
        self.assertEqual("foo/bar", e.project)
        self.assertEqual("Project does not exist: foo/bar.", str(e))

    def test_missing_numeric_id(self):
        # GitLab takes a numeric id too; breezy passes one in _get_project_name.
        transport = FakeTransport(
            {
                "https://gitlab.example.com/api/v4/projects/123": FakeResponse(404),
            }
        )
        gl = GitLab(transport, "token")
        e = self.assertRaises(NoSuchProject, gl._get_project, 123)
        self.assertEqual("123", e.project)
        self.assertEqual("Project does not exist: 123.", str(e))
        self.assertEqual(
            [("GET", "https://gitlab.example.com/api/v4/projects/123")],
            transport.calls,
        )

    def test_redirect_followed(self):
        transport = FakeTransport(
            {
                "https://gitlab.example.com/api/v4/projects/foo%2Fold": (
                    FakeResponse(404)
                ),
                "https://gitlab.example.com/foo/old": RedirectRequested(
                    "https://gitlab.example.com/foo/old",
                    "https://gitlab.example.com/foo/new",
                    is_permanent=True,
                ),
                "https://gitlab.example.com/api/v4/projects/foo%2Fnew": (
                    FakeResponse(200, b'{"path_with_namespace": "foo/new"}')
                ),
            }
        )
        gl = GitLab(transport, "token")
        self.assertEqual({"path_with_namespace": "foo/new"}, gl._get_project("foo/old"))
        self.assertEqual(
            [
                ("GET", "https://gitlab.example.com/api/v4/projects/foo%2Fold"),
                ("GET", "https://gitlab.example.com/foo/old"),
                ("GET", "https://gitlab.example.com/api/v4/projects/foo%2Fnew"),
            ],
            transport.calls,
        )


class ApiRedirectTests(TestCase):
    old = "https://gitlab.example.com/api/v4/projects/foo%2Fbar"
    new = "https://gitlab.example.com/api/v4/projects/123"

    def test_moved_project(self):
        transport = FakeTransport(
            {
                self.old: RedirectRequested(self.old, self.new, is_permanent=True),
                self.new: FakeResponse(200, b'{"path_with_namespace": "new/bar"}'),
            }
        )
        gl = GitLab(transport, "token")
        self.assertEqual({"path_with_namespace": "new/bar"}, gl._get_project("foo/bar"))
        self.assertEqual([("GET", self.old), ("GET", self.new)], transport.calls)

    def test_redirect_outside_api(self):
        target = "https://gitlab.example.com/users/sign_in"
        transport = FakeTransport(
            {self.old: RedirectRequested(self.old, target, is_permanent=False)}
        )
        gl = GitLab(transport, "token")
        e = self.assertRaises(RedirectRequested, gl._get_project, "foo/bar")
        self.assertEqual(target, e.target)
        self.assertEqual([("GET", self.old)], transport.calls)

    def test_redirect_loop(self):
        transport = FakeTransport(
            {
                self.old: RedirectRequested(self.old, self.new, is_permanent=True),
                self.new: RedirectRequested(self.new, self.old, is_permanent=True),
            }
        )
        gl = GitLab(transport, "token")
        self.assertRaises(TooManyRedirections, gl._get_project, "foo/bar")

    def test_post_not_followed(self):
        url = "https://gitlab.example.com/api/v4/projects/foo%2Fbar/fork"
        transport = FakeTransport(
            {url: RedirectRequested(url, self.new + "/fork", is_permanent=True)}
        )
        gl = GitLab(transport, "token")
        self.assertRaises(RedirectRequested, gl.fork_project, "foo/bar")
        self.assertEqual([("POST", url)], transport.calls)


class ConflictTests(TestCase):
    def _gitlab(self, path, message):
        data = json.dumps({"message": message}).encode()
        url = "https://gitlab.example.com/api/v4/" + path
        return GitLab(FakeTransport({url: FakeResponse(409, data)}), "token")

    def test_fork_project(self):
        gl = self._gitlab(
            "projects/group%2Fproj/fork",
            {"name": ["has already been taken"], "path": ["is reserved", "is bad"]},
        )
        e = self.assertRaises(GitLabConflict, gl.fork_project, "group/proj")
        self.assertEqual(
            "name has already been taken; path is reserved, is bad", e.reason
        )

    def test_update_merge_request(self):
        gl = self._gitlab("projects/1/merge_requests/2", "Some conflict")
        e = self.assertRaises(GitLabConflict, gl._update_merge_request, 1, 2, {})
        self.assertEqual("Some conflict", e.reason)

    def test_create_merge_request(self):
        gl = self._gitlab(
            "projects/1/merge_requests",
            ["Another open merge request already exists for this source branch: !5"],
        )
        e = self.assertRaises(
            GitLabConflict,
            gl._create_mergerequest,
            "title",
            1,
            2,
            "source",
            "target",
            "description",
        )
        self.assertEqual(
            "Another open merge request already exists for this source branch: !5",
            e.reason,
        )

    def test_merge_request_exists(self):
        path = "projects/group%2Fproj/merge_requests/5"
        url = "https://gitlab.example.com/api/v4/" + path
        mr = {"web_url": "https://gitlab.example.com/group/proj/-/merge_requests/5"}
        gl = GitLab(
            FakeTransport({url: FakeResponse(200, json.dumps(mr).encode())}), "token"
        )
        e = self.assertRaises(
            MergeProposalExists,
            gl._handle_merge_request_conflict,
            "Another open merge request already exists for this source branch: !5",
            "https://gitlab.example.com/fork/proj",
            "group/proj",
        )
        self.assertEqual(mr["web_url"], e.existing_proposal.get_web_url())


class FakeBranch:
    def __init__(self, user_url, name):
        self.user_url = user_url
        self.name = name


class MergeRequestsDisabledTests(TestCase):
    def setUp(self):
        super().setUp()
        self.source = FakeBranch("https://gitlab.example.com/fork/proj", "fix")
        self.target = FakeBranch("https://gitlab.example.com/group/proj", "main")
        base = "https://gitlab.example.com/api/v4/projects/"
        self.gl = GitLab(
            FakeTransport(
                {
                    base + "fork%2Fproj": FakeResponse(
                        200, b'{"id": 2, "path_with_namespace": "fork/proj"}'
                    ),
                    base + "group%2Fproj": FakeResponse(
                        200,
                        b'{"id": 1, "path_with_namespace": "group/proj", '
                        b'"merge_requests_enabled": false}',
                    ),
                }
            ),
            "token",
        )

    def test_iter_proposals(self):
        e = self.assertRaises(
            MergeRequestsDisabled,
            list,
            self.gl.iter_proposals(self.source, self.target, "open"),
        )
        self.assertEqual("group/proj", e.project)

    def test_create_proposal(self):
        builder = GitlabMergeProposalBuilder(self.gl, self.source, self.target)
        e = self.assertRaises(
            MergeRequestsDisabled, builder.create_proposal, "Fix a thing"
        )
        self.assertEqual("group/proj", e.project)


class DeleteProjectTests(TestCase):
    def test_missing_numeric_id(self):
        transport = FakeTransport(
            {
                "https://gitlab.example.com/api/v4/projects/123": FakeResponse(404),
            }
        )
        gl = GitLab(transport, "token")
        e = self.assertRaises(NoSuchProject, gl.delete_project, 123)
        self.assertEqual("123", e.project)


class ListPagedTests(TestCase):
    url = "https://gitlab.example.com/api/v4/merge_requests?per_page=2&page="

    def setUp(self):
        super().setUp()
        self.overrideAttr(forge, "LIST_PAGE_RETRY_DELAY", 0)

    def test_retries_transient_error(self):
        page1 = FakeResponse(200, b"[1, 2]", {"X-Next-Page": "2"})
        page2 = FakeResponse(200, b"[3]")
        transport = FakeTransport(
            {
                self.url + "1": [page1],
                self.url + "2": [FakeResponse(503), FakeResponse(500), page2],
            }
        )
        gl = GitLab(transport, "token")
        self.assertEqual([1, 2, 3], list(gl._list_paged("merge_requests", per_page=2)))
        self.assertEqual(
            [
                ("GET", self.url + "1"),
                ("GET", self.url + "2"),
                ("GET", self.url + "2"),
                ("GET", self.url + "2"),
            ],
            transport.calls,
        )

    def test_gives_up(self):
        transport = FakeTransport({self.url + "1": [FakeResponse(503)] * 4})
        gl = GitLab(transport, "token")
        e = self.assertRaises(
            UnexpectedHttpStatus, list, gl._list_paged("merge_requests", per_page=2)
        )
        self.assertEqual(503, e.code)
        self.assertEqual([("GET", self.url + "1")] * 4, transport.calls)

    def test_other_errors_not_retried(self):
        transport = FakeTransport({self.url + "1": [FakeResponse(404)]})
        gl = GitLab(transport, "token")
        self.assertRaises(
            UnexpectedHttpStatus, list, gl._list_paged("merge_requests", per_page=2)
        )
        self.assertEqual([("GET", self.url + "1")], transport.calls)


class UnexpectedStatusTests(TestCase):
    def _start_server(self, statuses):
        class RequestHandler(http_server.TestingHTTPRequestHandler):
            def do_GET(self):
                self.send_error(statuses[self.path])

        server = http_server.HttpServer(RequestHandler)
        self.start_server(server)
        return server.get_url()

    def test_full_url(self):
        url = self._start_server({"/api/v4/projects/foo%2Fbar": 403})
        gl = GitLab(get_transport(url), "token")
        e = self.assertRaises(UnexpectedHttpStatus, gl._get_project, "foo/bar")
        self.assertEqual(url + "api/v4/projects/foo%2Fbar", e.path)
        self.assertEqual(403, e.code)

    def test_full_url_on_redirect_check(self):
        url = self._start_server({"/api/v4/projects/foo%2Fbar": 404, "/foo/bar": 403})
        gl = GitLab(get_transport(url), "token")
        e = self.assertRaises(UnexpectedHttpStatus, gl._get_project, "foo/bar")
        self.assertEqual(url + "foo/bar", e.path)
        self.assertEqual(403, e.code)


class HttpsUrlTests(TestCaseInTempDir):
    def test_https_url(self):
        for host, url in [
            ("gitlab.com", "https://gitlab.com/"),
            ("127.0.0.1", "https://127.0.0.1/"),
            ("127.0.0.1:8443", "https://127.0.0.1:8443/"),
            ("::1", "https://[::1]/"),
            ("[::1]", "https://[::1]/"),
        ]:
            with self.subTest(host=host):
                self.assertEqual(url, _https_url(host))

    def test_ipv6_stored_login(self):
        store_gitlab_token("local", "https://[::1]", "token")
        credentials = get_credentials_by_url(_https_url("::1"))
        self.assertEqual("token", credentials["private_token"])


class PermissionDeniedTests(TestCase):
    def test_get_merge_request(self):
        url = "https://gitlab.example.com/api/v4/projects/foo%2Fbar/merge_requests/1"
        body = b'{"message": "403 Forbidden"}'
        gl = GitLab(FakeTransport({url: FakeResponse(403, body)}), "token")
        e = self.assertRaises(PermissionDenied, gl._get_merge_request, "foo/bar", 1)
        self.assertEqual(
            'Permission denied: "' + url + '": {"message": "403 Forbidden"}', str(e)
        )
