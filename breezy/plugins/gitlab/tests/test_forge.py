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

from dromedary.errors import (
    NoSuchFile,
    RedirectRequested,
    TooManyRedirections,
    UnexpectedHttpStatus,
)
from dromedary.tests import http_server

from breezy.forge import (
    AutoMergeStatus,
    DiffRefs,
    DiffSide,
    HeadChanged,
    InlineComment,
    MergeProposalExists,
    MergeRequestsDisabled,
    MergeStatus,
    NoSuchProject,
    ProposalComment,
    ProposalEvent,
    ProposalEventKind,
    ProposalReview,
    ReviewOutcome,
    ReviewVerdict,
    ThreadReply,
    UnsupportedForge,
)
from breezy.git.mapping import default_mapping
from breezy.tests import TestCase, TestCaseInTempDir
from breezy.transport import get_transport

from .. import forge
from ..forge import (
    GitLab,
    GitLabConflict,
    GitLabError,
    GitLabLoginMissing,
    GitLabMergeProposal,
    GitlabMergeProposalBuilder,
    NotGitLabUrl,
    NotMergeRequestUrl,
    UnpublishedDraftNotes,
    _https_url,
    get_credentials_by_url,
    parse_gitlab_merge_request_url,
    parse_timestring,
    store_gitlab_token,
)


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

    def test_without_fraction(self):
        self.assertEqual(
            datetime(2018, 9, 7, 11, 16, 17),
            parse_timestring("2018-09-07T11:16:17Z"),
        )


class FakeResponse:
    def __init__(self, status, data=b"", headers=None):
        self.status = status
        self.data = data
        self.headers = headers or {}

    @property
    def text(self):
        return self.data.decode("utf-8")

    def getheaders(self):
        return self.headers

    def getheader(self, name):
        return self.headers.get(name)


def json_response(data, status=200, *, next_page=None):
    headers = {"X-Next-Page": next_page} if next_page else {}
    return FakeResponse(status, json.dumps(data).encode("utf-8"), headers)


class FakeTransport:
    """Transport answering requests from a table of canned responses."""

    base = "https://gitlab.example.com/"

    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.fields = []
        self.bodies = []

    def request(self, method, url, headers=None, fields=None, body=None):
        self.calls.append((method, url))
        self.fields.append(fields)
        self.bodies.append(body)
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


class GetAuthorTests(TestCase):
    def test_author(self):
        mp = GitLabMergeProposal(None, {"author": {"username": "jelmer"}})
        self.assertEqual("jelmer", mp.get_author())

    def test_no_author(self):
        mp = GitLabMergeProposal(None, {"author": None})
        self.assertIsNone(mp.get_author())


class MetadataTests(TestCase):
    def test_draft(self):
        mp = GitLabMergeProposal(None, {"draft": True, "work_in_progress": True})
        self.assertTrue(mp.is_work_in_progress())

    def test_not_draft(self):
        mp = GitLabMergeProposal(None, {"draft": False, "work_in_progress": False})
        self.assertFalse(mp.is_work_in_progress())

    def test_work_in_progress_only(self):
        mp = GitLabMergeProposal(None, {"work_in_progress": True})
        self.assertTrue(mp.is_work_in_progress())

    def test_timestamps(self):
        mp = GitLabMergeProposal(
            None,
            {
                "created_at": "2026-01-01T10:00:00.000Z",
                "updated_at": "2026-01-02T11:30:00.250Z",
            },
        )
        self.assertEqual(datetime(2026, 1, 1, 10, 0, 0), mp.get_created_at())
        self.assertEqual(datetime(2026, 1, 2, 11, 30, 0, 250000), mp.get_updated_at())


MR_URL = "https://gitlab.example.com/api/v4/projects/3/merge_requests/7"


class GetDiffTests(TestCase):
    def test_diff(self):
        diff = b"diff --git a/foo b/foo\n"
        transport = FakeTransport({MR_URL + "/raw_diffs": FakeResponse(200, diff)})
        mp = GitLabMergeProposal(
            GitLab(transport, "token"), {"project_id": 3, "iid": 7}
        )
        self.assertEqual(diff, mp.get_diff())

    def test_error(self):
        transport = FakeTransport({MR_URL + "/raw_diffs": FakeResponse(404)})
        mp = GitLabMergeProposal(
            GitLab(transport, "token"), {"project_id": 3, "iid": 7}
        )
        self.assertRaises(UnexpectedHttpStatus, mp.get_diff)


