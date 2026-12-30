# Copyright (C) 2006, 2007, 2009-2012, 2016 Canonical Ltd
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


"""Black-box tests for brz help."""

import breezy
from breezy import config, i18n, tests


class TestHelp(tests.TestCaseWithTransport):
    def test_help_basic(self):
        for cmd in ["--help", "help", "-h", "-?"]:
            output = self.run_bzr(cmd)[0]
            line1 = output.split("\n")[0]
            if not line1.startswith("Breezy"):
                self.fail(f"bad output from brz {cmd}:\n{output!r}")
        # see https://launchpad.net/products/bzr/+bug/35940, -h doesn't work

    def test_help_topics(self):
        """Smoketest for 'brz help topics'."""
        out, _err = self.run_bzr("help topics")
        self.assertContainsRe(out, "basic")
        self.assertContainsRe(out, "topics")
        self.assertContainsRe(out, "commands")
        self.assertContainsRe(out, "revisionspec")

    def test_help_cherrypick(self):
        """'brz help cherrypick' explains cherrypicking."""
        out, _err = self.run_bzr("help cherrypick")
        self.assertContainsRe(out, "cherrypick")
        self.assertContainsRe(out, r"-c|-r X\.\.Y")

    def test_help_directory_services(self):
        """'brz help directory-services' lists registered prefixes."""
        out, _err = self.run_bzr("help directory-services")
        self.assertContainsRe(out, r"lp:\s")
        self.assertContainsRe(out, r"co:\s")
        self.assertContainsRe(out, "Directory Services")

    def test_help_revisionspec(self):
        """Smoke test for 'brz help revisionspec'."""
        out, _err = self.run_bzr("help revisionspec")
        self.assertContainsRe(out, "revno:")
        self.assertContainsRe(out, "date:")
        self.assertContainsRe(out, "revid:")
        self.assertContainsRe(out, "last:")
        self.assertContainsRe(out, "before:")
        self.assertContainsRe(out, "ancestor:")
        self.assertContainsRe(out, "branch:")

    def test_help_checkouts(self):
        """Smoke test for 'brz help checkouts'."""
        out, _err = self.run_bzr("help checkouts")
        self.assertContainsRe(out, "checkout")
        self.assertContainsRe(out, "lightweight")

    def test_help_urlspec(self):
        """Smoke test for 'brz help urlspec'."""
        out, _err = self.run_bzr("help urlspec")
        self.assertContainsRe(out, "bzr://")
        self.assertContainsRe(out, "bzr\\+ssh://")
        self.assertContainsRe(out, "file://")
        self.assertContainsRe(out, "http://")
        self.assertContainsRe(out, "https://")
        self.assertContainsRe(out, "sftp://")

    def test_help_urlspec_mentions_bzr_ssh_remote_version(self):
        """Help for urlspec notes the minimum remote end for bzr+ssh://."""
        out, _err = self.run_bzr("help urlspec")
        self.assertContainsRe(out, "bzr\\+ssh://.*remote end")

    def test_help_repositories(self):
        """Smoke test for 'brz help repositories'."""
        out, _err = self.run_bzr("help repositories")
        from breezy.help_topics import help_as_plain_text, topic_registry

        repositories = topic_registry.get("repositories").get_contents()
        expected = help_as_plain_text(repositories)
        self.assertEqual(expected, out)

    def test_help_working_trees(self):
        """Smoke test for 'brz help working-trees'."""
        out, _err = self.run_bzr("help working-trees")
        from breezy.help_topics import help_as_plain_text, topic_registry

        working_trees = topic_registry.get("working-trees").get_contents()
        expected = help_as_plain_text(working_trees)
        self.assertEqual(expected, out)

    def test_help_status_flags(self):
        """Smoke test for 'brz help status-flags'."""
        out, _err = self.run_bzr("help status-flags")
        from breezy.help_topics import help_as_plain_text, topic_registry

        status_flags = topic_registry.get("status-flags").get_contents()
        expected = help_as_plain_text(status_flags)
        self.assertEqual(expected, out)

    def test_help_configuration_paths(self):
        """'brz help configuration' describes current, not legacy, config paths."""
        out, _err = self.run_bzr("help configuration")
        self.assertNotContainsRe(out, r"Documents and Settings")
        self.assertNotContainsRe(out, r"\.bazaar")

    def test_help_diff_mentions_status_for_summary(self):
        """``brz help diff`` points users to ``brz status -r`` for summaries."""
        out, _err = self.run_bzr("help diff")
        self.assertContainsRe(out, r"status -r1\.\.3")

    def test_help_add_points_to_file_ids(self):
        out, _err = self.run_bzr("help add")
        self.assertIn("brz help file-ids", out)

    def test_help_file_ids_explains_file_ids(self):
        out, _err = self.run_bzr("help file-ids")
        self.assertContainsRe(
            out, r"(?s)Bazaar branches.*file id.*internal\s+identifier"
        )
        self.assertContainsRe(out, r"(?s)Git.*do not have file ids")

    def test_help_merge_default_source_precedence(self):
        """``brz help merge`` documents submit-before-parent precedence."""
        out, _err = self.run_bzr("help merge")
        # Collapse whitespace so wrapped text can be matched as one line.
        collapsed = " ".join(out.split())
        self.assertIn("submit location first", collapsed)
        self.assertIn("then the parent location", collapsed)

    def test_help_commands(self):
        dash_help = self.run_bzr("--help commands")[0]
        commands = self.run_bzr("help commands")[0]
        self.run_bzr("help hidden-commands")[0]
        long_help = self.run_bzr("help --long")[0]
        qmark_long = self.run_bzr("? --long")[0]
        qmark_cmds = self.run_bzr("? commands")[0]
        self.assertEqual(dash_help, commands)
        self.assertEqual(dash_help, long_help)
        self.assertEqual(dash_help, qmark_long)
        self.assertEqual(dash_help, qmark_cmds)

    def test_help_long_fresh_process(self):
        # The "commands" topic is registered by breezy.help, which a fresh
        # process has not necessarily imported yet.
        out, _err = self.run_brz_subprocess("help --long")
        self.assertContainsRe(out, b"\ncommit +")

    def test_help_width_zero(self):
        self.overrideEnv("BRZ_COLUMNS", "0")
        self.run_bzr("help commands")

    def test_hidden(self):
        help_commands = self.run_bzr("help commands")[0]
        help_hidden = self.run_bzr("help hidden-commands")[0]

        def extract_cmd_names(help_output):
            # keep only the command names to avoid matching on help text (there
            # is a high risk to fail a test when a plugin get installed
            # otherwise)
            cmds = []
            for line in help_output.split("\n"):
                if line.startswith(" "):
                    continue  # help on more than one line
                cmd = line.split(" ")[0]
                if line:
                    cmds.append(cmd)
            return cmds

        commands = extract_cmd_names(help_commands)
        hidden = extract_cmd_names(help_hidden)
        self.assertIn("commit", commands)
        self.assertNotIn("commit", hidden)
        self.assertIn("rocks", hidden)
        self.assertNotIn("rocks", commands)

    def test_help_detail(self):
        dash_h = self.run_bzr("diff -h")[0]
        help_x = self.run_bzr("help diff")[0]
        self.assertEqual(dash_h, help_x)
        self.assertContainsRe(help_x, "Purpose:")
        self.assertContainsRe(help_x, "Usage:")
        self.assertContainsRe(help_x, "Options:")
        self.assertContainsRe(help_x, "Description:")
        self.assertContainsRe(help_x, "Examples:")
        self.assertContainsRe(help_x, "See also:")
        self.assertContainsRe(help_x, "Aliases:")

    def test_help_usage(self):
        usage = self.run_bzr("diff --usage")[0]
        self.assertContainsRe(usage, "Purpose:")
        self.assertContainsRe(usage, "Usage:")
        self.assertContainsRe(usage, "Options:")
        self.assertNotContainsRe(usage, "Description:")
        self.assertNotContainsRe(usage, "Examples:")
        self.assertContainsRe(usage, "See also:")
        self.assertContainsRe(usage, "Aliases:")

    def test_help_help(self):
        help = self.run_bzr("help help")[0]
        qmark = self.run_bzr("? ?")[0]
        self.assertEqual(help, qmark)
        for line in help.split("\n"):
            if "--long" in line:
                self.assertContainsRe(line, r"Show help on all commands\.")

    def test_help_shows_version(self):
        out = self.run_bzr("help")[0]
        self.assertStartsWith(out, f"Breezy {breezy.__version__} -- a free distributed")

    def test_help_with_aliases(self):
        original = self.run_bzr("help cat")[0]

        config.GlobalConfig.from_string(
            """[ALIASES]
c=cat
cat=cat
""",
            save=True,
        )

        expected = original + "'brz cat' is an alias for 'brz cat'.\n"
        self.assertEqual(expected, self.run_bzr("help cat")[0])

        # For a user alias that is not itself a command name we show the
        # target command's help as well as the "alias for" line, to match
        # the behaviour of builtin aliases (``brz help st`` -> ``status``).
        self.assertEqual(
            original + "'brz c' is an alias for 'brz cat'.\n",
            self.run_bzr("help c")[0],
        )


class TestTranslatedHelp(tests.TestCaseWithTransport):
    """Tests for display of translated help topics."""

    def setUp(self):
        super().setUp()
        i18n.install_zzz()
        self.addCleanup(i18n.install)

    def test_help_command_utf8(self):
        out, _err = self.run_bzr_raw(["help", "push"], encoding="utf-8")
        self.assertContainsRe(out, b"zz\xc3\xa5{{:See also:")

    def test_help_switch_utf8(self):
        out, _err = self.run_bzr_raw(["push", "--help"], encoding="utf-8")
        self.assertContainsRe(out, b"zz\xc3\xa5{{:See also:")

    def test_help_command_ascii(self):
        out, _err = self.run_bzr_raw(["help", "push"], encoding="ascii")
        self.assertContainsRe(out, b"zz\\?{{:See also:")

    def test_help_switch_ascii(self):
        out, _err = self.run_bzr_raw(["push", "--help"], encoding="ascii")
        self.assertContainsRe(out, b"zz\\?{{:See also:")
