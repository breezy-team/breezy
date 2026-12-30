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

from dromedary.errors import NoSuchFile, UnexpectedHttpStatus
from dromedary.tests import http_server

from .... import urlutils
from ....forge import (
    AutoMergeStatus,
    AutoMergeUnavailable,
    DiffRefs,
    DiffSide,
    HeadChanged,
    InlineComment,
    MergeStatus,
    NoSuchProject,
    ProposalComment,
    ProposalEvent,
    ProposalEventKind,
    ProposalReview,
    ReviewOutcome,
    ReviewVerdict,
    ThreadReply,
)
from ....git.mapping import default_mapping
from ....tests import TestCase
from ....transport import get_transport
from .. import _ssh_authentication_hint
from ..forge import (
    GitHub,
    GitHubMergeProposal,
    GraphqlErrors,
    ValidationFailed,
    _LazyDict,
    parse_timestring,
)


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


class GetAuthorTests(TestCase):
    def test_author(self):
        mp = GitHubMergeProposal(None, {"user": {"login": "jelmer"}})
        self.assertEqual("jelmer", mp.get_author())

    def test_no_user(self):
        mp = GitHubMergeProposal(None, {"user": None})
        self.assertIsNone(mp.get_author())


class FakeResponse:
    """A canned HTTP response."""

    def __init__(self, status, body=None):
        self.status = status
        if body is None:
            self.data = b""
        elif isinstance(body, bytes):
            self.data = body
        else:
            self.data = json.dumps(body).encode("utf-8")

    @property
    def text(self):
        return self.data.decode("utf-8")

    def getheaders(self):
        return {}


class FakeTransport:
    """A transport answering requests from a table of canned responses.

    A list of responses is answered in order, one per request.
    """

    base = "https://api.github.com/"

    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    def request(self, method, url, headers=None, body=None, retries=None):
        self.requests.append((method, url, headers, body))
        response = self.responses[(method, url)]
        if isinstance(response, list):
            return response.pop(0)
        return response


class MetadataTests(TestCase):
    def test_draft(self):
        mp = GitHubMergeProposal(None, {"draft": True})
        self.assertTrue(mp.is_work_in_progress())

    def test_not_draft(self):
        mp = GitHubMergeProposal(None, {"draft": False})
        self.assertFalse(mp.is_work_in_progress())

    def test_timestamps(self):
        mp = GitHubMergeProposal(
            None,
            {
                "created_at": "2026-01-01T10:00:00Z",
                "updated_at": "2026-01-02T11:30:00Z",
            },
        )
        self.assertEqual(datetime(2026, 1, 1, 10, 0, 0), mp.get_created_at())
        self.assertEqual(datetime(2026, 1, 2, 11, 30, 0), mp.get_updated_at())

    def test_search_result(self):
        # Search results only include a summary of the pull request, so the
        # rest is retrieved when needed.
        url = "https://api.github.com/repos/foo/bar/pulls/1"
        search = "https://api.github.com/search/issues?q=is%3Apr%20is%3Aopen%20author%3Ajelmer&per_page=100&page={}"
        transport = FakeTransport(
            {
                ("GET", search.format(1)): FakeResponse(
                    200, {"items": [{"pull_request": {"url": url}}]}
                ),
                ("GET", search.format(2)): FakeResponse(200, {"items": []}),
                ("GET", url): FakeResponse(
                    200,
                    {"url": url, "draft": True, "created_at": "2026-01-01T10:00:00Z"},
                ),
            }
        )
        [mp] = GitHub(transport).iter_my_proposals(author="jelmer")
        self.assertTrue(mp.is_work_in_progress())
        self.assertEqual(datetime(2026, 1, 1, 10, 0, 0), mp.get_created_at())


class LazyDictTests(TestCase):
    def make_dict(self):
        self.loads = 0

        def load():
            self.loads += 1
            return {"a": 1, "b": 2}

        return _LazyDict({"a": 1}, load)

    def test_keys_twice(self):
        d = self.make_dict()
        self.assertEqual({"a", "b"}, set(d.keys()))
        self.assertEqual({"a", "b"}, set(d.keys()))
        self.assertEqual(1, self.loads)

    def test_items_after_getitem_loaded(self):
        d = self.make_dict()
        self.assertEqual(2, d["b"])
        self.assertEqual({("a", 1), ("b", 2)}, set(d.items()))
        self.assertEqual(1, self.loads)

    def test_values_twice(self):
        d = self.make_dict()
        self.assertEqual([1, 2], sorted(d.values()))
        self.assertEqual([1, 2], sorted(d.values()))
        self.assertEqual(1, self.loads)

    def test_get_loads_missing(self):
        d = self.make_dict()
        self.assertEqual(2, d.get("b"))
        self.assertEqual(None, d.get("c"))
        self.assertEqual(1, self.loads)

    def test_get_present_does_not_load(self):
        d = self.make_dict()
        self.assertEqual(1, d.get("a"))
        self.assertEqual(0, self.loads)


