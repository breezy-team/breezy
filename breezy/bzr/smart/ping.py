# Copyright (C) 2008-2012 Canonical Ltd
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

"""Ping plugin for brz."""

from breezy.transport import get_transport

from ... import errors
from ...commands import Command
from ...i18n import gettext
from . import transport as _smart_transport


def _smart_client_for(location):
    from breezy.bzr.smart.client import _SmartClient

    transport = get_transport(location)
    try:
        medium = _smart_transport.get_smart_medium(transport)
    except _smart_transport.NoSmartMedium as e:
        raise errors.CommandError(str(e)) from e
    return _SmartClient(medium)


class cmd_ping(Command):
    """Pings a Bazaar smart server.

    This command sends a 'hello' request to the given location using the brz
    smart protocol, and reports the response.
    """

    takes_args = ["location"]

    def run(self, location):
        """Execute the ping command to test connection to a smart server.

        Args:
            location: The URL or path to the Bazaar smart server to ping.

        Raises:
            CommandError: If the location does not support the smart protocol.
        """
        client = _smart_client_for(location)
        # Use call_expecting_body (even though we don't expect a body) so that
        # we can see the response headers (if any) via the handler object.
        response, handler = client.call_expecting_body(b"hello")
        handler.cancel_read_body()
        self.outf.write(f"Response: {response!r}\n")
        if getattr(handler, "headers", None) is not None:
            headers = {
                k.decode("utf-8"): v.decode("utf-8")
                for (k, v) in handler.headers.items()
            }
            self.outf.write(f"Headers: {headers!r}\n")


class cmd_server_version(Command):
    """Show the version reported by a Bazaar smart server.

    This reports the smart protocol version and, when the server
    supplies it, the remote ``breezy`` version.
    """

    takes_args = ["location"]

    def run(self, location):
        """Execute the server-version command.

        Args:
            location: The URL or path to the Bazaar smart server.
        """
        info = _smart_client_for(location).hello()
        if info.protocol_version is not None:
            self.outf.write(
                gettext("Smart protocol version: %s\n") % info.protocol_version
            )
        else:
            self.outf.write(gettext("Server did not report a protocol version.\n"))
        if info.software_version is not None:
            self.outf.write(
                gettext("Server software version: %s\n") % info.software_version
            )
        else:
            self.outf.write(gettext("Server did not report a software version.\n"))
