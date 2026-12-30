# Copyright (C) 2018-2019 Breezy Developers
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

"""Helper functions for proposing merges."""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from . import errors, hooks, registry, trace, urlutils


class AutoMergeUnavailable(errors.BzrError):
    """Exception raised when auto-merge cannot be enabled."""

    _fmt = "Unable to enable auto-merge: %(msg)s"

    def __init__(self, msg):
        """Initialize the exception.

        Args:
            msg: Error message explaining why auto-merge is unavailable.
        """
        errors.BzrError.__init__(self)
        self.msg = msg


class NoSuchProject(errors.BzrError):
    """Exception raised when a project does not exist."""

    _fmt = "Project does not exist: %(project)s."

    def __init__(self, project):
        """Initialize the exception.

        Args:
            project: Name of the project that doesn't exist.
        """
        errors.BzrError.__init__(self)
        self.project = project


class MergeProposalExists(errors.BzrError):
    """Exception raised when a merge proposal already exists."""

    _fmt = "A merge proposal already exists: %(url)s."

    def __init__(self, url, existing_proposal=None):
        """Initialize the exception.

        Args:
            url: URL of the existing merge proposal.
            existing_proposal: Optional existing proposal object.
        """
        errors.BzrError.__init__(self)
        self.url = url
        self.existing_proposal = existing_proposal


class UnsupportedForge(errors.BzrError):
    """Exception raised when no supported forge is found for a branch."""

    _fmt = "No supported forge for %(branch)s."

    def __init__(self, branch):
        """Initialize the exception.

        Args:
            branch: The branch for which no forge support was found.
        """
        errors.BzrError.__init__(self)
        self.branch = branch


class ReopenFailed(errors.BzrError):
    """Exception raised when reopening a merge proposal fails."""

    _fmt = "Reopening the merge proposal failed: %(error)s."


class TitleUnsupported(errors.BzrError):
    """Exception raised when a merge proposal doesn't support titles."""

    _fmt = "The merge proposal %(mp)s does not support a title."


class AutoMergeUnsupported(errors.BzrError):
    """Exception raised when a merge proposal doesn't support auto-merge."""

    _fmt = "The merge proposal %(mp)s does not support automerge."


class MergeRequestsDisabled(errors.BzrError):
    """The project does not accept merge requests."""

    _fmt = "Merge requests on project %(project)s are disabled."

    def __init__(self, project):
        """Initialize with the name of the project."""
        errors.BzrError.__init__(self)
        self.project = project


class ProposeMergeHooks(hooks.Hooks):
    """Hooks for proposing a merge on Launchpad."""

    def __init__(self):
        """Initialize the propose merge hooks."""
        hooks.Hooks.__init__(self, __name__, "MergeProposalBuilder.hooks")
        self.add_hook(
            "get_prerequisite",
            "Return the prerequisite branch for proposing as merge.",
            (3, 0),
        )
        self.add_hook(
            "merge_proposal_body",
            "Return an initial body for the merge proposal message.",
            (3, 0),
        )


class LabelsUnsupported(errors.BzrError):
    """Labels not supported by this forge."""

    _fmt = "Labels are not supported by %(forge)r."

    def __init__(self, forge):
        """Initialize the exception.

        Args:
            forge: The forge that doesn't support labels.
        """
        errors.BzrError.__init__(self)
        self.forge = forge


class PrerequisiteBranchUnsupported(errors.BzrError):
    """Prerequisite branch not supported by this forge."""

    def __init__(self, forge):
        """Initialize the exception.

        Args:
            forge: The forge that doesn't support labels.
        """
        errors.BzrError.__init__(self)
        self.forge = forge


class ForgeLoginRequired(errors.BzrError):
    """Action requires forge login credentials."""

    _fmt = "Action requires credentials for hosting site %(forge)r."

    def __init__(self, forge):
        """Initialize the exception.

        Args:
            forge: The forge that doesn't support labels.
        """
        errors.BzrError.__init__(self)
        self.forge = forge