PR_URL = "https://api.github.com/repos/owner/repo/pulls/1"
PR = {
    "url": PR_URL,
    "html_url": "https://github.com/owner/repo/pull/1",
    "head": {"sha": "a" * 40},
    "base": {
        "sha": "b" * 40,
        "repo": {"url": "https://api.github.com/repos/owner/repo"},
    },
}


class GetDiffTests(TestCase):
    def test_diff(self):
        diff = b"diff --git a/foo b/foo\n"
        transport = FakeTransport({("GET", PR_URL): FakeResponse(200, diff)})
        gh = GitHub(transport)
        mp = GitHubMergeProposal(gh, PR)
        self.assertEqual(diff, mp.get_diff())
        self.assertEqual(
            "application/vnd.github.diff", transport.requests[0][2]["Accept"]
        )

    def test_too_large(self):
        transport = FakeTransport({("GET", PR_URL): FakeResponse(406)})
        gh = GitHub(transport)
        mp = GitHubMergeProposal(gh, PR)
        self.assertRaises(UnexpectedHttpStatus, mp.get_diff)


class GetDiffRefsTests(TestCase):
    def test_refs(self):
        moved = dict(PR, head={"sha": "c" * 40})
        compare_url = (
            "https://api.github.com/repos/owner/repo/compare/"
            + "b" * 40
            + "..."
            + "c" * 40
            + "?per_page=1"
        )
        transport = FakeTransport(
            {
                ("GET", PR_URL): FakeResponse(200, moved),
                ("GET", compare_url): FakeResponse(
                    200, {"merge_base_commit": {"sha": "d" * 40}}
                ),
            }
        )
        mp = GitHubMergeProposal(GitHub(transport), PR)
        self.assertEqual(
            DiffRefs(
                head_revision=b"git-v1:" + b"c" * 40,
                base_revision=b"git-v1:" + b"d" * 40,
                start_revision=b"git-v1:" + b"b" * 40,
            ),
            mp.get_diff_refs(),
        )
        self.assertEqual(b"git-v1:" + b"c" * 40, mp.get_source_revision())


HEAD_SHA = "a" * 40
NEW_SHA = "b" * 40
HEAD_REVISION = default_mapping.revision_id_foreign_to_bzr(HEAD_SHA.encode("ascii"))
NEW_REVISION = default_mapping.revision_id_foreign_to_bzr(NEW_SHA.encode("ascii"))
GRAPHQL_URL = "https://api.github.com/graphql"
COMMENTS_URL = "https://api.github.com/repos/owner/repo/issues/1/comments"


def make_proposal(responses, *, pr=None, transport_cls=FakeTransport):
    transport = transport_cls(responses)
    if pr is None:
        pr = {
            "url": PR_URL,
            "node_id": "PR_1",
            "head": {"sha": HEAD_SHA},
            "comments_url": COMMENTS_URL,
        }
    return GitHubMergeProposal(GitHub(transport), pr), transport


def graphql_error(message):
    return FakeResponse(
        200,
        {
            "errors": [
                {
                    "type": "UNPROCESSABLE",
                    "path": ["updatePullRequestBranch"],
                    "message": message,
                }
            ]
        },
    )


class RebaseTests(TestCase):
    def test_rebase(self):
        mp, transport = make_proposal(
            {
                ("POST", GRAPHQL_URL): FakeResponse(
                    200,
                    {
                        "data": {
                            "updatePullRequestBranch": {
                                "pullRequest": {"headRefOid": NEW_SHA}
                            }
                        }
                    },
                )
            }
        )
        self.assertTrue(mp.rebase(expected_revision=HEAD_REVISION))
        body = json.loads(transport.requests[0][3])
        self.assertEqual(
            {"pullRequestId": "PR_1", "expectedHeadOid": HEAD_SHA}, body["variables"]
        )

    def test_up_to_date(self):
        mp, _ = make_proposal(
            {
                ("POST", GRAPHQL_URL): graphql_error(
                    "There are no new commits on the base branch."
                )
            }
        )
        self.assertFalse(mp.rebase())

    def test_head_changed(self):
        mp, _ = make_proposal(
            {
                ("POST", GRAPHQL_URL): graphql_error("Head moved"),
                ("GET", PR_URL): FakeResponse(
                    200, {"url": PR_URL, "head": {"sha": NEW_SHA}}
                ),
            }
        )
        e = self.assertRaises(HeadChanged, mp.rebase, expected_revision=HEAD_REVISION)
        self.assertEqual((HEAD_REVISION, NEW_REVISION), (e.expected, e.actual))

    def test_other_error(self):
        mp, _ = make_proposal(
            {
                ("POST", GRAPHQL_URL): graphql_error("Merge conflict"),
                ("GET", PR_URL): FakeResponse(
                    200, {"url": PR_URL, "head": {"sha": HEAD_SHA}}
                ),
            }
        )
        self.assertRaises(GraphqlErrors, mp.rebase, expected_revision=HEAD_REVISION)


def timeline_page(nodes, cursor=None):
    return FakeResponse(
        200,
        {
            "data": {
                "repository": {
                    "pullRequest": {
                        "timelineItems": {
                            "nodes": nodes,
                            "pageInfo": {
                                "hasNextPage": cursor is not None,
                                "endCursor": cursor,
                            },
                        }
                    }
                }
            }
        },
    )