class GetDiffRefsTests(TestCase):
    def test_refs(self):
        mr = {
            "project_id": 3,
            "iid": 7,
            "sha": "a" * 40,
            "diff_refs": {
                "head_sha": "a" * 40,
                "base_sha": "b" * 40,
                "start_sha": "c" * 40,
            },
        }
        transport = FakeTransport({MR_URL: FakeResponse(200, json.dumps(mr).encode())})
        mp = GitLabMergeProposal(
            GitLab(transport, "token"), {"project_id": 3, "iid": 7}
        )
        self.assertEqual(
            DiffRefs(
                head_revision=b"git-v1:" + b"a" * 40,
                base_revision=b"git-v1:" + b"b" * 40,
                start_revision=b"git-v1:" + b"c" * 40,
            ),
            mp.get_diff_refs(),
        )
        self.assertEqual(b"git-v1:" + b"a" * 40, mp.get_source_revision())


HEAD_SHA = "a" * 40
NEW_SHA = "b" * 40
HEAD_REVISION = b"git-v1:" + HEAD_SHA.encode("ascii")
NEW_REVISION = b"git-v1:" + NEW_SHA.encode("ascii")


def mr_response(**mr):
    data = {
        "id": 23,
        "project_id": 3,
        "iid": 7,
        "sha": HEAD_SHA,
        "detailed_merge_status": "mergeable",
        "merge_when_pipeline_succeeds": False,
        "user": {"can_merge": True},
    }
    data.update(mr)
    return FakeResponse(200, json.dumps(data).encode("utf-8"))


MR_WEB = "https://gitlab.example.com/foo/bar/-/merge_requests/7"


def make_proposal(responses):
    transport = FakeTransport(responses)
    mp = GitLabMergeProposal(
        GitLab(transport, "token"),
        {"project_id": 3, "iid": 7, "sha": HEAD_SHA, "web_url": MR_WEB},
    )
    return mp, transport


class RebaseTests(TestCase):
    def test_rebase(self):
        mp, transport = make_proposal(
            {
                MR_URL + "?include_diverged_commits_count=true": mr_response(
                    diverged_commits_count=2
                ),
                MR_URL + "/rebase": FakeResponse(202, b'{"rebase_in_progress": true}'),
            }
        )
        self.assertTrue(mp.rebase(expected_revision=HEAD_REVISION))
        self.assertEqual(
            [
                ("GET", MR_URL + "?include_diverged_commits_count=true"),
                ("PUT", MR_URL + "/rebase"),
            ],
            transport.calls,
        )

    def test_up_to_date(self):
        mp, transport = make_proposal(
            {
                MR_URL + "?include_diverged_commits_count=true": mr_response(
                    diverged_commits_count=0
                ),
            }
        )
        self.assertFalse(mp.rebase())
        self.assertEqual(1, len(transport.calls))

    def test_head_changed(self):
        mp, transport = make_proposal(
            {
                MR_URL + "?include_diverged_commits_count=true": mr_response(
                    sha=NEW_SHA, diverged_commits_count=2
                ),
            }
        )
        e = self.assertRaises(HeadChanged, mp.rebase, expected_revision=HEAD_REVISION)
        self.assertEqual((HEAD_REVISION, NEW_REVISION), (e.expected, e.actual))
        self.assertEqual(1, len(transport.calls))


API_URL = "https://gitlab.example.com/api/v4/"


def sent(transport, method, url):
    return [
        json.loads(body)
        for (m, u), body in zip(transport.calls, transport.bodies, strict=True)
        if (m, u) == (method, url)
    ]


def notes_page(nodes, cursor=None):
    return json_response(
        {
            "data": {
                "project": {
                    "mergeRequest": {
                        "notes": {
                            "nodes": nodes,
                            "pageInfo": {
                                "hasNextPage": cursor is not None,
                                "endCursor": cursor,
                            },
                        }
                    }
                }
            }
        }
    )


def graphql_note(created_at, username, action=None, bot=False):
    return {
        "system": action is not None,
        "createdAt": created_at,
        "author": None if username is None else {"username": username, "bot": bot},
        "systemNoteMetadata": None if action is None else {"action": action},
    }


