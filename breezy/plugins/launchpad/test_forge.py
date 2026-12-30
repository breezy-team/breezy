# Copyright (C) 2026 Breezy Developers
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

"""Tests for the Launchpad forge."""

from types import SimpleNamespace

from ...branch import Branch
from ...forge import HeadChanged, UnsupportedForge
from ...tests import TestCase, TestCaseInTempDir
from .forge import Launchpad, LaunchpadMergeProposal


class TestProbeFromHostname(TestCase):
    def test_git(self):
        self.assertIsInstance(
            Launchpad.probe_from_hostname("git.launchpad.net"), Launchpad
        )

    def test_bazaar(self):
        self.assertIsInstance(
            Launchpad.probe_from_hostname("bazaar.launchpad.net"), Launchpad
        )

    def test_code(self):
        self.assertIsInstance(
            Launchpad.probe_from_hostname("code.launchpad.net"), Launchpad
        )

    def test_subdomain(self):
        self.assertIsInstance(
            Launchpad.probe_from_hostname("git.staging.launchpad.net"), Launchpad
        )

    def test_other_host(self):
        self.assertRaises(
            UnsupportedForge, Launchpad.probe_from_hostname, "example.com"
        )

    def test_other_launchpad_host(self):
        self.assertRaises(
            UnsupportedForge, Launchpad.probe_from_hostname, "answers.launchpad.net"
        )

    def test_hostname_is_not_a_pattern(self):
        self.assertRaises(UnsupportedForge, Launchpad.probe_from_hostname, ".*")


class TestMerge(TestCaseInTempDir):
    def setUp(self):
        super().setUp()
        self.source = self.make_branch_and_memory_tree("source")
        with self.source.lock_write():
            self.source.add(["", "file"], kinds=["directory", "file"])
            self.source.put_file_bytes_non_atomic("file", b"base\n")
            self.source.commit("Base")
        self.target = self.make_branch("target")
        self.target.pull(self.source.branch)
        self.target_tip = self.target.create_memorytree().commit("Target change")
        self.reviewed_tip = self.source.commit("Reviewed change")
        self.proposal = LaunchpadMergeProposal(
            SimpleNamespace(
                source_branch=SimpleNamespace(bzr_identity=self.source.branch.base),
                target_branch=SimpleNamespace(bzr_identity=self.target.base),
                commit_message="Merge reviewed change",
            )
        )

    def test_head_changed(self):
        actual = self.source.commit("New source tip")
        error = self.assertRaises(
            HeadChanged, self.proposal.merge, expected_revision=self.reviewed_tip
        )
        self.assertEqual((self.reviewed_tip, actual), (error.expected, error.actual))
        self.assertEqual(self.target_tip, self.target.last_revision())

    def test_merge_pins_revision_after_tip_check(self):
        create_checkout = Branch.create_checkout

        def create_checkout_after_source_advances(branch, **kwargs):
            self.source.commit("New source tip")
            return create_checkout(branch, **kwargs)

        self.overrideAttr(
            Branch, "create_checkout", create_checkout_after_source_advances
        )
        self.proposal.merge(expected_revision=self.reviewed_tip)

        target = Branch.open(self.target.base)
        merged = target.repository.get_revision(target.last_revision())
        self.assertEqual([self.target_tip, self.reviewed_tip], list(merged.parent_ids))

    def test_pinned_merge_rejects_source_branch_deletion(self):
        self.assertRaises(
            NotImplementedError,
            self.proposal.merge,
            remove_source_branch=True,
            expected_revision=self.reviewed_tip,
        )
        target = Branch.open(self.target.base)
        self.assertEqual(self.target_tip, target.last_revision())
