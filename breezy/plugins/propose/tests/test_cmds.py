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
# Foundation, Inc., 59 Temple Place, Suite 330, Boston, MA  02111-1307  USA

"""Tests for the propose plugin commands."""

import os
from io import StringIO

from .... import errors, registry
from .... import forge as _mod_forge
from ....branch import Branch
from ....forge import Forge, MergeProposal
from ....tests import TestCase, TestCaseWithTransport
from ....tests.features import ExecutableFeature
from ..cmds import cmd_forges, cmd_my_merge_proposals, summarize_unmerged


class SummarizeUnmergedTests(TestCaseWithTransport):
    _test_needs_features = [ExecutableFeature("git")]

    def open_remote(self, path):
        url = "git://{}/".format(os.path.abspath(path))
        self.permit_url(url)
        return Branch.open(url)

    def test_remote_git_branches(self):
        kw = {
            "committer": "Joe <joe@example.com>",
            "timestamp": 1700000000,
            "timezone": 0,
        }
        target = self.make_branch_and_tree("target", format="git")
        target.commit("Base", **kw)
        local = target.controldir.sprout("local").open_workingtree()
        local.commit("Fix something", **kw)
        local.branch.controldir.sprout("fork")
        local.commit("Not pushed yet", **kw)
        local.branch.get_config_stack().set("log_format", "line")
        fork = self.open_remote("fork")
        self.assertEqual(
            "2: Joe 2023-11-14 Fix something\n",
            summarize_unmerged(local.branch, fork, self.open_remote("target")),
        )
        # The local repository does not have the target's new tip.
        target.commit("Upstream change", **kw)
        self.assertEqual(
            "", summarize_unmerged(local.branch, fork, self.open_remote("target"))
        )


class SampleForge(Forge):
    base_url = "https://sample.example.com/"

    @classmethod
    def iter_instances(cls):
        return iter([cls()])

    def get_current_user(self):
        return "alice"

    def get_user_url(self, user):
        return None

    def iter_my_proposals(self, status="open", author=None):
        return iter([MergeProposal(self.base_url + "proposal/1")])


class DownForge(SampleForge):
    base_url = "https://down.example.com/"

    def get_current_user(self):
        raise errors.ConnectionError("Connection refused")

    def iter_my_proposals(self, status="open", author=None):
        raise errors.ConnectionError("Connection refused")


class ForgeWalkTests(TestCase):
    def setUp(self):
        super().setUp()
        self.overrideAttr(_mod_forge, "forges", registry.Registry())
        # The registry sorts by name, so the forge that is down comes first.
        _mod_forge.forges.register("a-down", DownForge)
        _mod_forge.forges.register("b-sample", SampleForge)

    def run_command(self, command):
        command.outf = StringIO()
        self.assertEqual(3, command.run())
        return command.outf.getvalue()

    def test_forges(self):
        self.assertEqual(
            "SampleForge at https://sample.example.com/"
            " (https://sample.example.com/) - user: alice\n",
            self.run_command(cmd_forges()),
        )

    def test_my_merge_proposals(self):
        self.assertEqual(
            "https://sample.example.com/proposal/1\n",
            self.run_command(cmd_my_merge_proposals()),
        )