class IterEventsTests(TestCase):
    MR = {"project_id": 5, "iid": 2}
    VERSIONS_URL = (
        "https://gitlab.example.com/api/v4/projects/5/merge_requests/2/versions"
        "?per_page=50&page=1"
    )
    GRAPHQL_URL = "https://gitlab.example.com/api/graphql"

    def test_events(self):
        transport = FakeTransport(
            {
                self.VERSIONS_URL: json_response(
                    [
                        {
                            "head_commit_sha": "b" * 40,
                            "created_at": "2026-01-03T10:00:00.000Z",
                        },
                        {
                            "head_commit_sha": "a" * 40,
                            "created_at": "2026-01-01T10:00:00.000Z",
                        },
                    ]
                ),
                self.GRAPHQL_URL: [
                    notes_page(
                        [
                            graphql_note("2026-01-01T11:00:00Z", "ci", bot=True),
                            graphql_note(
                                "2026-01-01T12:00:00Z", "alice", "requested_changes"
                            ),
                            graphql_note("2026-01-03T10:00:00Z", "bob", "commit"),
                        ],
                        cursor="c1",
                    ),
                    notes_page(
                        [
                            graphql_note("2026-01-04T10:00:00Z", "alice", "approved"),
                            graphql_note("2026-01-04T11:00:00Z", None),
                            graphql_note("2026-01-05T10:00:00Z", "alice", "unapproved"),
                        ]
                    ),
                ],
            }
        )
        mp = GitLabMergeProposal(GitLab(transport, "token"), self.MR)

        def revid(sha):
            return default_mapping.revision_id_foreign_to_bzr(sha.encode("ascii"))

        events = mp.iter_events()
        self.assertEqual(
            [
                ProposalEvent(
                    kind=ProposalEventKind.PUSH,
                    actor=None,
                    timestamp=datetime(2026, 1, 1, 10, 0, 0),
                    revision=revid("a" * 40),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.COMMENT,
                    actor="ci",
                    timestamp=datetime(2026, 1, 1, 11, 0, 0),
                    actor_is_bot=True,
                ),
                ProposalEvent(
                    kind=ProposalEventKind.UNAPPROVAL,
                    actor="alice",
                    timestamp=datetime(2026, 1, 1, 12, 0, 0),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.PUSH,
                    actor=None,
                    timestamp=datetime(2026, 1, 3, 10, 0, 0),
                    revision=revid("b" * 40),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.APPROVAL,
                    actor="alice",
                    timestamp=datetime(2026, 1, 4, 10, 0, 0),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.COMMENT,
                    actor=None,
                    timestamp=datetime(2026, 1, 4, 11, 0, 0),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.UNAPPROVAL,
                    actor="alice",
                    timestamp=datetime(2026, 1, 5, 10, 0, 0),
                ),
            ],
            events,
        )
        # The "commit" system note from bob is suppressed; pushes come from
        # the versions, which do not record who pushed.
        self.assertNotIn("bob", [event.actor for event in events])

    def test_not_found(self):
        transport = FakeTransport(
            {
                self.VERSIONS_URL: json_response([]),
                self.GRAPHQL_URL: json_response({"data": {"project": None}}),
            }
        )
        mp = GitLabMergeProposal(GitLab(transport, "token"), self.MR)
        self.assertRaises(NoSuchProject, mp.iter_events)

    def test_graphql_errors(self):
        transport = FakeTransport(
            {
                self.VERSIONS_URL: json_response([]),
                self.GRAPHQL_URL: json_response(
                    {"data": None, "errors": [{"message": "boom"}]}
                ),
            }
        )
        mp = GitLabMergeProposal(GitLab(transport, "token"), self.MR)
        e = self.assertRaises(GitLabError, mp.iter_events)
        self.assertEqual("boom", e.error)


class LabelsTests(TestCase):
    def make_proposal(self, responses):
        transport = FakeTransport(responses)
        mr = {"project_id": 3, "iid": 7, "labels": ["bug"]}
        return transport, GitLabMergeProposal(GitLab(transport, "token"), mr)

    def test_get_labels(self):
        _, mp = self.make_proposal({})
        self.assertEqual(["bug"], mp.get_labels())

    def test_add_label(self):
        transport, mp = self.make_proposal(
            {
                MR_URL: FakeResponse(
                    200,
                    b'{"project_id": 3, "iid": 7, "labels": ["bug", "new label"]}',
                )
            }
        )
        mp.add_label("new label")
        self.assertEqual([("PUT", MR_URL)], transport.calls)
        self.assertEqual([{"add_labels": "new label"}], transport.fields)
        self.assertEqual(["bug", "new label"], mp.get_labels())

    def test_remove_label(self):
        transport, mp = self.make_proposal(
            {MR_URL: FakeResponse(200, b'{"project_id": 3, "iid": 7, "labels": []}')}
        )
        mp.remove_label("bug")
        self.assertEqual([("PUT", MR_URL)], transport.calls)
        self.assertEqual([{"remove_labels": "bug"}], transport.fields)
        self.assertEqual([], mp.get_labels())

    def test_comma(self):
        transport, mp = self.make_proposal({})
        self.assertRaises(ValueError, mp.add_label, "a,b")
        self.assertRaises(ValueError, mp.remove_label, "a,b")
        self.assertEqual([], transport.calls)


