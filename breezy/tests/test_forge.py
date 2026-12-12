# Copyright (C) 2019 Breezy Developers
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

import os

from .. import errors, registry, tests, urlutils
from .. import forge as _mod_forge
from ..forge import (
    Forge,
    InlineComment,
    MergeProposal,
    ReviewOutcome,
    ThreadReply,
    UnsupportedForge,
    api_base_url,
    check_review,
    determine_title,
    get_forge,
    get_proposal_by_url,
    iter_forge_instances,
    under_path_prefix,
)


class SampleMergeProposal(MergeProposal):
    """Sample merge proposal."""


class SampleForge(Forge):
    _locations: list[str] = []

    @classmethod
    def _add_location(cls, url):
        cls._locations.append(url)

    @classmethod
    def probe_from_url(cls, url, possible_transports=None):
        for b in cls._locations:
            if url.startswith(b):
                return cls()
        raise UnsupportedForge(url)

    def hosts(self, branch):
        return any(branch.user_url.startswith(b) for b in self._locations)

    @classmethod
    def iter_instances(cls):
        return iter([cls()])

    def get_proposal_by_url(self, url):
        for b in self._locations:
            if url.startswith(b):
                return MergeProposal()
        raise UnsupportedForge(url)


class SampleForgeTestCase(tests.TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self._old_forges = _mod_forge.forges
        _mod_forge.forges = registry.Registry()
        self.forge = SampleForge()
        os.mkdir("hosted")
        SampleForge._add_location(
            urlutils.local_path_to_url(os.path.join(self.test_dir, "hosted"))
        )
        _mod_forge.forges.register("sample", self.forge)

    def tearDown(self):
        super().tearDown()
        _mod_forge.forges = self._old_forges
        SampleForge._locations = []


class TestGetForgeTests(SampleForgeTestCase):
    def test_get_forge(self):
        tree = self.make_branch_and_tree("hosted/branch")
        self.assertIs(self.forge, get_forge(tree.branch, [self.forge]))
        self.assertIsInstance(get_forge(tree.branch), SampleForge)

        tree = self.make_branch_and_tree("blah")
        self.assertRaises(UnsupportedForge, get_forge, tree.branch)


class TestGetProposal(SampleForgeTestCase):
    def test_get_proposal_by_url(self):
        self.assertRaises(UnsupportedForge, get_proposal_by_url, "blah")

        url = urlutils.local_path_to_url(
            os.path.join(self.test_dir, "hosted", "proposal")
        )
        self.assertIsInstance(get_proposal_by_url(url), MergeProposal)


class DetermineTitleTests(tests.TestCase):
    def test_determine_title(self):
        self.assertEqual(
            "Make some change",
            determine_title(
                """\
Make some change.

And here are some more details.
"""
            ),
        )
        self.assertEqual(
            "Make some change",
            determine_title(
                """\
Make some change. And another one.

With details.
"""
            ),
        )
        self.assertEqual(
            "Release version 5.1",
            determine_title(
                """\
Release version 5.1

And here are some more details.
"""
            ),
        )
        self.assertEqual(
            "Release version 5.1",
            determine_title(
                """\

Release version 5.1

And here are some more details.
"""
            ),
        )


class MissingDependencyForge(Forge):
    """Forge that reports its dependency is not installed."""

    @classmethod
    def iter_instances(cls):
        raise errors.DependencyNotPresent("somelib", "not installed")


class OtherErrorForge(Forge):
    """Forge that raises an error of another kind while listing its instances."""

    @classmethod
    def iter_instances(cls):
        raise errors.BzrError("not a missing dependency")


class IterForgeInstancesTests(tests.TestCase):
    """A forge with a missing dependency must not hide the ones after it."""

    def make_registry(self, first):
        forge_registry = registry.Registry()
        forge_registry.register("a", first)
        forge_registry.register("b", SampleForge)
        return forge_registry

    def test_skips_forge_with_missing_dependency(self):
        instances = iter_forge_instances(
            forge_registry=self.make_registry(MissingDependencyForge)
        )
        self.assertEqual([SampleForge], [type(i) for i in instances])
        self.assertContainsRe(self.get_log(), "skipping forge .*not installed")

    def test_does_not_hide_other_errors(self):
        instances = iter_forge_instances(
            forge_registry=self.make_registry(OtherErrorForge)
        )
        self.assertRaises(errors.BzrError, list, instances)


class UnderPathPrefixTests(tests.TestCase):
    def test_match(self):
        self.assertTrue(under_path_prefix("org", ["org"]))
        self.assertTrue(under_path_prefix("org/repo", ["other", "org"]))
        self.assertTrue(under_path_prefix("org/repo", ["org/"]))
        self.assertTrue(under_path_prefix("org/repo", ["org/repo"]))

    def test_no_match(self):
        self.assertFalse(under_path_prefix("org", []))
        self.assertFalse(under_path_prefix("organisation/repo", ["org"]))
        self.assertFalse(under_path_prefix("org", ["org/repo"]))


class CheckReviewTests(tests.TestCase):
    def test_empty_comment(self):
        self.assertRaises(ValueError, check_review, None, (), (), ReviewOutcome.COMMENT)

    def test_empty_request_changes(self):
        self.assertRaises(
            ValueError, check_review, "", (), (), ReviewOutcome.REQUEST_CHANGES
        )

    def test_empty_approve(self):
        check_review(None, (), (), ReviewOutcome.APPROVE)

    def test_body(self):
        check_review("Looks good", (), (), ReviewOutcome.COMMENT)

    def test_comment(self):
        comment = InlineComment("foo", 1, _mod_forge.DiffSide.NEW, "why?")
        check_review(None, [comment], (), ReviewOutcome.REQUEST_CHANGES)

    def test_reply(self):
        check_review(None, (), [ThreadReply("t1", "done")], ReviewOutcome.COMMENT)


class ApiBaseUrlTests(tests.TestCase):
    def test_api_base_url(self):
        self.assertEqual(
            "http://forge.example.com:3000/",
            api_base_url("http://forge.example.com:3000/jelmer/example"),
        )
