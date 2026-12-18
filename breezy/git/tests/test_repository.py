# Copyright (C) 2007 Canonical Ltd
# Copyright (C) 2007-2018 Jelmer Vernooij <jelmer@jelmer.uk>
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

"""Tests for interfacing with a Git Repository."""

import gc
import os
import subprocess
import weakref

import dulwich
from dulwich.repo import Repo as GitRepo

from ... import config, errors, gpg, revision
from ...repository import InterRepository, Repository
from ...tests.features import ExecutableFeature
from .. import dir, repository, tests
from ..mapping import default_mapping
from ..object_store import BazaarObjectStore
from ..push import MissingObjectsIterator


class TestGitRepositoryFeatures(tests.TestCaseInTempDir):
    """Feature tests for GitRepository."""

    def _do_commit(self):
        builder = tests.GitBranchBuilder()
        builder.set_file(b"a", b"text for a\n", False)
        commit_handle = builder.commit(b"Joe Foo <joe@foo.com>", b"message")
        mapping = builder.finish()
        return mapping[commit_handle]

    def test_open_existing(self):
        GitRepo.init(self.test_dir)

        repo = Repository.open(".")
        self.assertIsInstance(repo, repository.GitRepository)

    def test_has_git_repo(self):
        GitRepo.init(self.test_dir)

        repo = Repository.open(".")
        self.assertIsInstance(repo._git, dulwich.repo.BaseRepo)

    def test_has_revision(self):
        GitRepo.init(self.test_dir)
        commit_id = self._do_commit()
        repo = Repository.open(".")
        self.assertFalse(repo.has_revision(b"foobar"))
        revid = default_mapping.revision_id_foreign_to_bzr(commit_id)
        self.assertTrue(repo.has_revision(revid))

    def test_has_revisions(self):
        GitRepo.init(self.test_dir)
        commit_id = self._do_commit()
        repo = Repository.open(".")
        self.assertEqual(set(), repo.has_revisions([b"foobar"]))
        revid = default_mapping.revision_id_foreign_to_bzr(commit_id)
        self.assertEqual({revid}, repo.has_revisions([b"foobar", revid]))

    def test_get_revision(self):
        # GitRepository.get_revision gives a Revision object.

        # Create a git repository with a revision.
        GitRepo.init(self.test_dir)
        commit_id = self._do_commit()

        # Get the corresponding Revision object.
        revid = default_mapping.revision_id_foreign_to_bzr(commit_id)
        repo = Repository.open(".")
        rev = repo.get_revision(revid)
        self.assertIsInstance(rev, revision.Revision)

    def test_get_revision_unknown(self):
        GitRepo.init(self.test_dir)

        repo = Repository.open(".")
        self.assertRaises(errors.NoSuchRevision, repo.get_revision, b"bla")

    def simple_commit(self):
        # Create a git repository with some interesting files in a revision.
        GitRepo.init(self.test_dir)
        builder = tests.GitBranchBuilder()
        builder.set_file(b"data", b"text\n", False)
        builder.set_file(b"executable", b"content", True)
        builder.set_symlink(b"link", b"broken")
        builder.set_file(b"subdir/subfile", b"subdir text\n", False)
        commit_handle = builder.commit(
            b"Joe Foo <joe@foo.com>", b"message", timestamp=1205433193
        )
        mapping = builder.finish()
        return mapping[commit_handle]

    def test_pack(self):
        self.simple_commit()
        repo = Repository.open(".")
        repo.pack()

    def test_unlock_closes(self):
        self.simple_commit()
        repo = Repository.open(".")
        repo.pack()
        with repo.lock_read():
            repo.all_revision_ids()
            self.assertTrue(len(repo._git.object_store._pack_cache) > 0)
        self.assertEqual(len(repo._git.object_store._pack_cache), 0)

    def test_freed_without_cycle_collector(self):
        self.simple_commit()
        repo = Repository.open(".")
        repo.pack()
        repo.all_revision_ids()
        ref = weakref.ref(repo)
        gc.disable()
        self.addCleanup(gc.enable)
        del repo
        self.assertIsNone(ref())

    def test_revision_tree(self):
        commit_id = self.simple_commit()
        revid = default_mapping.revision_id_foreign_to_bzr(commit_id)
        repo = Repository.open(".")
        tree = repo.revision_tree(revid)
        self.assertEqual(tree.get_revision_id(), revid)
        self.assertEqual(b"text\n", tree.get_file_text("data"))