REVIEW_MR = {
    "project_id": 3,
    "iid": 7,
    "sha": HEAD_SHA,
    "web_url": "https://gitlab.example.com/foo/bar/-/merge_requests/7",
    "diff_refs": {
        "head_sha": HEAD_SHA,
        "base_sha": "c" * 40,
        "start_sha": "d" * 40,
    },
}


class PostReviewTests(TestCase):
    def make_proposal(self, responses):
        responses = {
            MR_URL: json_response(REVIEW_MR),
            MR_URL + "/draft_notes?page=1": json_response([]),
            **responses,
        }
        transport = FakeTransport(responses)
        mp = GitLabMergeProposal(
            GitLab(transport, "token"), {"project_id": 3, "iid": 7}
        )
        return transport, mp

    def test_review(self):
        transport, mp = self.make_proposal(
            {
                MR_URL + "/draft_notes": [
                    json_response({"id": 1}, 201),
                    json_response({"id": 2}, 201),
                    json_response({"id": 3}, 201),
                    json_response({"id": 4}, 201),
                ],
                MR_URL + "/draft_notes/bulk_publish": FakeResponse(204),
                MR_URL + "/approve": json_response({}, 201),
            }
        )
        self.assertIsNone(
            mp.post_review(
                HEAD_REVISION,
                body="Looks good",
                comments=[
                    InlineComment("foo", 3, DiffSide.NEW, "why?"),
                    InlineComment(
                        "bar", 5, DiffSide.OLD, "gone?", old_path="baz", new_line=6
                    ),
                ],
                replies=[ThreadReply("gid://gitlab/Discussion/abc", "done")],
                outcome=ReviewOutcome.APPROVE,
            )
        )
        position = {
            "position_type": "text",
            "base_sha": "c" * 40,
            "start_sha": "d" * 40,
            "head_sha": HEAD_SHA,
        }
        self.assertEqual(
            [
                {
                    "note": "why?",
                    "position": dict(
                        position,
                        old_path="foo",
                        new_path="foo",
                        old_line=None,
                        new_line=3,
                    ),
                },
                {
                    "note": "gone?",
                    "position": dict(
                        position,
                        old_path="baz",
                        new_path="bar",
                        old_line=None,
                        new_line=6,
                    ),
                },
                {"note": "done", "in_reply_to_discussion_id": "abc"},
                {"note": "Looks good"},
            ],
            sent(transport, "POST", MR_URL + "/draft_notes"),
        )
        self.assertEqual(
            [{}], sent(transport, "POST", MR_URL + "/draft_notes/bulk_publish")
        )
        self.assertEqual(
            [{"sha": HEAD_SHA}], sent(transport, "POST", MR_URL + "/approve")
        )

    def test_approve_only(self):
        transport, mp = self.make_proposal(
            {MR_URL + "/approve": json_response({}, 201)}
        )
        mp.post_review(HEAD_REVISION, outcome=ReviewOutcome.APPROVE)
        self.assertEqual(
            [
                ("GET", MR_URL),
                ("GET", MR_URL + "/draft_notes?page=1"),
                ("POST", MR_URL + "/approve"),
            ],
            transport.calls,
        )

    def test_approve_head_moved(self):
        transport, mp = self.make_proposal(
            {
                MR_URL: [json_response(REVIEW_MR), mr_response(sha=NEW_SHA)],
                MR_URL + "/approve": json_response({"message": "SHA mismatch"}, 409),
            }
        )
        e = self.assertRaises(
            HeadChanged, mp.post_review, HEAD_REVISION, outcome=ReviewOutcome.APPROVE
        )
        self.assertEqual((HEAD_REVISION, NEW_REVISION), (e.expected, e.actual))
        self.assertEqual(("GET", MR_URL), transport.calls[-1])

    def test_approve_conflict_without_head_change(self):
        _, mp = self.make_proposal(
            {MR_URL + "/approve": json_response({"message": "conflict"}, 409)}
        )
        self.assertRaises(
            GitLabConflict,
            mp.post_review,
            HEAD_REVISION,
            outcome=ReviewOutcome.APPROVE,
        )

    def test_request_changes(self):
        transport, mp = self.make_proposal(
            {
                MR_URL + "/draft_notes": json_response({"id": 1}, 201),
                MR_URL + "/draft_notes/bulk_publish": FakeResponse(204),
                "https://gitlab.example.com/api/graphql": json_response(
                    {"data": {"mergeRequestRequestChanges": {"errors": []}}}
                ),
            }
        )
        mp.post_review(
            HEAD_REVISION, body="Fix this", outcome=ReviewOutcome.REQUEST_CHANGES
        )
        [request] = sent(transport, "POST", "https://gitlab.example.com/api/graphql")
        self.assertEqual({"path": "foo/bar", "iid": "7"}, request["variables"])

    def test_request_changes_errors(self):
        _, mp = self.make_proposal(
            {
                MR_URL + "/draft_notes": json_response({"id": 1}, 201),
                MR_URL + "/draft_notes/bulk_publish": FakeResponse(204),
                "https://gitlab.example.com/api/graphql": json_response(
                    {
                        "data": {
                            "mergeRequestRequestChanges": {
                                "errors": ["cannot request changes"]
                            }
                        }
                    }
                ),
            }
        )
        self.assertRaises(
            GitLabError,
            mp.post_review,
            HEAD_REVISION,
            body="Fix this",
            outcome=ReviewOutcome.REQUEST_CHANGES,
        )

    def test_approve_with_comments(self):
        transport, mp = self.make_proposal(
            {
                MR_URL + "/draft_notes": [
                    json_response({"id": 1}, 201),
                    json_response({"id": 2}, 201),
                ],
                MR_URL + "/draft_notes/bulk_publish": FakeResponse(204),
                MR_URL + "/approve": json_response({}, 201),
            }
        )
        mp.post_review(
            HEAD_REVISION,
            body="Looks good",
            comments=[InlineComment("foo", 3, DiffSide.NEW, "nit")],
            outcome=ReviewOutcome.APPROVE,
        )
        self.assertEqual(
            [
                ("POST", MR_URL + "/draft_notes"),
                ("POST", MR_URL + "/draft_notes"),
                ("POST", MR_URL + "/draft_notes/bulk_publish"),
                ("POST", MR_URL + "/approve"),
            ],
            [c for c in transport.calls if c[0] == "POST"],
        )

    def test_head_changed(self):
        moved = dict(
            REVIEW_MR, diff_refs=dict(REVIEW_MR["diff_refs"], head_sha=NEW_SHA)
        )
        _, mp = self.make_proposal({MR_URL: json_response(moved)})
        e = self.assertRaises(HeadChanged, mp.post_review, HEAD_REVISION, body="Hi")
        self.assertEqual((HEAD_REVISION, NEW_REVISION), (e.expected, e.actual))

    def test_existing_draft_notes(self):
        _, mp = self.make_proposal(
            {MR_URL + "/draft_notes?page=1": json_response([{"id": 9}])}
        )
        self.assertRaises(
            UnpublishedDraftNotes, mp.post_review, HEAD_REVISION, body="Hi"
        )

    def test_failure_deletes_drafts(self):
        transport, mp = self.make_proposal(
            {
                MR_URL + "/draft_notes": [
                    json_response({"id": 1}, 201),
                    json_response({"message": "bad position"}, 400),
                ],
                MR_URL + "/draft_notes/1": FakeResponse(204),
            }
        )
        self.assertRaises(
            UnexpectedHttpStatus,
            mp.post_review,
            HEAD_REVISION,
            body="Hi",
            comments=[InlineComment("foo", 3, DiffSide.NEW, "why?")],
        )
        self.assertEqual(("DELETE", MR_URL + "/draft_notes/1"), transport.calls[-1])

    def test_empty(self):
        transport, mp = self.make_proposal({})
        self.assertRaises(ValueError, mp.post_review, HEAD_REVISION)
        self.assertEqual([], transport.calls)