def revid(sha):
    return default_mapping.revision_id_foreign_to_bzr(sha.encode("ascii"))


class IterEventsTests(TestCase):
    def test_events(self):
        user = {"__typename": "User", "login": "alice"}
        bot = {"__typename": "Bot", "login": "ci"}
        transport = FakeTransport(
            {
                ("POST", GRAPHQL_URL): [
                    timeline_page(
                        [
                            {
                                "__typename": "IssueComment",
                                "createdAt": "2026-01-01T10:00:00Z",
                                "author": bot,
                            },
                            {
                                # Committed before it was pushed.
                                "__typename": "PullRequestCommit",
                                "commit": {
                                    "oid": "a" * 40,
                                    "committedDate": "2026-01-01T09:00:00Z",
                                },
                            },
                            {
                                "__typename": "PullRequestReview",
                                "submittedAt": None,
                                "state": "PENDING",
                                "author": user,
                                "commit": None,
                            },
                        ],
                        cursor="c1",
                    ),
                    timeline_page(
                        [
                            {
                                "__typename": "PullRequestReview",
                                "submittedAt": "2026-01-02T10:00:00Z",
                                "state": "CHANGES_REQUESTED",
                                "author": user,
                                "commit": {"oid": "a" * 40},
                            },
                            {
                                "__typename": "HeadRefForcePushedEvent",
                                "createdAt": "2026-01-03T10:00:00Z",
                                "actor": {"__typename": "User", "login": "bob"},
                                "afterCommit": {"oid": "b" * 40},
                            },
                            {
                                "__typename": "IssueComment",
                                "createdAt": "2026-01-03T11:00:00Z",
                                "author": None,
                            },
                            {
                                "__typename": "PullRequestReview",
                                "submittedAt": "2026-01-04T10:00:00Z",
                                "state": "APPROVED",
                                "author": user,
                                "commit": {"oid": "b" * 40},
                            },
                        ]
                    ),
                ],
            }
        )
        mp = GitHubMergeProposal(
            GitHub(transport), {"html_url": "https://github.com/foo/bar/pull/3"}
        )
        self.assertEqual(
            [
                ProposalEvent(
                    kind=ProposalEventKind.PUSH,
                    actor=None,
                    timestamp=datetime(2026, 1, 1, 9, 0, 0),
                    revision=revid("a" * 40),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.COMMENT,
                    actor="ci[bot]",
                    timestamp=datetime(2026, 1, 1, 10, 0, 0),
                    actor_is_bot=True,
                ),
                ProposalEvent(
                    kind=ProposalEventKind.UNAPPROVAL,
                    actor="alice",
                    timestamp=datetime(2026, 1, 2, 10, 0, 0),
                    revision=revid("a" * 40),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.PUSH,
                    actor="bob",
                    timestamp=datetime(2026, 1, 3, 10, 0, 0),
                    revision=revid("b" * 40),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.COMMENT,
                    actor=None,
                    timestamp=datetime(2026, 1, 3, 11, 0, 0),
                ),
                ProposalEvent(
                    kind=ProposalEventKind.APPROVAL,
                    actor="alice",
                    timestamp=datetime(2026, 1, 4, 10, 0, 0),
                    revision=revid("b" * 40),
                ),
            ],
            list(mp.iter_events()),
        )
        self.assertEqual(
            [
                {"owner": "foo", "name": "bar", "number": 3, "cursor": None},
                {"owner": "foo", "name": "bar", "number": 3, "cursor": "c1"},
            ],
            [json.loads(body)["variables"] for (_, _, _, body) in transport.requests],
        )

    def test_not_found(self):
        transport = FakeTransport(
            {
                ("POST", GRAPHQL_URL): FakeResponse(
                    200, {"data": {"repository": None}}
                ),
            }
        )
        mp = GitHubMergeProposal(
            GitHub(transport), {"html_url": "https://github.com/foo/bar/pull/3"}
        )
        self.assertRaises(NoSuchProject, mp.iter_events)

    def test_graphql_errors(self):
        transport = FakeTransport(
            {
                ("POST", GRAPHQL_URL): FakeResponse(
                    200, {"data": None, "errors": [{"message": "boom"}]}
                ),
            }
        )
        mp = GitHubMergeProposal(
            GitHub(transport), {"html_url": "https://github.com/foo/bar/pull/3"}
        )
        self.assertRaises(GraphqlErrors, mp.iter_events)

    def test_dismissed_review_skipped(self):
        user = {"__typename": "User", "login": "alice"}
        transport = FakeTransport(
            {
                ("POST", GRAPHQL_URL): [
                    timeline_page(
                        [
                            {
                                "__typename": "PullRequestReview",
                                "submittedAt": "2026-01-02T10:00:00Z",
                                "state": "DISMISSED",
                                "author": user,
                                "commit": {"oid": "a" * 40},
                            },
                        ]
                    ),
                ],
            }
        )
        mp = GitHubMergeProposal(
            GitHub(transport), {"html_url": "https://github.com/foo/bar/pull/3"}
        )
        self.assertEqual([], mp.iter_events())


