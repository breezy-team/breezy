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
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

"""Support for GitHub."""

from ... import version_info  # noqa: F401
from ...commands import plugin_cmds
from ...hooks import install_lazy_named_hook

plugin_cmds.register_lazy("cmd_github_login", ["gh-login"], __name__ + ".cmds")


def _ssh_authentication_hint(host):
    """Suggest how to set up SSH access to github.com."""
    if host and host.rstrip(".").lower() == "github.com":
        return (
            "Use 'git' as the SSH username and add your SSH public key to "
            "your GitHub account at https://github.com/settings/keys."
        )
    return None


def _install_ssh_hint_hook():
    # The hook landed in dromedary after 0.1.7; installing it eagerly on an
    # older dromedary trips ``test_valid_lazy_hooks``.
    try:
        from dromedary.ssh import hooks as _ssh_hooks  # noqa: F401
    except ImportError:
        return
    install_lazy_named_hook(
        "dromedary.ssh",
        "hooks",
        "authentication_failure_hint",
        _ssh_authentication_hint,
        "GitHub SSH authentication hint",
    )


_install_ssh_hint_hook()


from ...forge import forges

forges.register_lazy("github", __name__ + ".forge", "GitHub")


def test_suite():
    """Load test suite for the GitHub plugin.

    Returns:
        TestSuite: A test suite containing all tests for the GitHub plugin.
    """
    from unittest import TestSuite

    from .tests import test_suite

    result = TestSuite()
    result.addTest(test_suite())
    return result