class GetFileTextTests(TestCase):
    url = (
        "https://gitlab.example.com/api/v4/projects/3/repository/files/"
        f"sub%2FREADME/raw?ref={HEAD_SHA}"
    )

    def make_proposal(self, response):
        transport = FakeTransport({self.url: response})
        mr = {"project_id": 4, "target_project_id": 3}
        return GitLabMergeProposal(GitLab(transport, "token"), mr)

    def test_found(self):
        mp = self.make_proposal(FakeResponse(200, b"hi\n"))
        self.assertEqual(b"hi\n", mp.get_file_text("sub/README", HEAD_REVISION))

    def test_missing(self):
        mp = self.make_proposal(FakeResponse(404))
        e = self.assertRaises(NoSuchFile, mp.get_file_text, "sub/README", HEAD_REVISION)
        self.assertEqual("sub/README", e.path)

    def test_error(self):
        mp = self.make_proposal(FakeResponse(500))
        self.assertRaises(
            UnexpectedHttpStatus, mp.get_file_text, "sub/README", HEAD_REVISION
        )


def note(id, body, created_at, username="alice", system=False, type=None):
    return {
        "id": id,
        "type": type,
        "body": body,
        "author": {"username": username},
        "created_at": created_at,
        "system": system,
    }


class IterCommentsTests(TestCase):
    def test_comments(self):
        mp, _ = make_proposal(
            {
                MR_URL + "/discussions?per_page=50&page=1": json_response(
                    [
                        {
                            "notes": [
                                note(1, "First", "2024-01-01T00:00:00.000Z"),
                                note(4, "Reply", "2024-01-04T00:00:00.000Z", "bob"),
                            ]
                        },
                        {
                            "notes": [
                                note(
                                    2,
                                    "On a line",
                                    "2024-01-02T00:00:00.000Z",
                                    type="DiffNote",
                                ),
                            ]
                        },
                    ],
                    next_page="2",
                ),
                MR_URL + "/discussions?per_page=50&page=2": json_response(
                    [
                        {
                            "notes": [
                                note(
                                    3,
                                    "added 1 commit",
                                    "2024-01-03T00:00:00.000Z",
                                    system=True,
                                ),
                            ]
                        },
                        {
                            "notes": [
                                note(5, "Later", "2024-01-03T12:00:00.000Z", "carol"),
                            ]
                        },
                    ]
                ),
            }
        )
        self.assertEqual(
            [
                ProposalComment(
                    author="alice",
                    body="First",
                    created_at=datetime(2024, 1, 1),
                    url=MR_WEB + "#note_1",
                ),
                ProposalComment(
                    author="carol",
                    body="Later",
                    created_at=datetime(2024, 1, 3, 12),
                    url=MR_WEB + "#note_5",
                ),
                ProposalComment(
                    author="bob",
                    body="Reply",
                    created_at=datetime(2024, 1, 4),
                    url=MR_WEB + "#note_4",
                ),
            ],
            list(mp.iter_comments()),
        )