ISSUE_URL = "https://api.github.com/repos/foo/bar/issues/1"


class LabelsTests(TestCase):
    def make_proposal(self, responses):
        transport = FakeTransport(responses)
        pr = {"issue_url": ISSUE_URL, "labels": [{"name": "bug"}]}
        return transport, GitHubMergeProposal(GitHub(transport), pr)

    def test_get_labels(self):
        _, mp = self.make_proposal({})
        self.assertEqual(["bug"], mp.get_labels())

    def test_add_label(self):
        transport, mp = self.make_proposal(
            {
                ("POST", ISSUE_URL + "/labels"): FakeResponse(
                    200, [{"name": "bug"}, {"name": "new label"}]
                )
            }
        )
        mp.add_label("new label")
        self.assertEqual(
            [("POST", ISSUE_URL + "/labels", b'{"labels": ["new label"]}')],
            [(m, u, b) for (m, u, h, b) in transport.requests],
        )
        self.assertEqual(["bug", "new label"], mp.get_labels())

    def test_remove_label(self):
        transport, mp = self.make_proposal(
            {("DELETE", ISSUE_URL + "/labels/bug%2Ffix"): FakeResponse(200, [])}
        )
        mp.remove_label("bug/fix")
        self.assertEqual(
            [("DELETE", ISSUE_URL + "/labels/bug%2Ffix", None)],
            [(m, u, b) for (m, u, h, b) in transport.requests],
        )
        self.assertEqual([], mp.get_labels())

    def test_remove_missing_label(self):
        _, mp = self.make_proposal(
            {
                ("DELETE", ISSUE_URL + "/labels/other"): FakeResponse(
                    404, {"message": "Label does not exist"}
                )
            }
        )
        mp.remove_label("other")
        self.assertEqual(["bug"], mp.get_labels())

    def test_add_label_search_result(self):
        # Search results only have a summary of the pull request.
        transport = FakeTransport(
            {("POST", ISSUE_URL + "/labels"): FakeResponse(200, [{"name": "new"}])}
        )
        pr = _LazyDict(
            {"url": "https://api.github.com/repos/foo/bar/pulls/1"},
            lambda: {"issue_url": ISSUE_URL, "labels": [], "title": "Title"},
        )
        mp = GitHubMergeProposal(GitHub(transport), pr)
        mp.add_label("new")
        self.assertEqual(["new"], mp.get_labels())
        self.assertEqual("Title", mp.get_title())


def make_file_proposal(responses):
    transport = FakeTransport(responses)
    pr = {"base": {"repo": {"full_name": "foo/bar"}}}
    return GitHubMergeProposal(GitHub(transport), pr)


class GetFileTextTests(TestCase):
    url = (
        f"https://api.github.com/repos/foo/bar/contents/sub%20dir/README?ref={HEAD_SHA}"
    )

    def test_found(self):
        mp = make_file_proposal({("GET", self.url): FakeResponse(200, b"hi\n")})
        self.assertEqual(b"hi\n", mp.get_file_text("sub dir/README", HEAD_REVISION))
        self.assertEqual(
            [("GET", self.url, "application/vnd.github.raw+json")],
            [(m, u, h["Accept"]) for (m, u, h, b) in mp._gh.transport.requests],
        )

    def test_missing(self):
        mp = make_file_proposal({("GET", self.url): FakeResponse(404)})
        e = self.assertRaises(
            NoSuchFile, mp.get_file_text, "sub dir/README", HEAD_REVISION
        )
        self.assertEqual("sub dir/README", e.path)

    def test_error(self):
        mp = make_file_proposal({("GET", self.url): FakeResponse(500)})
        self.assertRaises(
            UnexpectedHttpStatus, mp.get_file_text, "sub dir/README", HEAD_REVISION
        )


class IterCommentsTests(TestCase):
    def test_comments(self):
        mp, _ = make_proposal(
            {
                ("GET", COMMENTS_URL + "?per_page=100&page=1"): FakeResponse(
                    200,
                    [
                        {
                            "user": {"login": "alice"},
                            "body": "Looks good",
                            "created_at": "2024-01-02T03:04:05Z",
                            "html_url": "https://github.com/owner/repo/pull/1#c1",
                        },
                        {
                            "user": None,
                            "body": "Me too",
                            "created_at": "2024-01-03T03:04:05Z",
                            "html_url": "https://github.com/owner/repo/pull/1#c2",
                        },
                    ],
                ),
                ("GET", COMMENTS_URL + "?per_page=100&page=2"): FakeResponse(200, []),
            }
        )
        self.assertEqual(
            [
                ProposalComment(
                    author="alice",
                    body="Looks good",
                    created_at=datetime(2024, 1, 2, 3, 4, 5),
                    url="https://github.com/owner/repo/pull/1#c1",
                ),
                ProposalComment(
                    author=None,
                    body="Me too",
                    created_at=datetime(2024, 1, 3, 3, 4, 5),
                    url="https://github.com/owner/repo/pull/1#c2",
                ),
            ],
            list(mp.iter_comments()),
        )