class TestGitRepository(tests.TestCaseWithTransport):
    def _do_commit(self):
        builder = tests.GitBranchBuilder()
        builder.set_file(b"a", b"text for a\n", False)
        commit_handle = builder.commit(b"Joe Foo <joe@foo.com>", b"message")
        mapping = builder.finish()
        return mapping[commit_handle]

    def setUp(self):
        tests.TestCaseWithTransport.setUp(self)
        dulwich.repo.Repo.create(self.test_dir)
        self.git_repo = Repository.open(self.test_dir)

    def test_supports_rich_root(self):
        repo = self.git_repo
        self.assertEqual(repo.supports_rich_root(), True)

    def test_get_signature_text(self):
        self.assertRaises(
            errors.NoSuchRevision,
            self.git_repo.get_signature_text,
            revision.NULL_REVISION,
        )

    def test_has_signature_for_revision_id(self):
        self.assertEqual(
            False, self.git_repo.has_signature_for_revision_id(revision.NULL_REVISION)
        )

    def test_all_revision_ids_none(self):
        self.assertEqual([], self.git_repo.all_revision_ids())

    def test_get_known_graph_ancestry(self):
        cid = self._do_commit()
        revid = default_mapping.revision_id_foreign_to_bzr(cid)
        g = self.git_repo.get_known_graph_ancestry([revid])
        self.assertEqual(frozenset([revid]), g.heads([revid]))
        self.assertEqual(
            [(revid, 0, (1,), True)],
            [
                (n.key, n.merge_depth, n.revno, n.end_of_merge)
                for n in g.merge_sort(revid)
            ],
        )

    def test_all_revision_ids(self):
        commit_id = self._do_commit()
        self.assertEqual(
            [default_mapping.revision_id_foreign_to_bzr(commit_id)],
            self.git_repo.all_revision_ids(),
        )

    def assertIsNullInventory(self, inv):
        self.assertEqual(inv.root, None)
        self.assertEqual(inv.revision_id, revision.NULL_REVISION)
        self.assertEqual(list(inv.iter_entries()), [])

    def test_revision_tree_none(self):
        # GitRepository.revision_tree('null':') returns the null tree.
        repo = self.git_repo
        tree = repo.revision_tree(revision.NULL_REVISION)
        self.assertEqual(tree.get_revision_id(), revision.NULL_REVISION)

    def test_revision_tree_from_tag(self):
        # Revision ids should never contain tag SHAs, only commit SHAs.
        # If one does, revision_tree should raise NoSuchRevision rather
        # than crashing with AttributeError.
        commit_id = self._do_commit()
        repo = self.git_repo
        # Create an annotated tag pointing at the commit
        from dulwich.objects import Tag

        tag = Tag()
        tag.name = b"v1.0"
        tag.tagger = b"Test User <test@example.com>"
        tag.tag_time = 0
        tag.tag_timezone = 0
        tag.message = b"test tag"
        tag.object = (dulwich.objects.Commit, commit_id)
        repo._git.object_store.add_object(tag)
        # Build a bzr revision id from the tag SHA (not the commit SHA)
        tag_revid = default_mapping.revision_id_foreign_to_bzr(tag.id)
        self.assertRaises(AssertionError, repo.revision_tree, tag_revid)

    def test_get_parent_map_null(self):
        self.assertEqual(
            {revision.NULL_REVISION: ()},
            self.git_repo.get_parent_map([revision.NULL_REVISION]),
        )


