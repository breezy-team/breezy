# Copyright (C) 2021 Jelmer Vernooij <jelmer@jelmer.uk>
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

import json
import os
from datetime import datetime

from dromedary import errors as transport_errors
from dromedary.tests import http_server

from breezy import bedding
from breezy.forge import HeadChanged, NoSuchProject, UnsupportedForge
from breezy.tests import TestCase, TestCaseInTempDir

from ..forge import (
    DEFAULT_PAGE_SIZE,
    Gitea,
    GiteaLoginMissing,
    GiteaMergeProposal,
    NotGiteaUrl,
    NotMergeRequestUrl,
    UnknownLabels,
    iter_tokens,
    parse_gitea_merge_request_url,
    parse_gitea_url,
    parse_timestring,
    store_gitea_token,
)


class ParseGiteaUrlTests(TestCase):
    def test_simple(self):
        self.assertEqual(
            ("codeberg.org", "jelmer/example"),
            parse_gitea_url("https://codeberg.org/jelmer/example"),
        )

    def test_strip_git_suffix(self):
        self.assertEqual(
            ("codeberg.org", "jelmer/example"),
            parse_gitea_url("https://codeberg.org/jelmer/example.git"),
        )

    def test_invalid_scheme(self):
        self.assertRaises(NotGiteaUrl, parse_gitea_url, "bzr://codeberg.org/jelmer/x")

    def test_missing_host(self):
        self.assertRaises(NotGiteaUrl, parse_gitea_url, "https:///jelmer/x")


class ParseGiteaMergeRequestUrlTests(TestCase):
    def test_simple(self):
        self.assertEqual(
            ("codeberg.org", "jelmer/example", 4),
            parse_gitea_merge_request_url(
                "https://codeberg.org/jelmer/example/pulls/4"
            ),
        )

    def test_not_a_pull(self):
        self.assertRaises(
            NotMergeRequestUrl,
            parse_gitea_merge_request_url,
            "https://codeberg.org/jelmer/example",
        )

    def test_issue_is_not_a_pull(self):
        self.assertRaises(
            NotMergeRequestUrl,
            parse_gitea_merge_request_url,
            "https://codeberg.org/jelmer/example/issues/4",
        )

    def test_invalid_scheme(self):
        self.assertRaises(
            NotGiteaUrl,
            parse_gitea_merge_request_url,
            "bzr://codeberg.org/jelmer/example/pulls/4",
        )


class ParseTimestringTests(TestCase):
    def test_offset(self):
        self.assertEqual(
            datetime(2018, 9, 7, 11, 16, 17),
            parse_timestring("2018-09-07T11:16:17+02:00"),
        )

    def test_zulu(self):
        self.assertEqual(
            datetime(2018, 9, 7, 11, 16, 17),
            parse_timestring("2018-09-07T11:16:17Z"),
        )


class FakeResponse:
    """A canned HTTP response."""

    def __init__(self, status, payload=None):
        self.status = status
        self.data = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.text = self.data.decode("utf-8")

    def getheaders(self):
        return {}


class FakeTransport:
    """A transport that answers API requests from a table of responses."""

    base = "https://gitea.example.com/"

    def __init__(self, responses):
        self.responses = responses
        self.requests = []
        self.bodies = []

    def request(self, method, url, headers=None, fields=None, body=None):
        self.requests.append((method, url, headers["Authorization"]))
        self.bodies.append(body)
        return self.responses[(method, url[len(self.base + "api/v1/") :])]


def repo(full_name, fork):
    owner = full_name.split("/")[0]
    return {"full_name": full_name, "fork": fork, "owner": {"login": owner}}


USER = ("GET", "user")
ME = FakeResponse(200, {"login": "me"})