class IterReviewsTests(TestCase):
    def test_reviews(self):
        mp, _ = make_proposal(
            {
                ("GET", PR_URL + "/reviews?per_page=100&page=1"): FakeResponse(
                    200,
                    [
                        {
                            "user": {"login": "alice"},
                            "body": "",
                            "state": "APPROVED",
                            "submitted_at": "2024-01-02T03:04:05Z",
                            "commit_id": HEAD_SHA,
                            "html_url": "https://github.com/owner/repo/pull/1#r1",
                        },
                        {
                            "user": {"login": "bob"},
                            "body": "Please fix",
                            "state": "CHANGES_REQUESTED",
                            "submitted_at": "2024-01-03T03:04:05Z",
                            "commit_id": None,
                            "html_url": "https://github.com/owner/repo/pull/1#r2",
                        },
                        {
                            "user": {"login": "carol"},
                            "body": "",
                            "state": "PENDING",
                            "commit_id": HEAD_SHA,
                            "html_url": "https://github.com/owner/repo/pull/1#r3",
                        },
                    ],
                ),
                ("GET", PR_URL + "/reviews?per_page=100&page=2"): FakeResponse(200, []),
            }
        )
        self.assertEqual(
            [
                ProposalReview(
                    author="alice",
                    verdict=ReviewVerdict.APPROVED,
                    body=None,
                    submitted_at=datetime(2024, 1, 2, 3, 4, 5),
                    revision=HEAD_REVISION,
                    url="https://github.com/owner/repo/pull/1#r1",
                ),
                ProposalReview(
                    author="bob",
                    verdict=ReviewVerdict.CHANGES_REQUESTED,
                    body="Please fix",
                    submitted_at=datetime(2024, 1, 3, 3, 4, 5),
                    revision=None,
                    url="https://github.com/owner/repo/pull/1#r2",
                ),
            ],
            list(mp.iter_reviews()),
        )


def graphql_page(path, items, has_next=False, cursor=None, key="nodes"):
    connection = {
        key: items,
        "pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
    }
    for name in reversed(path):
        connection = {name: connection}
    return FakeResponse(200, {"data": connection})


def search_responses(query, pulls):
    url = "https://api.github.com/search/issues?q={}&per_page=100&page={}"
    return {
        ("GET", url.format(urlutils.quote(query), 1)): FakeResponse(
            200, {"items": [{"pull_request": pull} for pull in pulls]}
        ),
        ("GET", url.format(urlutils.quote(query), 2)): FakeResponse(200, {"items": []}),
    }


class ProposalListingTests(TestCase):
    def test_review_requests(self):
        shared = {
            "url": "https://api.github.com/repos/foo/bar/pulls/1",
            "html_url": "https://github.com/foo/bar/pull/1",
        }
        team_only = {
            "url": "https://api.github.com/repos/foo/bar/pulls/2",
            "html_url": "https://github.com/foo/bar/pull/2",
        }
        responses = {}
        responses.update(
            search_responses(
                "is:pr is:open archived:false review-requested:@me", [shared]
            )
        )
        responses.update(
            search_responses(
                "is:pr is:open archived:false team-review-requested:@me",
                [shared, team_only],
            )
        )
        mps = list(GitHub(FakeTransport(responses)).iter_my_review_requests())
        self.assertEqual(
            [
                "https://github.com/foo/bar/pull/1",
                "https://github.com/foo/bar/pull/2",
            ],
            [mp.get_web_url() for mp in mps],
        )

    def test_reviewed(self):
        transport = FakeTransport(
            search_responses(
                "is:pr is:merged archived:false reviewed-by:@me",
                [
                    {
                        "url": "https://api.github.com/repos/foo/bar/pulls/2",
                        "html_url": "https://github.com/foo/bar/pull/2",
                    }
                ],
            )
        )
        [mp] = GitHub(transport).iter_my_reviewed_proposals(status="merged")
        self.assertEqual("https://github.com/foo/bar/pull/2", mp.get_web_url())

    def test_proposals_in_my_projects(self):
        def repo(name, archived=False):
            return {"nameWithOwner": name, "isArchived": archived}

        def pull(name, number):
            return {"number": number, "url": f"https://github.com/{name}/pull/{number}"}

        transport = FakeTransport(
            {
                ("GET", "https://api.github.com/user"): FakeResponse(
                    200, {"login": "jelmer"}
                ),
                ("POST", GRAPHQL_URL): [
                    graphql_page(
                        ["viewer", "repositories"],
                        [
                            repo("jelmer/mine"),
                            repo("jelmer/old", archived=True),
                        ],
                    ),
                    graphql_page(
                        ["viewer", "organizations"], [{"login": "org"}], True, "o1"
                    ),
                    graphql_page(
                        ["organization", "teams"], [{"slug": "core"}, {"slug": "x"}]
                    ),
                    graphql_page(
                        ["organization", "team", "repositories"],
                        [
                            {"permission": "WRITE", "node": repo("org/written")},
                            {"permission": "READ", "node": repo("org/read")},
                            {"permission": "ADMIN", "node": repo("org/excluded")},
                            {"permission": "MAINTAIN", "node": repo("jelmer/mine")},
                        ],
                        key="edges",
                    ),
                    graphql_page(["viewer", "organizations"], [{"login": "other"}]),
                    graphql_page(["organization", "teams"], []),
                    FakeResponse(
                        200,
                        {
                            "data": {
                                "r0": {
                                    "pullRequests": {
                                        "nodes": [pull("jelmer/mine", 1)],
                                        "pageInfo": {
                                            "hasNextPage": False,
                                            "endCursor": None,
                                        },
                                    }
                                },
                                "r1": {
                                    "pullRequests": {
                                        "nodes": [pull("org/written", 2)],
                                        "pageInfo": {
                                            "hasNextPage": True,
                                            "endCursor": "p1",
                                        },
                                    }
                                },
                            }
                        },
                    ),
                    graphql_page(
                        ["repository", "pullRequests"], [pull("org/written", 3)]
                    ),
                ],
            }
        )
        gh = GitHub(transport)
        mps = list(gh.iter_proposals_in_my_projects(exclude=["org/x", "org/excluded"]))
        self.assertEqual(
            [
                "https://github.com/jelmer/mine/pull/1",
                "https://github.com/org/written/pull/2",
                "https://github.com/org/written/pull/3",
            ],
            [mp.get_web_url() for mp in mps],
        )
        self.assertEqual(
            "https://api.github.com/repos/org/written/pulls/3", mps[2]._pr["url"]
        )

    def test_missing_team(self):
        transport = FakeTransport(
            {
                ("GET", "https://api.github.com/user"): FakeResponse(
                    200, {"login": "jelmer"}
                ),
                ("POST", GRAPHQL_URL): [
                    graphql_page(["viewer", "repositories"], []),
                    graphql_page(["viewer", "organizations"], [{"login": "org"}]),
                    graphql_page(["organization", "teams"], [{"slug": "core"}]),
                    FakeResponse(200, {"data": {"organization": {"team": None}}}),
                ],
            }
        )
        gh = GitHub(transport)
        self.assertRaises(KeyError, list, gh.iter_proposals_in_my_projects())