class IterReviewsTests(TestCase):
    def test_approvals_only(self):
        mp, _ = make_proposal(
            {
                MR_URL + "/approvals": json_response(
                    {
                        "approved_by": [
                            {
                                "user": {"username": "alice"},
                                "approved_at": "2024-01-02T00:00:00.000Z",
                            }
                        ]
                    }
                ),
                MR_URL + "/reviewers": json_response(
                    [
                        {
                            "user": {"username": "alice"},
                            "state": "approved",
                            "created_at": "2024-01-01T00:00:00.000Z",
                        }
                    ]
                ),
            }
        )
        self.assertEqual(
            [
                ProposalReview(
                    author="alice",
                    verdict=ReviewVerdict.APPROVED,
                    body=None,
                    submitted_at=datetime(2024, 1, 2),
                    revision=None,
                )
            ],
            list(mp.iter_reviews()),
        )

    def requested_changes_responses(self, notes):
        return {
            MR_URL + "/approvals": json_response(
                {
                    "approved_by": [
                        {
                            "user": {"username": "alice"},
                            "approved_at": "2024-01-05T00:00:00.000Z",
                        }
                    ]
                }
            ),
            MR_URL + "/reviewers": json_response(
                [
                    {
                        "user": {"username": "bob"},
                        "state": "requested_changes",
                        "created_at": "2024-01-01T00:00:00.000Z",
                    }
                ]
            ),
            MR_URL + "/notes?sort=asc&order_by=created_at&per_page=50&page=1": (
                json_response(notes)
            ),
        }

    def test_requested_changes(self):
        mp, _ = make_proposal(
            self.requested_changes_responses(
                [
                    note(
                        1,
                        "requested changes",
                        "2024-01-02T00:00:00.000Z",
                        "bob",
                        system=True,
                    ),
                    note(2, "requested changes", "2024-01-03T00:00:00.000Z", "bob"),
                    note(
                        3,
                        "requested changes",
                        "2024-01-04T00:00:00.000Z",
                        "bob",
                        system=True,
                    ),
                ]
            )
        )
        self.assertEqual(
            [
                ProposalReview(
                    author="bob",
                    verdict=ReviewVerdict.CHANGES_REQUESTED,
                    body=None,
                    submitted_at=datetime(2024, 1, 4),
                    revision=None,
                ),
                ProposalReview(
                    author="alice",
                    verdict=ReviewVerdict.APPROVED,
                    body=None,
                    submitted_at=datetime(2024, 1, 5),
                    revision=None,
                ),
            ],
            list(mp.iter_reviews()),
        )

    def test_requested_changes_without_note(self):
        mp, _ = make_proposal(self.requested_changes_responses([]))
        self.assertRaises(GitLabError, mp.iter_reviews)