class SourceNotDerivedFromTarget(errors.BzrError):
    """Source branch is not derived from target branch."""

    _fmt = "Source %(source_branch)r not derived from target %(target_branch)r."

    def __init__(self, source_branch, target_branch):
        """Initialize the exception.

        Args:
            source_branch: The source branch that is not derived from target.
            target_branch: The target branch.
        """
        errors.BzrError.__init__(
            self, source_branch=source_branch, target_branch=target_branch
        )


MERGE_METHOD_MERGE = "merge"
MERGE_METHOD_REBASE = "rebase"
MERGE_METHOD_SQUASH = "squash"

MERGE_METHODS = [MERGE_METHOD_MERGE, MERGE_METHOD_REBASE, MERGE_METHOD_SQUASH]


@dataclass(frozen=True)
class DiffRefs:
    """The revisions a merge proposal's diff was made from.

    Attributes:
        head_revision: Head of the source branch.
        base_revision: Merge base of the source and target branches, if known.
        start_revision: Head of the target branch when the diff was made, if
            known.
    """

    head_revision: bytes
    base_revision: bytes | None
    start_revision: bytes | None


class HeadChanged(errors.BzrError):
    """The head of a merge proposal is not the revision the caller expected."""

    _fmt = "Head of merge proposal is %(actual)s rather than %(expected)s."

    def __init__(self, expected, actual):
        """Initialize the exception.

        Args:
            expected: Revision id the caller expected the head to be.
            actual: Revision id of the current head.
        """
        errors.BzrError.__init__(self, expected=expected, actual=actual)


class ProposalEventKind(Enum):
    """Kind of event in the history of a merge proposal."""

    PUSH = "push"
    COMMENT = "comment"
    REVIEW = "review"
    APPROVAL = "approval"
    # Approval withdrawn or changes requested.
    UNAPPROVAL = "unapproval"


@dataclass(frozen=True)
class ProposalEvent:
    """An event in the history of a merge proposal.

    :ivar kind: What happened
    :ivar actor: Login name of who did it, or None if unknown
    :ivar timestamp: When it happened
    :ivar revision: Head revid at the time, when known. The revid format is
        forge-specific, matching how the forge's branches expose revisions.
    :ivar actor_is_bot: Whether the actor is a bot account
    """

    kind: ProposalEventKind
    actor: str | None
    timestamp: datetime
    revision: bytes | None = None
    actor_is_bot: bool = False


@dataclass(frozen=True)
class ProposalComment:
    """A comment on a merge proposal."""

    author: str | None
    body: str
    created_at: datetime
    url: str | None = None


class ReviewVerdict(Enum):
    """The verdict of a review of a merge proposal.

    Not every backend emits every verdict. ``COMMENTED`` and ``DISMISSED``
    are GitHub-specific; GitLab only emits ``APPROVED`` and
    ``CHANGES_REQUESTED``.
    """

    APPROVED = "approved"
    CHANGES_REQUESTED = "changes-requested"
    # GitHub: review submitted with comments but no verdict.
    COMMENTED = "commented"
    # GitHub: an earlier approval or request was dismissed.
    DISMISSED = "dismissed"


@dataclass(frozen=True)
class ProposalReview:
    """A review of a merge proposal.

    Attributes:
      revision: Revision id of the head the review applied to, when known
    """

    author: str | None
    verdict: ReviewVerdict
    body: str | None
    submitted_at: datetime
    revision: bytes | None
    url: str | None = None


class DiffSide(Enum):
    """Side of a diff that a line number refers to."""

    OLD = "old"
    NEW = "new"


@dataclass(frozen=True)
class InlineComment:
    """A comment on a line of a merge proposal's diff.

    Attributes:
        path: Path of the file, on the side the comment is on.
        line: Line number on that side.
        side: Side of the diff the line is on.
        body: Text of the comment.
        old_path: Path of the file before the change, if it was renamed.
        old_line: Line number in the old file. GitLab needs both line numbers
            for context (unchanged) lines; set this when commenting on such
            a line, otherwise leave it and the implementation will fill in
            one side from ``line``/``side``.
        new_line: Line number in the new file, likewise.
    """

    path: str
    line: int
    side: DiffSide
    body: str
    old_path: str | None = None
    old_line: int | None = None
    new_line: int | None = None


@dataclass(frozen=True)
class ThreadReply:
    """A reply to an existing review thread."""

    thread_id: str
    body: str


