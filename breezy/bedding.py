# Copyright (C) 2005-2014, 2016 Canonical Ltd
# Copyright (C) 2019 Breezy developers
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

"""Functions for deriving user configuration from system environment."""

from . import _cmd_rs, trace

ensure_config_dir_exists = _cmd_rs.ensure_config_dir_exists
bazaar_config_dir = _cmd_rs.bazaar_config_dir
config_path = _cmd_rs.config_path
locations_config_path = _cmd_rs.locations_config_path
authentication_config_path = _cmd_rs.authentication_config_path
user_ignore_config_path = _cmd_rs.user_ignore_config_path
crash_dir = _cmd_rs.crash_dir
cache_dir = _cmd_rs.cache_dir
_get_default_mail_domain = _cmd_rs.get_default_mail_domain
default_email = _cmd_rs.default_email
_auto_user_id = _cmd_rs.auto_user_id


_bazaar_fallback_warned = False


def _config_dir():
    """Return per-user configuration directory as (path, kind).

    If the breezy config directory doesn't exist but the bazaar one does,
    warn once per process so the user is aware they are still using the
    legacy location.
    """
    path, kind = _cmd_rs._config_dir()
    if kind == "bazaar":
        _warn_bazaar_fallback(path, _cmd_rs._breezy_config_dir())
    return (path, kind)


def _warn_bazaar_fallback(bazaar_dir, breezy_dir):
    """Warn once per process when falling back to a legacy Bazaar config dir."""
    global _bazaar_fallback_warned
    if _bazaar_fallback_warned:
        return
    _bazaar_fallback_warned = True
    trace.warning(
        "Using legacy Bazaar configuration in %s. "
        "Consider moving it to %s (and renaming bazaar.conf to breezy.conf).",
        bazaar_dir,
        breezy_dir,
    )


def config_dir():
    """Return per-user configuration directory as unicode string."""
    return _config_dir()[0]