class SequenceTransport(FakeTransport):
    """A FakeTransport answering repeated requests with successive responses."""

    def request(self, method, url, headers=None, body=None, retries=None):
        self.requests.append((method, url, headers, body))
        return self.responses[(method, url)].pop(0)


REVIEW_PR = dict(PR, node_id="PR_1")


def graphql_response(data):
    return FakeResponse(200, {"data": data})


def graphql_variables(request):
    return json.loads(request[3])["variables"]


class PostReviewTests(TestCase):
    def make_proposal(self, responses):
        return make_proposal(responses, pr=REVIEW_PR, transport_cls=SequenceTransport)

    def test_review(self):
        mp, transport = self.make_proposal(
            {
                ("GET", PR_URL): [FakeResponse(200, REVIEW_PR)],
                ("POST", GRAPHQL_URL): [
                    graphql_response(
                        {"addPullRequestReview": {"pullRequestReview": {"id": "R_1"}}}
                    ),
                    graphql_response(
                        {"addPullRequestReviewThreadReply": {"comment": {"id": "C_1"}}}
                    ),
                    graphql_response(
                        {
                            "submitPullRequestReview": {
                                "pullRequestReview": {"url": "https://review"}
                            }
                        }
                    ),
                ],
            }
        )
        url = mp.post_review(
            HEAD_REVISION,
            body="Some remarks",
            comments=[
                InlineComment("foo", 3, DiffSide.NEW, "why?"),
                InlineComment("bar", 5, DiffSide.OLD, "gone?"),
            ],
            replies=[ThreadReply("PRRT_1", "done")],
            outcome=ReviewOutcome.REQUEST_CHANGES,
        )
        self.assertEqual("https://review", url)
        self.assertEqual(
            [
                ("GET", PR_URL),
                ("POST", GRAPHQL_URL),
                ("POST", GRAPHQL_URL),
                ("POST", GRAPHQL_URL),
            ],
            [(m, u) for (m, u, h, b) in transport.requests],
        )
        self.assertEqual(
            {
                "pull": "PR_1",
                "commit": HEAD_SHA,
                "threads": [
                    {"path": "foo", "line": 3, "side": "RIGHT", "body": "why?"},
                    {"path": "bar", "line": 5, "side": "LEFT", "body": "gone?"},
                ],
            },
            graphql_variables(transport.requests[1]),
        )
        self.assertEqual(
            {"review": "R_1", "thread": "PRRT_1", "text": "done"},
            graphql_variables(transport.requests[2]),
        )
        self.assertEqual(
            {"review": "R_1", "event": "REQUEST_CHANGES", "text": "Some remarks"},
            graphql_variables(transport.requests[3]),
        )

    def test_head_changed(self):
        mp, transport = self.make_proposal(
            {
                ("GET", PR_URL): [
                    FakeResponse(200, dict(REVIEW_PR, head={"sha": NEW_SHA}))
                ]
            }
        )
        e = self.assertRaises(
            HeadChanged, mp.post_review, HEAD_REVISION, outcome=ReviewOutcome.APPROVE
        )
        self.assertEqual((HEAD_REVISION, NEW_REVISION), (e.expected, e.actual))
        self.assertEqual(1, len(transport.requests))

    def test_failure_deletes_pending_review(self):
        mp, transport = self.make_proposal(
            {
                ("GET", PR_URL): [FakeResponse(200, REVIEW_PR)],
                ("POST", GRAPHQL_URL): [
                    graphql_response(
                        {"addPullRequestReview": {"pullRequestReview": {"id": "R_1"}}}
                    ),
                    FakeResponse(200, {"errors": [{"message": "Can not approve"}]}),
                    graphql_response(
                        {"deletePullRequestReview": {"clientMutationId": None}}
                    ),
                ],
            }
        )
        self.assertRaises(
            GraphqlErrors, mp.post_review, HEAD_REVISION, outcome=ReviewOutcome.APPROVE
        )
        self.assertEqual(4, len(transport.requests))
        self.assertEqual({"review": "R_1"}, graphql_variables(transport.requests[3]))

    def test_empty(self):
        mp, transport = self.make_proposal({})
        self.assertRaises(ValueError, mp.post_review, HEAD_REVISION)
        self.assertEqual([], transport.requests)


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