class IterMyForksTests(TestCase):
    def test_current_user(self):
        transport = FakeTransport(
            {
                USER: ME,
                ("GET", "user/repos?limit=50&page=1"): FakeResponse(
                    200,
                    [
                        repo("me/fork", True),
                        repo("me/own", False),
                        repo("other/fork", True),
                        repo("me/fork2", True),
                    ],
                ),
            }
        )
        gitea = Gitea(transport, "secret")
        self.assertEqual(["me/fork", "me/fork2"], list(gitea.iter_my_forks()))
        self.assertEqual(
            [
                ("GET", "https://gitea.example.com/api/v1/user", "token secret"),
                (
                    "GET",
                    "https://gitea.example.com/api/v1/user/repos?limit=50&page=1",
                    "token secret",
                ),
            ],
            transport.requests,
        )

    def test_owner(self):
        transport = FakeTransport(
            {
                ("GET", "users/other/repos?limit=50&page=1"): FakeResponse(
                    200, [repo("other/fork", True), repo("other/own", False)]
                ),
            }
        )
        gitea = Gitea(transport, "secret")
        self.assertEqual(["other/fork"], list(gitea.iter_my_forks(owner="other")))

    def test_owner_case(self):
        transport = FakeTransport(
            {
                ("GET", "users/Other/repos?limit=50&page=1"): FakeResponse(
                    200, [repo("other/fork", True)]
                ),
            }
        )
        gitea = Gitea(transport, "secret")
        self.assertEqual(["other/fork"], list(gitea.iter_my_forks(owner="Other")))

    def test_paged(self):
        first = [repo(f"me/fork{i}", True) for i in range(DEFAULT_PAGE_SIZE)]
        transport = FakeTransport(
            {
                USER: ME,
                ("GET", "user/repos?limit=50&page=1"): FakeResponse(200, first),
                ("GET", "user/repos?limit=50&page=2"): FakeResponse(
                    200, [repo("me/last", True)]
                ),
            }
        )
        gitea = Gitea(transport, "secret")
        self.assertEqual(
            [r["full_name"] for r in first] + ["me/last"],
            list(gitea.iter_my_forks()),
        )

    def test_no_repositories(self):
        transport = FakeTransport(
            {USER: ME, ("GET", "user/repos?limit=50&page=1"): FakeResponse(200, [])}
        )
        gitea = Gitea(transport, "secret")
        self.assertEqual([], list(gitea.iter_my_forks()))

    def test_forbidden(self):
        transport = FakeTransport(
            {
                USER: ME,
                ("GET", "user/repos?limit=50&page=1"): FakeResponse(
                    403, {"message": "token does not have the required scope"}
                ),
            }
        )
        gitea = Gitea(transport, "secret")
        self.assertRaises(
            transport_errors.PermissionDenied, list, gitea.iter_my_forks()
        )


class ForkRepoTests(TestCase):
    def fork(self, owner):
        transport = FakeTransport(
            {
                USER: ME,
                ("POST", "repos/other/repo/forks"): FakeResponse(
                    202, repo("me/repo", True)
                ),
            }
        )
        Gitea(transport, "secret").fork_repo("other/repo", owner=owner)
        return json.loads(transport.bodies[-1])

    def test_current_user(self):
        self.assertEqual({}, self.fork("me"))

    def test_current_user_case(self):
        self.assertEqual({}, self.fork("Me"))

    def test_organization(self):
        self.assertEqual({"organization": "team"}, self.fork("team"))


class DeleteProjectTests(TestCase):
    def delete(self, status):
        transport = FakeTransport({("DELETE", "repos/me/fork"): FakeResponse(status)})
        Gitea(transport, "secret").delete_project("me/fork")
        return transport

    def test_deleted(self):
        transport = self.delete(204)
        self.assertEqual(
            [
                (
                    "DELETE",
                    "https://gitea.example.com/api/v1/repos/me/fork",
                    "token secret",
                )
            ],
            transport.requests,
        )

    def test_missing(self):
        e = self.assertRaises(NoSuchProject, self.delete, 404)
        self.assertEqual("me/fork", e.project)

    def test_forbidden(self):
        self.assertRaises(transport_errors.PermissionDenied, self.delete, 403)

    def test_unexpected_status(self):
        e = self.assertRaises(transport_errors.UnexpectedHttpStatus, self.delete, 500)
        self.assertEqual("https://gitea.example.com/api/v1/repos/me/fork", e.path)
        self.assertEqual(500, e.code)


class CreatePullTests(TestCase):
    def create(self, labels):
        transport = FakeTransport(
            {
                ("GET", "repos/other/repo/labels?limit=50&page=1"): FakeResponse(
                    200, [{"id": 3, "name": "bug"}, {"id": 7, "name": "lintian-fixes"}]
                ),
                ("GET", "orgs/other/labels?limit=50&page=1"): FakeResponse(
                    404, {"message": "GetOrgByName"}
                ),
                ("POST", "repos/other/repo/pulls"): FakeResponse(201, {"number": 1}),
            }
        )
        Gitea(transport, "secret")._create_pull(
            "other/repo", "Title", "me:fix", "main", "Body", labels=labels
        )
        return json.loads(transport.bodies[-1])

    def test_labels(self):
        self.assertEqual(
            {
                "title": "Title",
                "head": "me:fix",
                "base": "main",
                "body": "Body",
                "labels": [7, 3],
            },
            self.create(["lintian-fixes", "bug"]),
        )

    def test_unknown_label(self):
        e = self.assertRaises(UnknownLabels, self.create, ["bug", "nope"])
        self.assertEqual("No such labels in other/repo: nope", str(e))


class GiteaConfigTestCase(TestCaseInTempDir):
    def write_config(self, name, contents):
        os.makedirs(bedding.config_dir(), exist_ok=True)
        with open(os.path.join(bedding.config_dir(), name), "w") as f:
            f.write(contents)


