# Copyright (C) 2007-2011 Canonical Ltd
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

"""Directory lookup that uses Launchpad."""

from urllib.parse import urlsplit

from ... import debug, trace, transport
from ...urlutils import InvalidURL, join, split
from .account import get_lp_login
from .uris import LPNET_SERVICE_ROOT

# As breezy.transport.remote may not be loaded yet, make sure bzr+ssh
# is counted as a netloc protocol.
transport.register_urlparse_netloc_protocol("bzr+ssh")
transport.register_urlparse_netloc_protocol("lp")


def _requires_launchpad_login(scheme, netloc, path, query, fragment):
    """Does the URL require a Launchpad login in order to be reached?

    The URL is specified by its parsed components, as returned from
    urlsplit.
    """
    return scheme in ("bzr+ssh", "sftp", "git+ssh") and (
        netloc.endswith("launchpad.net") or netloc.endswith("launchpad.test")
    )


def _expand_user(path, url, lp_login):
    if path.startswith("~/"):
        if lp_login is None:
            raise InvalidURL(
                path=url,
                extra='Cannot resolve "~" to your username.'
                ' See "brz help launchpad-login"',
            )
        path = "~" + lp_login + path[1:]
    return path


def _resolve_via_api(path, url, api_base_url=LPNET_SERVICE_ROOT):
    from .lp_api import connect_launchpad

    lp = connect_launchpad(api_base_url, version="devel")
    original_path = path
    subpaths = []
    git_repo = None
    while path:
        git_repo = lp.git_repositories.getByPath(path=path)
        if git_repo:
            break
        path, subpath = split(path)
        subpaths.insert(0, subpath)
    if git_repo:
        return {
            "urls": [
                join(git_repo.git_ssh_url, *subpaths),
                join(git_repo.git_https_url, *subpaths),
            ]
        }
    else:
        raise InvalidURL(
            path=url,
            extra=(
                "no Launchpad git repository found at '{}'; "
                "check the project name or use the full "
                "lp:~owner/project/branch form".format(original_path)
            ),
        )


def _resolve(url, _lp_login=None, *, purpose=None):
    """Resolve the base URL for this transport."""
    scheme, netloc, path, query, fragment = urlsplit(url)
    if scheme == "lp" and netloc:
        raise InvalidURL(
            path=url,
            extra=('use "lp:project" (one colon, no slashes), not "lp://project"'),
        )
    if _lp_login is None:
        _lp_login = get_lp_login()
    path = path.strip("/")
    if not path:
        raise InvalidURL(path=url, extra="no Launchpad path given")
    path = _expand_user(path, url, _lp_login)
    result = _resolve_via_api(path, url)

    if debug.debug_flag_enabled("launchpad"):
        trace.mutter("resolve_lp_path(%r) == %r", url, result)

    skipped_login_required = False
    for candidate in result["urls"]:
        scheme, netloc, path, query, fragment = urlsplit(candidate)
        if _requires_launchpad_login(scheme, netloc, path, query, fragment):
            # Only accept launchpad.net bzr+ssh URLs if we know
            # the user's Launchpad login:
            if _lp_login is not None:
                return candidate
            skipped_login_required = True
            continue
        if skipped_login_required and purpose == "write":
            continue
        if purpose is None:
            # An HTTP(S) Git URL provides anonymous access. If the repository
            # is private, the user may need to configure a login to use SSH.
            if scheme in ("http", "https") and _lp_login is None:
                trace.note(
                    "Using anonymous HTTP(S) access to Launchpad. If you get a "
                    '"Not a branch" error for a private repository, try '
                    '"brz launchpad-login YOUR_ID" to use SSH.'
                )
            elif skipped_login_required:
                trace.note(
                    f'Using read-only {scheme} access; set a Launchpad ID with "brz launchpad-login" to push.'
                )
        return candidate
    if skipped_login_required and purpose == "write":
        raise InvalidURL(
            path=url,
            extra='Set a Launchpad ID with "brz launchpad-login" to push.',
        )
    # If all returned URLs needed a login, be explicit so the user knows
    # the fix is ``brz launchpad-login`` rather than some transport
    # misconfiguration.
    if skipped_login_required:
        raise InvalidURL(
            path=url,
            extra=(
                "all URLs for this Launchpad resource require a login; "
                'run "brz launchpad-login" to set your Launchpad ID'
            ),
        )
    raise InvalidURL(path=url, extra="no supported schemes")


class LaunchpadDirectory:
    """Directory service for looking up Launchpad URLs."""

    def look_up(self, name, url, purpose=None):
        """See DirectoryService.look_up."""
        return _resolve(url, purpose=purpose)


def get_test_permutations():
    """Get the permutations for testing this module.

    Since this transport doesn't do anything once opened, it's not subjected
    to the usual transport tests.

    Returns:
        An empty list since no test permutations are needed.
    """
    return []