def merge_status_response(**pr):
    node = {
        "headRefOid": HEAD_SHA,
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "viewerCanMergeAsAdmin": False,
        "viewerCanEnableAutoMerge": False,
        "autoMergeRequest": None,
        "repository": {"viewerPermission": "WRITE"},
    }
    node.update(pr)
    return {("POST", GRAPHQL_URL): FakeResponse(200, {"data": {"node": node}})}


class GetMergeStatusTests(TestCase):
    def get_status(self, **pr):
        mp, transport = make_proposal(merge_status_response(**pr))
        status = mp.get_merge_status()
        self.assertEqual(
            {"id": "PR_1"}, json.loads(transport.requests[0][3])["variables"]
        )
        return status

    def test_clean(self):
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

    def test_unstable(self):
        self.assertTrue(self.get_status(mergeStateStatus="UNSTABLE").mergeable)

    def test_blocked_as_admin(self):
        status = self.get_status(
            mergeStateStatus="BLOCKED",
            viewerCanMergeAsAdmin=True,
            viewerCanEnableAutoMerge=True,
        )
        self.assertEqual(
            (True, True, None, AutoMergeStatus.AVAILABLE),
            (
                status.mergeable,
                status.as_admin_only,
                status.reason,
                status.auto_merge,
            ),
        )

    def test_blocked(self):
        status = self.get_status(
            mergeStateStatus="BLOCKED", viewerCanEnableAutoMerge=True
        )
        self.assertEqual(
            (False, False, "blocked by branch protection", AutoMergeStatus.AVAILABLE),
            (
                status.mergeable,
                status.as_admin_only,
                status.reason,
                status.auto_merge,
            ),
        )

    def test_no_write_access(self):
        status = self.get_status(repository={"viewerPermission": "READ"})
        self.assertEqual(
            ("no write access to the repository", AutoMergeStatus.UNAVAILABLE),
            (status.reason, status.auto_merge),
        )

    def test_draft(self):
        status = self.get_status(isDraft=True, mergeStateStatus="DRAFT")
        self.assertEqual(
            ("draft", AutoMergeStatus.UNAVAILABLE), (status.reason, status.auto_merge)
        )

    def test_conflicts(self):
        status = self.get_status(mergeable="CONFLICTING", mergeStateStatus="DIRTY")
        self.assertEqual(
            ("conflicts", AutoMergeStatus.UNAVAILABLE),
            (status.reason, status.auto_merge),
        )

    def test_behind(self):
        self.assertEqual(
            "branch is behind its base",
            self.get_status(mergeStateStatus="BEHIND").reason,
        )

    def test_unknown_state(self):
        self.assertEqual(
            "merge state is unknown",
            self.get_status(mergeStateStatus="UNKNOWN").reason,
        )

    def test_unknown_mergeability(self):
        status = self.get_status(
            mergeable="UNKNOWN",
            mergeStateStatus="UNKNOWN",
            viewerCanEnableAutoMerge=True,
        )
        self.assertFalse(status.mergeable)
        self.assertEqual(AutoMergeStatus.UNAVAILABLE, status.auto_merge)

    def test_auto_merge_enabled(self):
        status = self.get_status(
            mergeStateStatus="BLOCKED",
            autoMergeRequest={"enabledAt": "2026-01-01T00:00:00Z"},
        )
        self.assertEqual(AutoMergeStatus.ENABLED, status.auto_merge)

    def test_auto_merge_not_allowed(self):
        status = self.get_status(
            mergeStateStatus="BLOCKED",
            repository={"viewerPermission": "ADMIN"},
        )
        self.assertEqual(AutoMergeStatus.UNAVAILABLE, status.auto_merge)


def request_bodies(transport):
    return [(m, u, json.loads(b) if b else None) for (m, u, h, b) in transport.requests]


