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

import os

from ....branch import Branch
from ....tests import TestCaseWithTransport
from ....tests.features import ExecutableFeature
from ..cmds import summarize_unmerged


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