class SigningGitRepository(tests.TestCaseWithTransport):
    def setUp(self):
        super().setUp()
        self.wt = self.make_branch_and_tree(".", format="git")
        self.overrideAttr(gpg, "GPGStrategy", gpg.LoopbackGPGStrategy)

    def set_git_config(self, path, text):
        with open(path, "a") as f:
            f.write(text)

    def set_global_option(self, name, value):
        stack = config.GlobalStack()
        stack.set(name, value)
        stack.store.save()

    def has_signature(self, revid):
        return self.wt.branch.repository.has_signature_for_revision_id(revid)

    def test_unsigned_commit(self):
        revid = self.wt.commit("base", allow_pointless=True)
        self.assertFalse(self.has_signature(revid))

    def test_signed_commit(self):
        conf = config.MemoryStack(b"""
create_signatures=always
""")
        revid = self.wt.commit(config=conf, message="base", allow_pointless=True)
        self.assertStartsWith(
            self.wt.branch.repository.get_signature_text(revid),
            b"-----BEGIN PSEUDO-SIGNED CONTENT-----\n",
        )

    def test_commit_gpgsign(self):
        self.set_git_config(".git/config", "[commit]\n  gpgsign = true\n")
        revid = self.wt.commit("base", allow_pointless=True)
        self.assertTrue(self.has_signature(revid))

    def test_global_gitconfig(self):
        self.set_git_config(
            os.path.expanduser("~/.gitconfig"),
            """\
[commit]
  gpgsign = true
[user]
  signingkey = D729A457
""",
        )
        revid = self.wt.commit("base", allow_pointless=True)
        self.assertTrue(self.has_signature(revid))
        self.assertEqual(
            "D729A457", self.wt.branch.get_config_stack().get("gpg_signing_key")
        )

    def test_commit_gpgsign_false(self):
        self.set_global_option("create_signatures", "always")
        self.set_git_config(".git/config", "[commit]\n  gpgsign = false\n")
        revid = self.wt.commit("base", allow_pointless=True)
        self.assertFalse(self.has_signature(revid))

    def test_breezy_config_overrides_global_gitconfig(self):
        self.set_git_config(
            os.path.expanduser("~/.gitconfig"), "[commit]\n  gpgsign = true\n"
        )
        self.set_global_option("create_signatures", "never")
        revid = self.wt.commit("base", allow_pointless=True)
        self.assertFalse(self.has_signature(revid))

    def test_unsupported_format(self):
        self.set_git_config(
            ".git/config", "[commit]\n  gpgsign = true\n[gpg]\n  format = foo\n"
        )
        self.assertRaises(
            gpg.SigningFailed, self.wt.commit, "base", allow_pointless=True
        )

    def test_unsupported_format_when_possible(self):
        conf = config.MemoryStack(b"""
create_signatures=when-possible
git.signature_format=foo
""")
        revid = self.wt.commit(config=conf, message="base", allow_pointless=True)
        self.assertFalse(self.has_signature(revid))


class SshSigningGitRepository(tests.TestCaseWithTransport):
    _test_needs_features = [ExecutableFeature("ssh-keygen")]

    def setUp(self):
        super().setUp()
        self.wt = self.make_branch_and_tree("tree", format="git")
        self.key = os.path.abspath("key")
        subprocess.check_call(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", self.key]  # noqa: S607
        )
        self.set_git_config(
            f"""\
[commit]
  gpgsign = true
[user]
  signingkey = {self.key}
[gpg]
  format = ssh
"""
        )

    def set_git_config(self, text):
        with open("tree/.git/config", "a") as f:
            f.write(text)

    def allow_signers(self, pubkey_path):
        with open(pubkey_path) as f:
            pubkey = f.read()
        with open("allowed_signers", "w") as f:
            f.write(f"* {pubkey}")
        self.set_git_config(
            f'[gpg "ssh"]\n  allowedSignersFile = {os.path.abspath("allowed_signers")}\n'
        )

    def verify(self, revid):
        return self.wt.branch.repository.verify_revision_signature(
            revid, gpg.GPGStrategy(self.wt.branch.get_config_stack())
        )

    def test_signed_commit(self):
        revid = self.wt.commit("base", allow_pointless=True)
        self.assertStartsWith(
            self.wt.branch.repository.get_signature_text(revid),
            b"-----BEGIN SSH SIGNATURE-----\n",
        )

    def test_verify(self):
        revid = self.wt.commit("base", allow_pointless=True)
        self.allow_signers(self.key + ".pub")
        self.assertEqual((gpg.SIGNATURE_VALID, None), self.verify(revid))

    def test_verify_no_allowed_signers(self):
        revid = self.wt.commit("base", allow_pointless=True)
        self.assertEqual(gpg.SIGNATURE_KEY_MISSING, self.verify(revid)[0])

    def test_verify_other_key(self):
        revid = self.wt.commit("base", allow_pointless=True)
        subprocess.check_call(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "other"]  # noqa: S607
        )
        self.allow_signers("other.pub")
        self.assertNotEqual(gpg.SIGNATURE_VALID, self.verify(revid)[0])