def auto_merge_unprocessable():
    return FakeResponse(
        200,
        {
            "errors": [
                {
                    "type": "UNPROCESSABLE",
                    "path": ["enablePullRequestAutoMerge"],
                    "message": "Pull request is in clean status",
                }
            ]
        },
    )


API_URL = "https://api.github.com/"
FORK_PR = {
    "url": PR_URL,
    "node_id": "PR_1",
    "head": {"ref": "topic/fix", "repo": {"full_name": "fork/r"}},
}


class MergeTests(TestCase):
    def test_merge(self):
        mp, transport = make_proposal(
            {("PUT", PR_URL + "/merge"): FakeResponse(200, {"merged": True})}
        )
        mp.merge(commit_message="Merge it")
        self.assertEqual(
            [("PUT", PR_URL + "/merge", {"commit_message": "Merge it"})],
            request_bodies(transport),
        )

    def test_merge_expected_revision(self):
        mp, transport = make_proposal(
            {("PUT", PR_URL + "/merge"): FakeResponse(200, {"merged": True})}
        )
        mp.merge(expected_revision=HEAD_REVISION)
        self.assertEqual(
            [("PUT", PR_URL + "/merge", {"sha": HEAD_SHA})], request_bodies(transport)
        )

    def test_merge_conflict_without_expected_revision(self):
        mp, _ = make_proposal(
            {("PUT", PR_URL + "/merge"): FakeResponse(409, {"message": "Conflict"})}
        )
        error = self.assertRaises(UnexpectedHttpStatus, mp.merge)
        self.assertEqual(409, error.code)

    def test_merge_head_changed(self):
        mp, transport = make_proposal(
            {
                ("PUT", PR_URL + "/merge"): FakeResponse(
                    409, {"message": "Head branch was modified."}
                ),
                ("GET", PR_URL): FakeResponse(
                    200, {"url": PR_URL, "head": {"sha": NEW_SHA}}
                ),
            }
        )
        e = self.assertRaises(HeadChanged, mp.merge, expected_revision=HEAD_REVISION)
        self.assertEqual((HEAD_REVISION, NEW_REVISION), (e.expected, e.actual))
        self.assertEqual(
            [("PUT", PR_URL + "/merge", {"sha": HEAD_SHA}), ("GET", PR_URL, None)],
            request_bodies(transport),
        )

    def test_auto_merge(self):
        mp, transport = make_proposal(
            {("POST", GRAPHQL_URL): FakeResponse(200, {"data": {}})}
        )
        mp.merge(auto=True)
        self.assertEqual(
            {
                "pullRequestId": "PR_1",
                "mergeMethod": None,
                "commitHeadline": None,
                "commitBody": None,
            },
            json.loads(transport.requests[0][3])["variables"],
        )

    def test_auto_merge_rejects_expected_revision(self):
        mp, transport = make_proposal({})
        self.assertRaises(
            AutoMergeUnavailable, mp.merge, auto=True, expected_revision=HEAD_REVISION
        )
        self.assertEqual([], transport.requests)

    def test_auto_merge_unavailable(self):
        mp, _ = make_proposal({("POST", GRAPHQL_URL): auto_merge_unprocessable()})
        self.assertRaises(AutoMergeUnavailable, mp.merge, auto=True)

    def test_squash_and_remove_source_branch(self):
        ref_url = API_URL + "repos/fork/r/git/refs/heads/topic/fix"
        mp, transport = make_proposal(
            {
                ("PUT", PR_URL + "/merge"): FakeResponse(200, {"merged": True}),
                ("DELETE", ref_url): FakeResponse(204),
            },
            pr=FORK_PR,
        )
        mp.merge(commit_message="msg", method="squash", remove_source_branch=True)
        self.assertEqual(
            [
                (
                    "PUT",
                    PR_URL + "/merge",
                    {"merge_method": "squash", "commit_message": "msg"},
                ),
                ("DELETE", ref_url, None),
            ],
            request_bodies(transport),
        )

    def test_remove_source_branch_refused(self):
        ref_url = API_URL + "repos/fork/r/git/refs/heads/topic/fix"
        mp, _ = make_proposal(
            {
                ("PUT", PR_URL + "/merge"): FakeResponse(200, {"merged": True}),
                ("DELETE", ref_url): FakeResponse(
                    422, {"message": "Reference does not exist"}
                ),
            },
            pr=FORK_PR,
        )
        self.assertRaises(ValidationFailed, mp.merge, remove_source_branch=True)

    def test_auto_merge_message_and_method(self):
        mp, transport = make_proposal(
            {("POST", GRAPHQL_URL): FakeResponse(200, {"data": {}})}
        )
        mp.merge(commit_message="Subject\n\nBody\n", auto=True, method="rebase")
        [(_method, _url, body)] = request_bodies(transport)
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

    def test_auto_merge_rejects_remove_source_branch(self):
        mp, transport = make_proposal({})
        self.assertRaises(
            AutoMergeUnavailable, mp.merge, auto=True, remove_source_branch=True
        )
        self.assertEqual([], transport.requests)

    def test_unknown_method(self):
        mp, transport = make_proposal({})
        self.assertRaises(ValueError, mp.merge, method="octopus")
        self.assertEqual([], transport.requests)