class ReviewOutcome(Enum):
    """What a review asks for."""

    COMMENT = "comment"
    APPROVE = "approve"
    REQUEST_CHANGES = "request-changes"


def check_review(body, comments, replies, outcome):
    """Refuse a review that would say nothing.

    Approving needs no text, but commenting and requesting changes do.
    An empty-string ``body`` is treated as no body, so a non-approving review
    with only ``body=''`` is refused.

    Raises:
        ValueError: If the review has no body, comments or replies and
            does not approve.
    """
    if outcome != ReviewOutcome.APPROVE and not (body or comments or replies):
        raise ValueError(
            f"a review with outcome {outcome.value} needs a body, comments or replies"
        )


class AutoMergeStatus(Enum):
    """Whether a merge proposal will be merged automatically."""

    UNAVAILABLE = "unavailable"
    AVAILABLE = "available"
    ENABLED = "enabled"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class MergeStatus:
    """Whether a merge proposal can be merged by the current user.

    Attributes:
        head_revision: Revision id of the head the status applies to.
        mergeable: Whether the current user can merge the proposal now.
        as_admin_only: Whether merging requires overriding branch
            protection; mergeable is True in that case.
        reason: A human-readable explanation when the proposal cannot be
            merged. This forge-specific text may change and is untranslated.
        auto_merge: Whether auto-merge is enabled or can be enabled.
            UNKNOWN means the forge could not determine availability.
    """

    head_revision: bytes
    mergeable: bool
    as_admin_only: bool
    reason: str | None
    auto_merge: AutoMergeStatus