def mr(project_id, iid, project):
    return {
        "project_id": project_id,
        "iid": iid,
        "web_url": f"https://gitlab.example.com/{project}/-/merge_requests/{iid}",
        "references": {"full": f"{project}!{iid}"},
    }


class ProposalListingTests(TestCase):
    def test_review_requests(self):
        transport = FakeTransport(
            {
                API_URL + "user": json_response({"username": "jelmer"}),
                API_URL + "merge_requests?scope=all&state=opened"
                "&reviewer_username=jelmer&per_page=50&page=1": json_response(
                    [mr(1, 2, "foo/bar")]
                ),
            }
        )
        [mp] = GitLab(transport, "token").iter_my_review_requests()
        self.assertEqual(
            "https://gitlab.example.com/foo/bar/-/merge_requests/2", mp.url
        )

    def test_reviewed(self):
        transport = FakeTransport(
            {
                API_URL + "user": json_response({"username": "jelmer"}),
                API_URL + "merge_requests?scope=all&state=all"
                "&reviewer_username=jelmer&per_page=50&page=1": json_response(
                    [mr(1, 2, "foo/bar"), mr(1, 3, "foo/bar")]
                ),
                API_URL + "projects/1/merge_requests/2/reviewers": json_response(
                    [
                        {"user": {"username": "other"}, "state": "unreviewed"},
                        {"user": {"username": "jelmer"}, "state": "approved"},
                    ]
                ),
                API_URL + "projects/1/merge_requests/3/reviewers": json_response(
                    [
                        {"user": {"username": "jelmer"}, "state": "review_started"},
                        {"user": {"username": "other"}, "state": "reviewed"},
                    ]
                ),
            }
        )
        gl = GitLab(transport, "token")
        self.assertEqual(
            ["https://gitlab.example.com/foo/bar/-/merge_requests/2"],
            [mp.url for mp in gl.iter_my_reviewed_proposals(status="all")],
        )

    def test_proposals_in_my_projects(self):
        transport = FakeTransport(
            {
                API_URL + "groups?min_access_level=40&per_page=50&page=1": (
                    FakeResponse(
                        200,
                        json.dumps(
                            [
                                {"id": 1, "full_path": "debian"},
                                {"id": 2, "full_path": "debian/sub"},
                                {"id": 3, "full_path": "excluded"},
                            ]
                        ).encode("utf-8"),
                        headers={"X-Next-Page": "2"},
                    )
                ),
                API_URL + "groups?min_access_level=40&per_page=50&page=2": (
                    json_response([{"id": 4, "full_path": "other"}])
                ),
                API_URL + "groups/1/merge_requests?state=opened&non_archived=true"
                "&per_page=50&page=1": json_response(
                    [mr(10, 1, "debian/foo"), mr(11, 2, "debian/skip/bar")]
                ),
                API_URL + "groups/4/merge_requests?state=opened&non_archived=true"
                "&per_page=50&page=1": json_response([mr(12, 3, "other/baz")]),
                API_URL + "projects?owned=true&archived=false"
                "&per_page=50&page=1": json_response(
                    [
                        {"id": 20, "path_with_namespace": "jelmer/own"},
                        {"id": 21, "path_with_namespace": "jelmer/skip"},
                    ]
                ),
                API_URL + "projects/20/merge_requests?state=opened"
                "&per_page=50&page=1": json_response([mr(20, 4, "jelmer/own")]),
            }
        )
        gl = GitLab(transport, "token")
        self.assertEqual(
            [
                "https://gitlab.example.com/debian/foo/-/merge_requests/1",
                "https://gitlab.example.com/other/baz/-/merge_requests/3",
                "https://gitlab.example.com/jelmer/own/-/merge_requests/4",
            ],
            [
                mp.url
                for mp in gl.iter_proposals_in_my_projects(
                    exclude=["excluded", "debian/skip", "jelmer/skip"]
                )
            ],
        )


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