class ProbeFromHostnameTests(GiteaConfigTestCase):
    def setUp(self):
        super().setUp()
        self.write_config(
            "gitea.conf",
            "[example]\nurl = http://gitea.example.com:3000/\nprivate_token = sekrit\n",
        )

    def test_known_hostname(self):
        forge = Gitea.probe_from_hostname("gitea.example.com")
        self.assertEqual("gitea.example.com", forge.base_hostname)
        self.assertEqual("http://gitea.example.com:3000/", forge.base_url)
        self.assertEqual({"Authorization": "token sekrit"}, forge.headers)

    def test_unknown_hostname(self):
        self.assertRaises(UnsupportedForge, Gitea.probe_from_hostname, "codeberg.org")

    def test_hostname_case_is_ignored(self):
        forge = Gitea.probe_from_hostname("Gitea.Example.COM")
        self.assertEqual("http://gitea.example.com:3000/", forge.base_url)

    def test_first_matching_instance_wins(self):
        self.write_config(
            "gitea.conf",
            "[three]\nurl = http://gitea.example.com:3000/\nprivate_token = a\n"
            "[eight]\nurl = http://gitea.example.com:8080/\nprivate_token = b\n",
        )
        forge = Gitea.probe_from_hostname("gitea.example.com")
        self.assertEqual("http://gitea.example.com:3000/", forge.base_url)


class IterTokensTests(GiteaConfigTestCase):
    def test_entry_without_url_is_skipped(self):
        self.write_config(
            "authentication.conf",
            "[gitea]\nforge = gitea\nprivate_token = sekrit\n",
        )
        self.assertRaises(
            UnsupportedForge, Gitea.probe_from_hostname, "gitea.example.com"
        )
        self.assertEqual([], list(iter_tokens()))


class MergeTests(TestCase):
    pull_path = "repos/me/repo/pulls/1"
    head_sha = "a" * 40
    head_revision = b"git-v1:" + head_sha.encode("ascii")

    def make_proposal(self, response, current_sha):
        pr = {
            "number": 1,
            "base": {"repo": {"full_name": "me/repo"}},
            "head": {"sha": self.head_sha},
        }
        transport = FakeTransport(
            {
                ("POST", self.pull_path + "/merge"): response,
                ("GET", self.pull_path): FakeResponse(
                    200, dict(pr, head={"sha": current_sha})
                ),
            }
        )
        return GiteaMergeProposal(Gitea(transport, "secret"), pr), transport

    def test_merge_expected_revision(self):
        mp, transport = self.make_proposal(FakeResponse(200), self.head_sha)
        mp.merge(expected_revision=self.head_revision)
        self.assertEqual(
            {"Do": "merge", "head_commit_id": self.head_sha},
            json.loads(transport.bodies[0]),
        )

    def test_head_changed(self):
        current_sha = "b" * 40
        mp, _ = self.make_proposal(
            FakeResponse(409, {"message": "head out of date"}), current_sha
        )
        error = self.assertRaises(
            HeadChanged, mp.merge, expected_revision=self.head_revision
        )
        self.assertEqual(self.head_revision, error.expected)
        self.assertEqual(b"git-v1:" + current_sha.encode("ascii"), error.actual)

    def test_conflict_without_head_change(self):
        mp, _ = self.make_proposal(
            FakeResponse(409, {"message": "conflict"}), self.head_sha
        )
        self.assertRaises(
            transport_errors.UnexpectedHttpStatus,
            mp.merge,
            expected_revision=self.head_revision,
        )


class GetAuthorTests(TestCase):
    def test_author(self):
        mp = GiteaMergeProposal(None, {"user": {"login": "jelmer"}})
        self.assertEqual("jelmer", mp.get_author())

    def test_no_user(self):
        mp = GiteaMergeProposal(None, {"user": None})
        self.assertIsNone(mp.get_author())


class TimestampTests(TestCase):
    def test_timestamps(self):
        mp = GiteaMergeProposal(
            None,
            {
                "created_at": "2026-01-01T10:00:00Z",
                "updated_at": "2026-01-02T11:30:00+02:00",
            },
        )
        self.assertEqual(datetime(2026, 1, 1, 10, 0, 0), mp.get_created_at())
        self.assertEqual(datetime(2026, 1, 2, 11, 30, 0), mp.get_updated_at())


class ProbeFromUrlTests(TestCaseInTempDir):
    def _start_server(self, status, body):
        class RequestHandler(http_server.TestingHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http_server.HttpServer(RequestHandler)
        self.start_server(server)
        return server.get_url()

    def test_stored_login(self):
        url = self._start_server(200, b'{"login": "jelmer"}')
        store_gitea_token("local", url, "sekrit")
        forge = Gitea.probe_from_url(url + "jelmer/example")
        self.assertEqual(url, forge.base_url)
        self.assertEqual("jelmer", forge.get_current_user())

    def test_login_missing(self):
        url = self._start_server(200, b'{"version": "1.22.0"}')
        e = self.assertRaises(
            GiteaLoginMissing, Gitea.probe_from_url, url + "jelmer/example"
        )
        self.assertEqual(url, e.forge)

    def test_not_gitea(self):
        for status, body in [(200, b"{}"), (200, b"<html>"), (301, b"")]:
            with self.subTest(status=status, body=body):
                url = self._start_server(status, body)
                self.assertRaises(
                    UnsupportedForge, Gitea.probe_from_url, url + "jelmer/example"
                )

    def test_unsupported_scheme(self):
        self.assertRaises(
            UnsupportedForge, Gitea.probe_from_url, "ftp://gitea.example.com/a/b"
        )