class MergeProposal:
    """A merge proposal.

    :ivar url: URL for the merge proposal
    """

    supports_auto_merge: bool

    def __init__(self, url=None):
        """Initialize the merge proposal.

        Args:
            url: Optional URL of the merge proposal.
        """
        self.url = url

    def __str__(self):
        """Return string representation of the merge proposal.

        Returns:
            URL of the merge proposal.
        """
        return self.url

    def __repr__(self):
        """Return debug string representation.

        Returns:
            Debug representation showing class name and URL.
        """
        return "<%s(%r)>" % (self.__class__.__name__, self.url)

    def get_web_url(self):
        """Get the web URL for this merge proposal.

        Returns:
            Web URL where the merge proposal can be viewed.
        """
        raise NotImplementedError(self.get_web_url)

    def get_description(self):
        """Get the description of the merge proposal."""
        raise NotImplementedError(self.get_description)

    def set_description(self, description):
        """Set the description of the merge proposal."""
        raise NotImplementedError(self.set_description)

    def get_title(self):
        """Get the title."""
        raise NotImplementedError(self.get_title)

    def set_title(self, title):
        """Get the title."""
        raise NotImplementedError(self.set_title)

    def get_commit_message(self):
        """Get the proposed commit message."""
        raise NotImplementedError(self.get_commit_message)

    def set_commit_message(self, commit_message):
        """Set the propose commit message."""
        raise NotImplementedError(self.set_commit_message)

    def get_source_branch_url(self, *, preferred_schemes=None):
        """Return the source branch."""
        raise NotImplementedError(self.get_source_branch_url)

    def get_source_revision(self):
        """Return the latest revision for the source branch."""
        raise NotImplementedError(self.get_source_revision)

    def get_target_branch_url(self, *, preferred_schemes=None):
        """Return the target branch."""
        raise NotImplementedError(self.get_target_branch_url)

    def set_target_branch_name(self):
        """Set the target branch name."""
        raise NotImplementedError(self.set_target_branch_name)

    def get_source_project(self):
        """Get the source project for this merge proposal.

        Returns:
            Source project object.
        """
        raise NotImplementedError(self.get_source_project)

    def get_target_project(self):
        """Get the target project for this merge proposal.

        Returns:
            Target project object.
        """
        raise NotImplementedError(self.get_target_project)

    def close(self):
        """Close the merge proposal (without merging it)."""
        raise NotImplementedError(self.close)

    def is_merged(self):
        """Check whether this merge proposal has been merged."""
        raise NotImplementedError(self.is_merged)

    def is_closed(self):
        """Check whether this merge proposal is closed.

        This can either mean that it is merged or rejected.
        """
        raise NotImplementedError(self.is_closed)

    def merge(
        self,
        commit_message=None,
        auto=False,
        method=None,
        remove_source_branch: bool = False,
        expected_revision=None,
    ):
        """Merge this merge proposal.

        Args:
            commit_message: Optional custom commit message.
            auto: If True, enable auto-merge.
            method: One of the MERGE_METHOD_* constants, or None to let the
                forge or repository default decide.
            remove_source_branch: If True, delete the source branch after merge.
            expected_revision: If set, the revision id the head of the
                proposal must be; the forge refuses to merge otherwise.
                Support with auto-merge or source branch deletion depends on
                the forge.

        Raises:
            HeadChanged: if the head is not expected_revision
        """
        raise NotImplementedError(self.merge)

    def rebase(self, expected_revision=None):
        """Have the forge rebase the source branch onto the target branch.

        Some forges finish the rebase in the background, so the head of the
        proposal may not have moved yet when this returns.

        Args:
            expected_revision: If set, the revision id the head of the
                proposal must be.

        Returns:
            False if the source branch was already up to date, True if a
            rebase was done or started.

        Raises:
            HeadChanged: if the head is not expected_revision
        """
        raise NotImplementedError(self.rebase)

    def get_merge_status(self):
        """Return whether the current user can merge this proposal.

        Returns:
            A MergeStatus
        """
        raise NotImplementedError(self.get_merge_status)

    def can_be_merged(self):
        """Can this merge proposal be merged?

        The answer to this can be no if e.g. it has conflics.
        """
        raise NotImplementedError(self.can_be_merged)

    def get_merged_by(self):
        """If this proposal was merged, who merged it."""
        raise NotImplementedError(self.get_merged_by)

    def get_merged_at(self):
        """If this proposal was merged, when it was merged."""
        raise NotImplementedError(self.get_merged_at)

    def get_author(self):
        """Return the username of who created this proposal, or None."""
        raise NotImplementedError(self.get_author)

    def is_work_in_progress(self):
        """Check whether this proposal is marked as a draft or work in progress."""
        raise NotImplementedError(self.is_work_in_progress)

    def get_created_at(self):
        """Return when this proposal was created, as a datetime."""
        raise NotImplementedError(self.get_created_at)

    def get_updated_at(self):
        """Return when this proposal was last updated, as a datetime."""
        raise NotImplementedError(self.get_updated_at)

    def post_comment(self, body):
        """Post a comment on the merge proposal.

        Args:
          body: Body of the comment
        """
        raise NotImplementedError(self.post_comment)

    def iter_comments(self) -> Iterator[ProposalComment]:
        """Iterate over the comments on the proposal as a whole.

        Comments on specific lines of the diff are not included.

        Returns:
          Iterator over ProposalComment objects, oldest first
        """
        raise NotImplementedError(self.iter_comments)

    def iter_reviews(self) -> Iterator[ProposalReview]:
        """Iterate over the submitted reviews of the proposal.

        Returns:
          Iterator over ProposalReview objects
        """
        raise NotImplementedError(self.iter_reviews)

    def reopen(self):
        """Reopen this merge proposal."""
        raise NotImplementedError(self.reopen)

    def get_diff(self):
        """Get the diff of this merge proposal as the forge shows it.

        Returns:
            The changes as a unified diff in git format, as bytes.
        """
        raise NotImplementedError(self.get_diff)

    def get_diff_refs(self):
        """Get the revisions the diff of this merge proposal is made from.

        Returns:
            A DiffRefs object.
        """
        raise NotImplementedError(self.get_diff_refs)

    def iter_events(self):
        """Return the events in the history of this proposal.

        :return: List of ProposalEvent objects, oldest first
        """
        raise NotImplementedError(self.iter_events)

    def get_labels(self):
        """Return the names of the labels attached to this proposal."""
        raise NotImplementedError(self.get_labels)

    def add_label(self, name):
        """Attach a label to this proposal.

        The forge creates the label if it does not exist yet.
        """
        raise NotImplementedError(self.add_label)

    def remove_label(self, name):
        """Remove a label from this proposal.

        Silently succeeds if the label is not attached.
        """
        raise NotImplementedError(self.remove_label)

    def get_file_text(self, path, revision):
        """Return the contents of a file at a revision, via the forge API.

        This does not need a clone, and works for revisions that only exist
        in the source branch, such as the head of a proposal from a fork.

        :param path: Path of the file, relative to the root of the tree
        :param revision: Revision id to read the file at
        :return: Contents of the file, as bytes
        :raise NoSuchFile: if there is no file at path in that revision
        """
        raise NotImplementedError(self.get_file_text)

    def post_review(
        self,
        revision,
        *,
        body=None,
        comments=(),
        replies=(),
        outcome=ReviewOutcome.COMMENT,
    ):
        """Post a review, with inline comments and replies to threads.

        Implementations may refresh and replace the proposal's cached state
        as a side effect of the head check.

        Args:
            revision: Revision id of the head the comments were written
                against.
            body: Optional text for the review as a whole.
            comments: InlineComment objects.
            replies: ThreadReply objects.
            outcome: A ReviewOutcome.

        Returns:
            URL of the review, or None if the forge has none.

        Raises:
            HeadChanged: If the head of the proposal is not revision.
            ValueError: If the review would say nothing (see check_review).
        """
        raise NotImplementedError(self.post_review)