class RevpropsRepository(tests.TestCaseWithTransport):
    def test_author(self):
        wt = self.make_branch_and_tree(".", format="git")
        revid = wt.commit(
            "base",
            allow_pointless=True,
            revprops={"author": "Joe Example <joe@example.com>"},
        )
        wt.branch.repository.get_revision(revid)
        r = dulwich.repo.Repo(".")
        self.assertEqual(b"Joe Example <joe@example.com>", r[r.head()].author)

    def test_authors_single_author(self):
        wt = self.make_branch_and_tree(".", format="git")
        revid = wt.commit(
            "base",
            allow_pointless=True,
            revprops={"authors": "Joe Example <joe@example.com>"},
        )
        wt.branch.repository.get_revision(revid)
        r = dulwich.repo.Repo(".")
        self.assertEqual(b"Joe Example <joe@example.com>", r[r.head()].author)

    def test_multiple_authors(self):
        wt = self.make_branch_and_tree(".", format="git")
        self.assertRaises(
            Exception,
            wt.commit,
            "base",
            allow_pointless=True,
            revprops={
                "authors": "Joe Example <joe@example.com>\n"
                "Jane Doe <jane@example.com\n>"
            },
        )

    def test_bugs(self):
        wt = self.make_branch_and_tree(".", format="git")
        revid = wt.commit(
            "base",
            allow_pointless=True,
            revprops={"bugs": "https://github.com/jelmer/dulwich/issues/123 fixed\n"},
        )
        wt.branch.repository.get_revision(revid)
        r = dulwich.repo.Repo(".")
        self.assertEqual(
            b"base\n\nFixes: https://github.com/jelmer/dulwich/issues/123\n",
            r[r.head()].message,
        )

    def test_authors(self):
        wt = self.make_branch_and_tree(".", format="git")
        revid = wt.commit(
            "base",
            allow_pointless=True,
            revprops={
                "authors": (
                    "Jelmer Vernooij <jelmer@example.com>\n"
                    "Martin Packman <bz2@example.com>\n"
                ),
            },
        )
        wt.branch.repository.get_revision(revid)
        r = dulwich.repo.Repo(".")
        self.assertEqual(r[r.head()].author, b"Jelmer Vernooij <jelmer@example.com>")
        self.assertEqual(
            b"base\n\nCo-authored-by: Martin Packman <bz2@example.com>\n",
            r[r.head()].message,
        )


class GitRepositoryFormat(tests.TestCase):
    def setUp(self):
        super().setUp()
        self.format = repository.GitRepositoryFormat()

    def test_get_format_description(self):
        self.assertEqual("Git Repository", self.format.get_format_description())


class RevisionGistImportTests(tests.TestCaseWithTransport):
    def setUp(self):
        tests.TestCaseWithTransport.setUp(self)
        self.git_path = os.path.join(self.test_dir, "git")
        os.mkdir(self.git_path)
        dulwich.repo.Repo.create(self.git_path)
        self.git_repo = Repository.open(self.git_path)
        self.bzr_tree = self.make_branch_and_tree("bzr")

    def get_inter(self):
        return InterRepository.get(self.bzr_tree.branch.repository, self.git_repo)

    def object_iter(self):
        store = BazaarObjectStore(self.bzr_tree.branch.repository, default_mapping)
        store_iterator = MissingObjectsIterator(store, self.bzr_tree.branch.repository)
        return store, store_iterator

    def import_rev(self, revid, parent_lookup=None):
        store, store_iter = self.object_iter()
        store._cache.idmap.start_write_group()
        try:
            return store_iter.import_revision(revid, lossy=True)
        except:
            store._cache.idmap.abort_write_group()
            raise
        else:
            store._cache.idmap.commit_write_group()

    def test_pointless(self):
        revid = self.bzr_tree.commit(
            "pointless",
            timestamp=1205433193,
            timezone=0,
            committer="Jelmer Vernooij <jelmer@samba.org>",
        )
        self.assertEqual(
            b"2caa8094a5b794961cd9bf582e3e2bb090db0b14", self.import_rev(revid)
        )
        self.assertEqual(
            b"2caa8094a5b794961cd9bf582e3e2bb090db0b14", self.import_rev(revid)
        )


class ForeignTestsRepositoryFactory:
    def make_repository(self, transport):
        return (
            dir.LocalGitControlDirFormat()
            .initialize_on_transport(transport)
            .open_repository()
        )
