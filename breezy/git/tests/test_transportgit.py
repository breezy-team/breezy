# Copyright (C) 2010-2018 Jelmer Vernooij <jelmer@jelmer.uk>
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

"""Tests for bzr-git's object store."""

import io
import os
import sys

from dulwich.objects import Blob
from dulwich.pack import write_pack_objects
from dulwich.tests.test_object_store import PackBasedObjectStoreTests
from dulwich.tests.utils import make_object

from ...errors import LockBroken, LockContention
from ...tests import TestCaseWithTransport, TestNotApplicable
from ...transport.memory import MemoryTransport
from .. import transportgit
from ..transportgit import (
    TransportGitFile,
    TransportObjectStore,
    TransportRefsContainer,
)


class TransportGitFileTests(TestCaseWithTransport):
    def test_local_write_takes_the_lock_file(self):
        transport = self.get_transport()
        f = TransportGitFile(transport, "afile", "wb")
        self.addCleanup(f.abort)
        self.assertTrue(transport.has("afile.lock"))

    def test_write_without_the_lock_file(self):
        transport = self.get_transport()
        f = TransportGitFile(transport, "afile", "wb", lock=False)
        self.addCleanup(f.abort)
        self.assertFalse(transport.has("afile.lock"))

    def test_close_without_the_lock_file(self):
        transport = self.get_transport()
        with TransportGitFile(transport, "afile", "wb", lock=False) as f:
            f.write(b"contents")
        self.assertEqual(b"contents", transport.get_bytes("afile"))

    def test_close_without_the_lock_file_sets_the_mode(self):
        self.addCleanup(os.umask, os.umask(0o022))
        transport = self.get_transport()
        with TransportGitFile(transport, "afile", "wb", mask=0o600, lock=False) as f:
            f.write(b"contents")
        self.assertTransportMode(transport, "afile", 0o600)

    def test_abort_without_the_lock_file(self):
        transport = self.get_transport()
        transport.put_bytes("afile", b"old")
        f = TransportGitFile(transport, "afile", "wb", lock=False)
        f.write(b"new")
        f.abort()
        self.assertEqual(b"old", transport.get_bytes("afile"))


class TransportObjectStoreTests(PackBasedObjectStoreTests, TestCaseWithTransport):  # type: ignore
    def setUp(self):
        TestCaseWithTransport.setUp(self)
        self.store = TransportObjectStore.init(self.get_transport())

    def tearDown(self):
        PackBasedObjectStoreTests.tearDown(self)
        TestCaseWithTransport.tearDown(self)

    def test_prefers_pack_listdir(self):
        self.store.add_object(make_object(Blob, data=b"data"))
        self.assertEqual(0, len(self.store.packs))
        self.store.pack_loose_objects()
        self.assertEqual(1, len(self.store.packs), self.store.packs)
        packname = list(self.store.packs)[0].name()
        self.assertEqual(
            {"pack-{}".format(packname.decode("ascii"))}, set(self.store._pack_names())
        )
        self.store.transport.put_bytes_non_atomic("info/packs", b"P foo-pack.pack\n")
        self.assertEqual(
            {"pack-{}".format(packname.decode("ascii"))}, set(self.store._pack_names())
        )

    def test_remembers_packs(self):
        self.store.add_object(make_object(Blob, data=b"data"))
        self.assertEqual(0, len(self.store.packs))
        self.store.pack_loose_objects()
        self.assertEqual(1, len(self.store.packs))

        # Packing a second object creates a second pack.
        self.store.add_object(make_object(Blob, data=b"more data"))
        self.store.pack_loose_objects()
        self.assertEqual(2, len(self.store.packs))

        # If we reopen the store, it reloads both packs.
        restore = TransportObjectStore(self.get_transport())
        self.assertEqual(2, len(restore.packs))

    def test_add_pack_over_partial_pack(self):
        blob = make_object(Blob, data=b"data")
        self.store.add_objects([(blob, None)])
        [pack] = self.store.packs
        name = pack._basename + ".pack"
        self.get_transport().mkdir("other")
        other = TransportObjectStore.init(self.get_transport("other"))
        # A pack file without its index is what an interrupted fetch leaves.
        other.pack_transport.put_bytes(name, self.store.pack_transport.get_bytes(name))
        other.add_objects([(blob, None)])
        self.assertEqual([pack._basename], [p._basename for p in other.packs])
        self.assertEqual(b"data", other[blob.id].data)

    def _break_index_writing(self):
        def write_pack_index(*args):
            raise MemoryError

        self.overrideAttr(transportgit, "write_pack_index", write_pack_index)

    def test_add_pack_abort_after_move(self):
        self._break_index_writing()
        f, commit, abort = self.store.add_pack()
        blob = make_object(Blob, data=b"data")
        write_pack_objects(f.write, [blob], self.store.object_format)
        self.assertRaises(MemoryError, commit)
        abort()

    def test_add_thin_pack_error_after_move(self):
        self._break_index_writing()
        pack = io.BytesIO()
        blob = make_object(Blob, data=b"data")
        write_pack_objects(pack.write, [blob], self.store.object_format)
        pack.seek(0)
        self.assertRaises(MemoryError, self.store.add_thin_pack, pack.read, pack.read)

    def test_add_thin_pack_reports_indexing_progress(self):
        blobs = [make_object(Blob, data=data) for data in (b"first", b"second")]
        pack = io.BytesIO()
        write_pack_objects(pack.write, blobs, self.store.object_format)
        pack.seek(0)
        messages = []

        self.store.add_thin_pack(pack.read, pack.read, progress=messages.append)

        self.assertEqual(
            [b"generating index: 0/2\r", b"generating index: 1/2\r"],
            [
                message
                for message in messages
                if message.startswith(b"generating index:")
            ],
        )