class GetMergeStatusTests(TestCase):
    def get_status(self, strategies=(), graphql_sha=HEAD_SHA, **mr):
        mp, _ = make_proposal(
            {
                MR_URL: mr_response(**mr),
                "https://gitlab.example.com/api/graphql": json_response(
                    {
                        "data": {
                            "mergeRequest": {
                                "diffHeadSha": graphql_sha,
                                "availableAutoMergeStrategies": strategies,
                            }
                        }
                    }
                ),
            }
        )
        return mp.get_merge_status()

    def test_mergeable(self):
        self.assertEqual(
            MergeStatus(
                head_revision=HEAD_REVISION,
                mergeable=True,
                as_admin_only=False,
                reason=None,
                auto_merge=AutoMergeStatus.UNAVAILABLE,
            ),
            self.get_status(),
        )

    def test_auto_merge_available_pending_approval(self):
        status = self.get_status(
            ["merge_when_checks_pass"], detailed_merge_status="not_approved"
        )
        self.assertEqual(
            (False, "not approved", AutoMergeStatus.AVAILABLE),
            (status.mergeable, status.reason, status.auto_merge),
        )

    def test_auto_merge_unknown_when_head_changes_between_requests(self):
        status = self.get_status(["merge_when_checks_pass"], graphql_sha=NEW_SHA)
        self.assertEqual(HEAD_REVISION, status.head_revision)
        self.assertEqual(AutoMergeStatus.UNKNOWN, status.auto_merge)

    def test_no_permission(self):
        status = self.get_status(
            detailed_merge_status="ci_still_running", user={"can_merge": False}
        )
        self.assertEqual(
            (False, "no permission to merge", AutoMergeStatus.UNAVAILABLE),
            (status.mergeable, status.reason, status.auto_merge),
        )

    def test_auto_merge_enabled(self):
        status = self.get_status(
            detailed_merge_status="ci_still_running",
            merge_when_pipeline_succeeds=True,
        )
        self.assertEqual(AutoMergeStatus.ENABLED, status.auto_merge)


class MergeTests(TestCase):
    def test_merge_expected_revision(self):
        mp, transport = make_proposal({MR_URL + "/merge": mr_response(state="merged")})
        mp.merge(expected_revision=HEAD_REVISION)
        self.assertEqual(
            [
                {
                    "merge_commit_message": None,
                    "merge_when_pipeline_succeeds": False,
                    "squash": False,
                    "should_remove_source_branch": False,
                    "sha": HEAD_SHA,
                }
            ],
            transport.fields,
        )

    def test_auto_merge_expected_revision(self):
        mp, transport = make_proposal({MR_URL + "/merge": mr_response(state="merged")})
        mp.merge(auto=True, expected_revision=HEAD_REVISION)
        self.assertEqual(
            [
                {
                    "merge_commit_message": None,
                    "merge_when_pipeline_succeeds": True,
                    "squash": False,
                    "should_remove_source_branch": False,
                    "sha": HEAD_SHA,
                }
            ],
            transport.fields,
        )

    def test_head_changed(self):
        mp, _ = make_proposal(
            {
                MR_URL + "/merge": FakeResponse(
                    409, b'{"message": "SHA does not match HEAD of source branch"}'
                ),
                MR_URL: mr_response(sha=NEW_SHA),
            }
        )
        e = self.assertRaises(HeadChanged, mp.merge, expected_revision=HEAD_REVISION)
        self.assertEqual((HEAD_REVISION, NEW_REVISION), (e.expected, e.actual))

    def test_conflict_without_head_change(self):
        mp, _ = make_proposal(
            {
                MR_URL + "/merge": FakeResponse(409, b'{"message": "conflict"}'),
                MR_URL: mr_response(),
            }
        )
        self.assertRaises(GitLabConflict, mp.merge, expected_revision=HEAD_REVISION)


class ProbeFromUrlTests(TestCaseInTempDir):
    def _start_server(self, status, headers=()):
        class RequestHandler(http_server.TestingHTTPRequestHandler):
            def do_GET(self):
                body = b'{"username": "jelmer"}'
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http_server.HttpServer(RequestHandler)
        self.start_server(server)
        return server.get_url()

    def test_stored_login(self):
        url = self._start_server(200)
        store_gitlab_token("local", url, "sekrit")
        forge = GitLab.probe_from_url(url + "jelmer/example")
        self.assertEqual(url, forge.base_url)
        self.assertEqual("jelmer", forge.get_current_user())

    def test_login_missing(self):
        for status in (200, 401):
            with self.subTest(status=status):
                url = self._start_server(
                    status, [("X-Gitlab-Feature-Category", "groups_and_projects")]
                )
                e = self.assertRaises(
                    GitLabLoginMissing, GitLab.probe_from_url, url + "jelmer/example"
                )
                self.assertEqual(url, e.forge)

    def test_not_gitlab(self):
        header = [("X-Gitlab-Feature-Category", "groups_and_projects")]
        for status, headers in [(200, []), (301, []), (404, header)]:
            with self.subTest(status=status, headers=headers):
                url = self._start_server(status, headers)
                self.assertRaises(
                    UnsupportedForge, GitLab.probe_from_url, url + "jelmer/example"
                )

    def test_unsupported_scheme(self):
        self.assertRaises(
            UnsupportedForge, GitLab.probe_from_url, "ftp://gitlab.example.com/a/b"
        )