class MergeProposalBuilder:
    """Merge proposal creator.

    :param source_branch: Branch to propose for merging
    :param target_branch: Target branch
    """

    hooks = ProposeMergeHooks()

    def __init__(self, source_branch, target_branch):
        """Initialize the merge proposer.

        Args:
            source_branch: The source branch for the merge proposal.
            target_branch: The target branch for the merge proposal.
        """
        self.source_branch = source_branch
        self.target_branch = target_branch

    def get_initial_body(self):
        """Get a body for the proposal for the user to modify.

        :return: a str or None.
        """
        raise NotImplementedError(self.get_initial_body)

    def get_infotext(self):
        """Determine the initial comment for the merge proposal."""
        raise NotImplementedError(self.get_infotext)

    def create_proposal(
        self,
        description,
        title=None,
        reviewers=None,
        labels=None,
        prerequisite_branch=None,
        commit_message=None,
        work_in_progress=False,
        allow_collaboration=False,
        delete_source_after_merge: bool | None = None,
    ):
        """Create a proposal to merge a branch for merging.

        Args:
          description: Description for the merge proposal
          reviewers: Optional list of people to ask reviews from
          labels: Labels to attach to the proposal
          prerequisite_branch: Optional prerequisite branch
          commit_message: Optional commit message
          work_in_progress:
            Whether this merge proposal is still a work-in-progress
          allow_collaboration:
            Whether to allow changes to the branch from the target branch
            maintainer(s)
          delete_after_merge: Whether to delete the source branch after it
            has been merged
        Returns: A `MergeProposal` object
        """
        raise NotImplementedError(self.create_proposal)