# FIXME: Unfortunately RefsContainerTests requires on a specific set of refs existing.


class TransportRefContainerTests(TestCaseWithTransport):
    def setUp(self):
        TestCaseWithTransport.setUp(self)
        self._refs = TransportRefsContainer(self.get_transport())

    def test_lock_ref_already_locked(self):
        lock = self._refs.lock_ref(b"refs/heads/master")
        self.addCleanup(lock.unlock)
        e = self.assertRaises(LockContention, self._refs.lock_ref, b"refs/heads/master")
        self.assertEqual("refs/heads/master", e.lock)
        self.assertEqual(
            ": {} already exists".format(
                self.get_transport().local_abspath("refs/heads/master.lock")
            ),
            e.msg,
        )

    def test_lock_ref_already_locked_remote(self):
        refs = TransportRefsContainer(MemoryTransport())
        lock = refs.lock_ref(b"refs/heads/master")
        self.addCleanup(lock.unlock)
        e = self.assertRaises(LockContention, refs.lock_ref, b"refs/heads/master")
        self.assertEqual("refs/heads/master", e.lock)
        self.assertEqual(": refs/heads/master.lock already exists", e.msg)

    def test_packed_refs_missing(self):
        self.assertEqual({}, self._refs.get_packed_refs())

    def test_packed_refs(self):
        self.get_transport().put_bytes_non_atomic(
            "packed-refs",
            b"# pack-refs with: peeled fully-peeled sorted \n"
            b"2001b954f1ec392f84f7cec2f2f96a76ed6ba4ee refs/heads/master",
        )
        self.assertEqual(
            {b"refs/heads/master": b"2001b954f1ec392f84f7cec2f2f96a76ed6ba4ee"},
            self._refs.get_packed_refs(),
        )

    def test_lock_ref(self):
        lock = self._refs.lock_ref(b"refs/heads/master")
        self.assertTrue(self.get_transport().has("refs/heads/master.lock"))
        self.assertRaises(LockContention, self._refs.lock_ref, b"refs/heads/master")
        lock.unlock()
        self.assertFalse(self.get_transport().has("refs/heads/master.lock"))

    def test_unlock_broken_ref_lock(self):
        if sys.platform == "win32":
            raise TestNotApplicable("Windows can't delete an open lock file")
        lock = self._refs.lock_ref(b"refs/heads/master")
        self.get_transport().delete("refs/heads/master.lock")
        self.assertRaises(LockBroken, lock.unlock)