class Forge:
    """A hosting site manager."""

    # Does this forge support arbitrary labels being attached to merge
    # proposals?
    supports_merge_proposal_labels: bool

    supports_merge_proposal_title: bool

    @property
    def name(self):
        """Name of this instance."""
        return f"{type(self).__name__} at {self.base_url}"

    # Does this forge support suggesting a commit message in the
    # merge proposal?
    supports_merge_proposal_commit_message: bool

    # The base_url that would be visible to users. I.e. https://github.com/
    # rather than https://api.github.com/
    base_url: str

    # The syntax to use for formatting merge proposal descriptions.
    # Common values: 'plain', 'markdown'
    merge_proposal_description_format: str

    # Does this forge support the allow_collaboration flag?
    supports_allow_collaboration: bool = False

    def publish_derived(
        self,
        new_branch,
        base_branch,
        name,
        project=None,
        owner=None,
        revision_id=None,
        overwrite=False,
        allow_lossy=True,
        tag_selector=None,
    ):
        """Publish a branch to the site, derived from base_branch.

        :param base_branch: branch to derive the new branch from
        :param new_branch: branch to publish
        :return: resulting branch, public URL
        :raise ForgeLoginRequired: Action requires a forge login, but none is
            known.
        """
        raise NotImplementedError(self.publish_derived)

    def get_derived_branch(
        self, base_branch, name, project=None, owner=None, preferred_schemes=None
    ):
        """Get a derived branch ('a fork')."""
        raise NotImplementedError(self.get_derived_branch)

    def get_push_url(self, branch):
        """Get the push URL for a branch."""
        raise NotImplementedError(self.get_push_url)

    def get_web_url(self, branch):
        """Get the web viewing URL for a branch."""
        raise NotImplementedError(self.get_web_url)

    def get_proposer(self, source_branch, target_branch):
        """Get a merge proposal creator.

        :note: source_branch does not have to be hosted by the forge.

        :param source_branch: Source branch
        :param target_branch: Target branch
        :return: A MergeProposalBuilder object
        """
        raise NotImplementedError(self.get_proposer)

    def iter_proposals(self, source_branch, target_branch, status="open"):
        """Get the merge proposals for a specified branch tuple.

        :param source_branch: Source branch
        :param target_branch: Target branch
        :param status: Status of proposals to iterate over
        :return: Iterate over MergeProposal object
        """
        raise NotImplementedError(self.iter_proposals)

    def get_proposal_by_url(self, url):
        """Retrieve a branch proposal by URL.

        :param url: Merge proposal URL.
        :return: MergeProposal object
        :raise UnsupportedForge: Forge does not support this URL
        """
        raise NotImplementedError(self.get_proposal_by_url)

    def hosts(self, branch):
        """Return true if this forge hosts given branch."""
        raise NotImplementedError(self.hosts)

    @classmethod
    def probe_from_hostname(cls, hostname, possible_transports=None):
        """Create a Forge object if this forge knows about a hostname."""
        raise NotImplementedError(cls.probe_from_hostname)

    @classmethod
    def probe_from_branch(cls, branch):
        """Create a Forge object if this forge knows about a branch."""
        url = urlutils.strip_segment_parameters(branch.user_url)
        return cls.probe_from_url(url, possible_transports=[branch.control_transport])

    @classmethod
    def probe_from_url(cls, url, possible_transports=None):
        """Create a Forge object if this forge knows about a URL."""
        hostname = urlutils.URL.from_string(url).host
        return cls.probe_from_hostname(
            hostname, possible_transports=possible_transports
        )

    def iter_my_proposals(self, status="open", author=None):
        """Iterate over the proposals created by the currently logged in user.

        :param status: Only yield proposals with this status
            (one of: 'open', 'closed', 'merged', 'all')
        :param author: Name of author to query (defaults to current user)
        :return: Iterator over MergeProposal objects
        :raise ForgeLoginRequired: Action requires a forge login, but none is
            known.
        """
        raise NotImplementedError(self.iter_my_proposals)

    def iter_my_review_requests(self, status="open"):
        """Iterate over proposals the current user is asked to review.

        This includes proposals where the review was requested from a team
        the current user is a member of.

        :param status: Only yield proposals with this status
            (one of: 'open', 'closed', 'merged', 'all')
        :return: Iterator over MergeProposal objects
        :raise ForgeLoginRequired: Action requires a forge login, but none is
            known.
        """
        raise NotImplementedError(self.iter_my_review_requests)

    def iter_my_reviewed_proposals(self, status="open"):
        """Iterate over proposals the current user has reviewed.

        Some forges drop the review request once the review is submitted,
        so these are not necessarily included in iter_my_review_requests.

        :param status: Only yield proposals with this status
            (one of: 'open', 'closed', 'merged', 'all')
        :return: Iterator over MergeProposal objects
        :raise ForgeLoginRequired: Action requires a forge login, but none is
            known.
        """
        raise NotImplementedError(self.iter_my_reviewed_proposals)

    def iter_proposals_in_my_projects(self, status="open", exclude=()):
        """Iterate over proposals in projects the current user maintains.

        :param status: Only yield proposals with this status
            (one of: 'open', 'closed', 'merged', 'all')
        :param exclude: Path prefixes of projects to leave out, e.g.
            "org" or "org/project"
        :return: Iterator over MergeProposal objects
        :raise ForgeLoginRequired: Action requires a forge login, but none is
            known.
        """
        raise NotImplementedError(self.iter_proposals_in_my_projects)

    def iter_my_forks(self, owner=None):
        """Iterate over the currently logged in users' forks.

        :param owner: Name of owner to query (defaults to current user)
        :return: Iterator over project_name
        """
        raise NotImplementedError(self.iter_my_forks)

    def delete_project(self, name):
        """Delete a project."""
        raise NotImplementedError(self.delete_project)

    def create_project(self, name, summary=None):
        """Create a project."""
        raise NotImplementedError(self.create_project)

    @classmethod
    def iter_instances(cls):
        """Iterate instances.

        :return: Forge instances
        """
        raise NotImplementedError(cls.iter_instances)

    def get_current_user(self):
        """Retrieve the name of the currently logged in user.

        :return: Username or None if not logged in
        """
        raise NotImplementedError(self.get_current_user)

    def get_user_url(self, user):
        """Rerieve the web URL for a user."""
        raise NotImplementedError(self.get_user_url)


def under_path_prefix(path, prefixes):
    """Check whether a path is one of prefixes or below one of them.

    :param path: Path such as "org/project"
    :param prefixes: Path prefixes such as "org" or "org/project"
    """
    for prefix in prefixes:
        prefix = prefix.rstrip("/")
        if path == prefix or path.startswith(prefix + "/"):
            return True
    return False


def determine_title(description):
    """Determine the title for a merge proposal based on full description."""
    for firstline in description.splitlines():
        if firstline.strip():
            break
    else:
        raise ValueError
    try:
        i = firstline.index(". ")
    except ValueError:
        return firstline.rstrip(".")
    else:
        return firstline[:i]


def get_forge(branch, possible_forges=None):
    """Find the forge for a branch.

    :param branch: Branch to find forge for
    :param possible_forges: Optional list of forges to reuse
    :raise UnsupportedForge: if there is no forge that supports `branch`
    :return: A `Forge` object
    """
    if possible_forges:
        for forge in possible_forges:
            if forge.hosts(branch):
                return forge
    for _name, forge_cls in forges.items():
        try:
            forge = forge_cls.probe_from_branch(branch)
        except UnsupportedForge:
            pass
        else:
            if possible_forges is not None:
                possible_forges.append(forge)
            return forge
    raise UnsupportedForge(branch)


def get_forge_by_hostname(hostname: str):
    """Get a forge from a hostname."""
    for instance in iter_forge_instances():
        try:
            return instance.probe_from_hostname(hostname)
        except UnsupportedForge:
            pass
    raise UnsupportedForge(hostname)


def iter_forge_instances(
    forge: type[Forge] | None = None,
    forge_registry: registry.Registry[str, type[Forge], None] | None = None,
):
    """Iterate over all known forge instances.

    :param forge_registry: Registry to use instead of the global one
    :return: Iterator over Forge instances
    """
    if forge is None:
        if forge_registry is None:
            forge_registry = forges
        forge_clses = [forge_cls for name, forge_cls in forge_registry.items()]
    else:
        forge_clses = [forge]
    for forge_cls in forge_clses:
        try:
            yield from forge_cls.iter_instances()
        except errors.DependencyNotPresent as e:
            trace.mutter("skipping forge %r: %s", forge_cls, e)


def get_proposal_by_url(url):
    """Get the proposal object associated with a URL.

    :param url: URL of the proposal
    :raise UnsupportedForge: if there is no forge that supports the URL
    :return: A `MergeProposal` object
    """
    for instance in iter_forge_instances():
        try:
            return instance.get_proposal_by_url(url)
        except UnsupportedForge:
            pass
    raise UnsupportedForge(url)


def create_project(url: str, *, summary=None) -> None:
    """Create a project.

    Args:
      url: URL of project to create
    """
    parsed_url = urlutils.URL.from_string(url)
    for _name, forge_cls in forges.items():
        try:
            hoster = forge_cls.probe_from_url(url)
        except UnsupportedForge:
            pass
        else:
            hoster.create_project(parsed_url.path, summary=summary)
            break
    else:
        raise UnsupportedForge(url)


forges = registry.Registry[str, type[Forge], None]()
