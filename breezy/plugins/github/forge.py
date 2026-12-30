# Copyright (C) 2018 Breezy Developers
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

import json
import os
from datetime import datetime
from typing import Any

from dromedary.errors import NoSuchFile, PermissionDenied, UnexpectedHttpStatus

from ... import bedding, controldir, errors, urlutils
from ... import branch as _mod_branch
from ...config import AuthenticationConfig
from ...forge import (
    MERGE_METHOD_MERGE,
    MERGE_METHOD_REBASE,
    MERGE_METHOD_SQUASH,
    AutoMergeStatus,
    AutoMergeUnavailable,
    DiffRefs,
    DiffSide,
    Forge,
    ForgeLoginRequired,
    HeadChanged,
    MergeProposal,
    MergeProposalBuilder,
    MergeProposalExists,
    MergeStatus,
    NoSuchProject,
    PrerequisiteBranchUnsupported,
    ProposalComment,
    ProposalEvent,
    ProposalEventKind,
    ProposalReview,
    ReopenFailed,
    ReviewOutcome,
    ReviewVerdict,
    UnsupportedForge,
    check_review,
    determine_title,
    under_path_prefix,
)
from ...git.mapping import sha_to_revid
from ...git.urls import git_url_to_bzr_url
from ...i18n import gettext
from ...trace import mutter, note
from ...transport import get_transport_from_url

GITHUB_HOST = "github.com"
WEB_GITHUB_URL = "https://github.com"
API_GITHUB_URL = "https://api.github.com"
DEFAULT_PER_PAGE = 100

_TIMELINE_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    timelineItems(first: 100, after: $cursor, itemTypes: [
        ISSUE_COMMENT, PULL_REQUEST_REVIEW, PULL_REQUEST_COMMIT,
        HEAD_REF_FORCE_PUSHED_EVENT]) {
      pageInfo { hasNextPage endCursor }
      nodes {
        __typename
        ... on IssueComment { createdAt author { __typename login } }
        ... on PullRequestReview {
          submittedAt state author { __typename login } commit { oid }
        }
        ... on PullRequestCommit { commit { oid committedDate } }
        ... on HeadRefForcePushedEvent {
          createdAt actor { __typename login } afterCommit { oid }
        }
      }
    }
  } }
}"""

_REVIEW_EVENT_KINDS = {
    "APPROVED": ProposalEventKind.APPROVAL,
    "CHANGES_REQUESTED": ProposalEventKind.UNAPPROVAL,
    "COMMENTED": ProposalEventKind.REVIEW,
    # Dismissed reviews no longer count, so skip them.
    "DISMISSED": None,
}

# Repositories whose pull requests are listed in a single GraphQL query.
# 50 x 100 pull requests is 5000 nodes, well under GitHub's cost cap of
# 500,000 nodes per request.
_REPOSITORIES_PER_QUERY = 50

_PAGE_INFO = "pageInfo { hasNextPage endCursor }"

_ORGANIZATIONS_QUERY = f"""
query($cursor: String) {{
  viewer {{ organizations(first: 100, after: $cursor) {{
    {_PAGE_INFO} nodes {{ login }}
  }} }}
}}"""

_TEAMS_QUERY = f"""
query($org: String!, $login: String!, $cursor: String) {{
  organization(login: $org) {{
    teams(first: 100, after: $cursor, userLogins: [$login]) {{
      {_PAGE_INFO} nodes {{ slug }}
    }}
  }}
}}"""

_TEAM_REPOSITORIES_QUERY = f"""
query($org: String!, $slug: String!, $cursor: String) {{
  organization(login: $org) {{ team(slug: $slug) {{
    repositories(first: 100, after: $cursor) {{
      {_PAGE_INFO}
      edges {{ permission node {{ nameWithOwner isArchived }} }}
    }}
  }} }}
}}"""

_OWN_REPOSITORIES_QUERY = f"""
query($cursor: String) {{
  viewer {{
    repositories(
      first: 100, after: $cursor,
      affiliations: [OWNER, COLLABORATOR]
    ) {{
      {_PAGE_INFO} nodes {{ nameWithOwner isArchived }}
    }}
  }}
}}"""

_PULLS_FIELDS = f"{{ {_PAGE_INFO} nodes {{ number url }} }}"

_REPOSITORY_PULLS_QUERY = f"""
query($owner: String!, $name: String!, $states: [PullRequestState!],
      $cursor: String) {{
  repository(owner: $owner, name: $name) {{
    pullRequests(states: $states, first: 100, after: $cursor) {_PULLS_FIELDS}
  }}
}}"""

SCHEME_FIELD_MAP = {
    "ssh": "ssh_url",
    "git+ssh": "ssh_url",
    "http": "clone_url",
    "https": "clone_url",
    "git": "git_url",
}
DEFAULT_PREFERRED_SCHEMES = ["ssh", "http"]

REVIEW_VERDICTS = {
    "APPROVED": ReviewVerdict.APPROVED,
    "CHANGES_REQUESTED": ReviewVerdict.CHANGES_REQUESTED,
    "COMMENTED": ReviewVerdict.COMMENTED,
    "DISMISSED": ReviewVerdict.DISMISSED,
}


def _login(user):
    """Return the login of a GitHub user object, or None for deleted users."""
    if user is None:
        return None
    return user["login"]


def parse_timestring(ts):
    """Parse a GitHub timestamp string into a datetime object.

    Args:
        ts: A timestamp string in GitHub's ISO 8601 format (YYYY-MM-DDTHH:MM:SSZ).

    Returns:
        A datetime object representing the parsed timestamp.

    Example:
        >>> parse_timestring("2023-01-15T10:30:45Z")
        datetime.datetime(2023, 1, 15, 10, 30, 45)
    """
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")


def store_github_token(token):
    """Store a GitHub personal access token in the authentication configuration.

    Args:
        token: The GitHub personal access token to store.

    This function saves the token to the Breezy authentication configuration
    for future use in API requests.
    """
    auth_config = AuthenticationConfig()
    auth_config._set_option("Github", "scheme", "https")
    auth_config._set_option("Github", "url", API_GITHUB_URL)
    auth_config._set_option("Github", "host", GITHUB_HOST)
    auth_config._set_option("Github", "token", token)
    auth_config._set_option("Github", "private_token", token)


def retrieve_github_token():
    """Retrieve the stored GitHub personal access token.

    Returns:
        The GitHub personal access token if found, None otherwise.

    This function first checks the Breezy authentication configuration,
    then falls back to a legacy github.conf file for backwards compatibility.
    """
    auth_config = AuthenticationConfig()
    section = auth_config._get_config().get("Github")
    if section and section.get("private_token"):
        return section.get("private_token")

    # Backwards compatibility
    path = os.path.join(bedding.config_dir(), "github.conf")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read().strip()


class ValidationFailed(errors.BzrError):
    """Exception raised when GitHub API validation fails.

    This error is raised when GitHub returns a 422 status code,
    indicating that the request was well-formed but contained
    invalid data or parameters.
    """

    _fmt = "GitHub validation failed: %(error)s"

    def __init__(self, error):
        """Initialize the ValidationFailed exception.

        Args:
            error: The validation error details from GitHub's API response.
        """
        errors.BzrError.__init__(self)
        self.error = error


class NotGitHubUrl(errors.BzrError):
    """Exception raised when a URL is not a valid GitHub URL.

    This error is raised when attempting to parse a URL that
    doesn't match GitHub's expected format or hostname.
    """

    _fmt = "Not a GitHub URL: %(url)s"

    def __init__(self, url):
        """Initialize the NotGitHubUrl exception.

        Args:
            url: The URL that was not recognized as a GitHub URL.
        """
        errors.BzrError.__init__(self)
        self.url = url


class GitHubLoginRequired(ForgeLoginRequired):
    """Exception raised when a GitHub operation requires authentication.

    This error is raised when attempting to perform an action that
    requires a valid GitHub authentication token, but none is available
    or the provided token is invalid.
    """

    _fmt = "Action requires GitHub login."


class GitHubMergeProposal(MergeProposal):
    """Represents a GitHub pull request as a merge proposal.

    This class wraps GitHub's pull request API and provides a consistent
    interface for interacting with merge proposals across different forges.

    Attributes:
        supports_auto_merge: Indicates that this forge supports automatic merging.
        name: The display name for this forge type.
    """

    supports_auto_merge = True

    def __init__(self, gh, pr):
        """Initialize a GitHubMergeProposal.

        Args:
            gh: The GitHub forge instance.
            pr: The pull request data from GitHub's API.
        """
        self._gh = gh
        self._pr = pr

    def __repr__(self):
        """Return a string representation of the merge proposal.

        Returns:
            A string representation showing the class name and URL.
        """
        return f"<{type(self).__name__} at {self.url!r}>"

    name = "GitHub"

    def get_web_url(self):
        """Get the web URL for this pull request.

        Returns:
            The GitHub web URL where users can view the pull request.
        """
        return self._pr["html_url"]

    @property
    def url(self):
        """The web URL for this pull request.

        Returns:
            The GitHub web URL where users can view the pull request.
        """
        return self._pr["html_url"]

    def _branch_from_part(self, part, preferred_schemes=None):
        """Convert a GitHub pull request head/base part to a Breezy branch URL.

        Args:
            part: A GitHub pull request head or base section containing repo and ref info.
            preferred_schemes: List of preferred URL schemes in order of preference.
                             Defaults to DEFAULT_PREFERRED_SCHEMES.

        Returns:
            A Breezy-compatible branch URL, or None if the repo is None.

        Raises:
            AssertionError: If no suitable scheme is found in SCHEME_FIELD_MAP.
        """
        if part["repo"] is None:
            return None
        if preferred_schemes is None:
            preferred_schemes = DEFAULT_PREFERRED_SCHEMES
        for scheme in preferred_schemes:
            if scheme in SCHEME_FIELD_MAP:
                return github_url_to_bzr_url(
                    part["repo"][SCHEME_FIELD_MAP[scheme]], part["ref"]
                )
        raise AssertionError

    def get_source_branch_url(self, *, preferred_schemes=None):
        """Get the source branch URL for this pull request.

        Args:
            preferred_schemes: List of preferred URL schemes in order of preference.
                             Defaults to DEFAULT_PREFERRED_SCHEMES.

        Returns:
            The Breezy-compatible URL for the source branch.
        """
        return self._branch_from_part(
            self._pr["head"], preferred_schemes=preferred_schemes
        )

    def get_source_revision(self):
        """Return the latest revision for the source branch."""
        from ...git.mapping import default_mapping

        return default_mapping.revision_id_foreign_to_bzr(
            self._pr["head"]["sha"].encode("ascii")
        )

    def get_target_branch_url(self, *, preferred_schemes=None):
        """Get the target branch URL for this pull request.

        Args:
            preferred_schemes: List of preferred URL schemes in order of preference.
                             Defaults to DEFAULT_PREFERRED_SCHEMES.

        Returns:
            The Breezy-compatible URL for the target branch.
        """
        return self._branch_from_part(
            self._pr["base"], preferred_schemes=preferred_schemes
        )

    def set_target_branch_name(self, name):
        """Set the target branch name for this pull request.

        Args:
            name: The new target branch name.
        """
        self._patch(base=name)

    def get_source_project(self):
        """Get the source project name for this pull request.

        Returns:
            The full name (owner/repo) of the source repository, or None if unavailable.
        """
        if self._pr["head"]["repo"] is None:
            return None
        return self._pr["head"]["repo"]["full_name"]

    def get_target_project(self):
        """Get the target project name for this pull request.

        Returns:
            The full name (owner/repo) of the target repository, or None if unavailable.
        """
        if self._pr["base"]["repo"] is None:
            return None
        return self._pr["base"]["repo"]["full_name"]

    def get_description(self):
        """Get the description (body) of this pull request.

        Returns:
            The pull request description text.
        """
        return self._pr["body"]

    def get_commit_message(self):
        """Get the commit message for this pull request.

        GitHub doesn't support custom commit messages for pull requests,
        so this always returns None.

        Returns:
            None, as GitHub doesn't support custom commit messages.
        """
        return None

    def get_title(self):
        """Get the title of this pull request.

        Returns:
            The pull request title.
        """
        return self._pr.get("title")

    def set_title(self, title):
        """Set the title of this pull request.

        Args:
            title: The new title for the pull request.
        """
        self._patch(title=title)

    def set_commit_message(self, message):
        """Set the commit message for this pull request.

        GitHub doesn't support custom commit messages for pull requests,
        so this operation is not supported.

        Args:
            message: The commit message (ignored).

        Raises:
            UnsupportedOperation: Always raised as GitHub doesn't support this feature.
        """
        raise errors.UnsupportedOperation(self.set_commit_message, self)

    def _patch(self, **data):
        """Update this pull request with new data via GitHub's API.

        Args:
            **data: Key-value pairs of pull request fields to update.

        Raises:
            ValidationFailed: If GitHub returns a 422 status (validation error).
            UnexpectedHttpStatus: If GitHub returns an unexpected status code.
        """
        response = self._gh._api_request(
            "PATCH", self._pr["url"], body=json.dumps(data).encode("utf-8")
        )
        if response.status == 422:
            raise ValidationFailed(json.loads(response.text))
        if response.status != 200:
            raise UnexpectedHttpStatus(
                self._pr["url"], response.status, headers=response.getheaders()
            )
        self._pr = json.loads(response.text)

    def set_description(self, description):
        """Set the description (body) of this pull request.

        Args:
            description: The new description text for the pull request.
                        The title will be automatically determined from this description.
        """
        self._patch(body=description, title=determine_title(description))

    def is_merged(self):
        """Check if this pull request has been merged.

        Returns:
            True if the pull request has been merged, False otherwise.
        """
        return bool(self._pr.get("merged_at"))

    def is_closed(self):
        """Check if this pull request has been closed without merging.

        Returns:
            True if the pull request is closed but not merged, False otherwise.
        """
        return self._pr["state"] == "closed" and not bool(self._pr.get("merged_at"))

    def reopen(self):
        """Reopen this pull request if it was previously closed.

        Raises:
            ReopenFailed: If the pull request cannot be reopened.
        """
        try:
            self._patch(state="open")
        except ValidationFailed as e:
            raise ReopenFailed(e.error["errors"][0]["message"]) from e

    def close(self):
        """Close this pull request without merging it."""
        self._patch(state="closed")

    def can_be_merged(self):
        """Check if this pull request can be merged.

        Returns:
            True if the pull request is mergeable, False otherwise.
        """
        return self._pr["mergeable"]

    def _refresh(self):
        """Fetch the current state of this pull request."""
        response = self._gh._api_request("GET", self._pr["url"])
        if response.status != 200:
            raise UnexpectedHttpStatus(
                self._pr["url"], response.status, headers=response.getheaders()
            )
        self._pr = json.loads(response.text)

    def _check_head(self, expected_revision):
        """Raise HeadChanged if the head is no longer expected_revision."""
        self._refresh()
        actual = self.get_source_revision()
        if actual != expected_revision:
            raise HeadChanged(expected_revision, actual)

    def rebase(self, expected_revision=None):
        """Have GitHub rebase the pull request onto its base branch.

        Args:
            expected_revision: If set, the revision id the head of the pull
                request must be.

        Returns:
            False if the pull request was already up to date, True if
            GitHub rebased it.

        Raises:
            HeadChanged: If the head is not expected_revision.
            GraphqlErrors: If GitHub refused for another reason.
        """
        if expected_revision is not None:
            from ...git.mapping import default_mapping

            expected_sha = default_mapping.revision_id_bzr_to_foreign(
                expected_revision
            )[0].decode("ascii")
        else:
            expected_sha = None
        query = """
mutation ($pullRequestId: ID!, $expectedHeadOid: GitObjectID) {
  updatePullRequestBranch(input: {
    pullRequestId: $pullRequestId,
    expectedHeadOid: $expectedHeadOid,
    updateMethod: REBASE
  }) {
    pullRequest { headRefOid }
  }
}
"""
        try:
            self._gh._graphql_request(
                query, pullRequestId=self._pr["node_id"], expectedHeadOid=expected_sha
            )
        except GraphqlErrors as e:
            # GitHub only says so in the message.
            if "There are no new commits on the base branch" in e.errors[0]["message"]:
                return False
            if expected_revision is not None:
                self._check_head(expected_revision)
            raise
        return True

    _MERGE_METHOD_REST = {
        MERGE_METHOD_MERGE: "merge",
        MERGE_METHOD_REBASE: "rebase",
        MERGE_METHOD_SQUASH: "squash",
    }

    _MERGE_METHOD_GRAPHQL = {
        MERGE_METHOD_MERGE: "MERGE",
        MERGE_METHOD_REBASE: "REBASE",
        MERGE_METHOD_SQUASH: "SQUASH",
    }

    def merge(
        self,
        commit_message=None,
        auto=False,
        method=None,
        remove_source_branch=False,
        expected_revision=None,
    ):
        """Merge this pull request.

        Args:
            commit_message: Optional custom commit message for the merge.
            auto: If True, enable auto-merge instead of immediately merging.
                 Auto-merge will merge the PR automatically when all conditions are met.
            method: The merge method to use (merge, rebase or squash), or
                None to use GitHub's default.
            remove_source_branch: If True, delete the source branch after merge.
            expected_revision: If set, the revision id the head of the pull
                request must be. Supported for immediate merges only.

        Raises:
            AutoMergeUnavailable: If auto-merge is requested but not available.
            HeadChanged: If the head is not expected_revision.
            PermissionDenied: If the user doesn't have permission to merge.
            ValidationFailed: If GitHub returns a 422 status (validation error).
            UnexpectedHttpStatus: If GitHub returns an unexpected status code.
        """
        if method is not None and method not in self._MERGE_METHOD_REST:
            raise ValueError("unknown merge method %r" % method)
        if auto and remove_source_branch:
            raise AutoMergeUnavailable(
                "remove_source_branch is not supported with auto-merge"
            )
        if auto and expected_revision is not None:
            raise AutoMergeUnavailable(
                "GitHub auto-merge does not pin the revision that will be merged"
            )
        if expected_revision is not None:
            from ...git.mapping import default_mapping

            expected_sha = default_mapping.revision_id_bzr_to_foreign(
                expected_revision
            )[0].decode("ascii")
        else:
            expected_sha = None
        if auto:
            if commit_message:
                commit_headline, _, commit_body = commit_message.partition("\n")
            else:
                commit_headline = None
                commit_body = None
            merge_method = (
                self._MERGE_METHOD_GRAPHQL[method] if method is not None else None
            )

            graphql_query = """
mutation (
  $pullRequestId: ID!,
  $mergeMethod: PullRequestMergeMethod,
  $commitHeadline: String,
  $commitBody: String
) {
  enablePullRequestAutoMerge(input: {
    pullRequestId: $pullRequestId,
    mergeMethod: $mergeMethod,
    commitHeadline: $commitHeadline,
    commitBody: $commitBody
  }) {
    pullRequest {
      autoMergeRequest {
        enabledAt
        enabledBy {
          login
        }
      }
    }
  }
}
"""
            try:
                self._gh._graphql_request(
                    graphql_query,
                    pullRequestId=self._pr["node_id"],
                    mergeMethod=merge_method,
                    commitHeadline=commit_headline,
                    commitBody=commit_body,
                )
            except GraphqlErrors as e:
                mutter("graphql errors: %r", e.errors)
                first_error = e.errors[0]
                if first_error["type"] == "UNPROCESSABLE" and first_error["path"] == [
                    "enablePullRequestAutoMerge"
                ]:
                    raise AutoMergeUnavailable(first_error["message"]) from e
                if first_error["type"] == "FORBIDDEN" and first_error["path"] == [
                    "enablePullRequestAutoMerge"
                ]:
                    raise PermissionDenied(
                        path=self.get_web_url(), extra=first_error["message"]
                    ) from e
                raise Exception(first_error["message"]) from e
        else:
            # https://developer.github.com/v3/pulls/#merge-a-pull-request-merge-button
            data = {}
            if commit_message:
                data["commit_message"] = commit_message
            if method is not None:
                data["merge_method"] = self._MERGE_METHOD_REST[method]
            if expected_sha is not None:
                data["sha"] = expected_sha
            response = self._gh._api_request(
                "PUT", self._pr["url"] + "/merge", body=json.dumps(data).encode("utf-8")
            )
            if response.status == 422:
                raise ValidationFailed(json.loads(response.text))
            if response.status == 409 and expected_revision is not None:
                self._check_head(expected_revision)
            if response.status != 200:
                raise UnexpectedHttpStatus(
                    self._pr["url"], response.status, headers=response.getheaders()
                )
        if remove_source_branch:
            self._delete_source_ref()

    def _delete_source_ref(self):
        head = self._pr["head"]
        if head["repo"] is None:
            raise errors.BzrError(
                "cannot delete source branch: source repository is gone"
            )
        path = "repos/{full_name}/git/refs/heads/{ref}".format(
            full_name=head["repo"]["full_name"],
            ref=urlutils.quote(head["ref"], safe="/"),
        )
        response = self._gh._api_request("DELETE", path)
        if response.status == 422:
            raise ValidationFailed(json.loads(response.text))
        if response.status != 204:
            raise UnexpectedHttpStatus(
                path, response.status, headers=response.getheaders()
            )

    def get_merge_status(self):
        """Return whether the current user can merge this pull request.

        Returns:
            A MergeStatus. Pull requests that are only blocked by branch
            protection that the current user may override are mergeable,
            with as_admin_only set.
        """
        from ...git.mapping import sha_to_revid

        query = """
query ($id: ID!) {
  node(id: $id) {
    ... on PullRequest {
      headRefOid
      isDraft
      mergeable
      mergeStateStatus
      viewerCanMergeAsAdmin
      viewerCanEnableAutoMerge
      autoMergeRequest { enabledAt }
      repository { viewerPermission }
    }
  }
}
"""
        pr = self._gh._graphql_request(query, id=self._pr["node_id"])["node"]
        can_write = pr["repository"]["viewerPermission"] in (
            "ADMIN",
            "MAINTAIN",
            "WRITE",
        )
        state = pr["mergeStateStatus"]
        as_admin_only = False
        reason = None
        if not can_write:
            reason = "no write access to the repository"
        elif pr["isDraft"]:
            reason = "draft"
        elif pr["mergeable"] == "CONFLICTING" or state == "DIRTY":
            reason = "conflicts"
        elif pr["mergeable"] == "UNKNOWN":
            reason = "GitHub is still checking whether it merges cleanly"
        elif state == "BLOCKED":
            if pr["viewerCanMergeAsAdmin"]:
                as_admin_only = True
            else:
                reason = "blocked by branch protection"
        elif state == "BEHIND":
            reason = "branch is behind its base"
        elif state not in ("CLEAN", "UNSTABLE", "HAS_HOOKS"):
            reason = f"merge state is {state.lower()}"
        if pr["autoMergeRequest"] is not None:
            auto_merge = AutoMergeStatus.ENABLED
        elif pr["mergeable"] == "MERGEABLE" and pr["viewerCanEnableAutoMerge"]:
            auto_merge = AutoMergeStatus.AVAILABLE
        else:
            auto_merge = AutoMergeStatus.UNAVAILABLE
        return MergeStatus(
            head_revision=sha_to_revid(pr["headRefOid"]),
            mergeable=reason is None,
            as_admin_only=as_admin_only,
            reason=reason,
            auto_merge=auto_merge,
        )

    def get_author(self):
        """Return the login of who opened this pull request, or None."""
        user = self._pr.get("user")
        if user is None:
            return None
        return user["login"]

    def get_labels(self):
        """Return the names of the labels attached to this pull request."""
        return [label["name"] for label in self._pr["labels"]]

    def _labels_request(self, method, path, body=None, missing_ok=False):
        url = self._pr["issue_url"] + "/labels" + path
        response = self._gh._api_request(method, url, body=body)
        if response.status == 422:
            raise ValidationFailed(json.loads(response.text))
        if missing_ok and response.status == 404:
            return
        if response.status != 200:
            raise UnexpectedHttpStatus(
                url, response.status, headers=response.getheaders()
            )
        # GitHub answers with the labels that are now attached.
        self._pr = {**self._pr, "labels": json.loads(response.text)}

    def add_label(self, name):
        """Attach a label to this pull request, creating it if necessary."""
        self._labels_request("POST", "", json.dumps({"labels": [name]}).encode("utf-8"))

    def remove_label(self, name):
        """Remove a label from this pull request.

        Silently succeeds if the label is not attached.
        """
        self._labels_request("DELETE", "/" + urlutils.quote(name, ""), missing_ok=True)

    def get_merged_by(self):
        """Get the username who merged this pull request.

        Returns:
            The GitHub username of the person who merged the pull request,
            or None if the pull request hasn't been merged.
        """
        merged_by = self._pr.get("merged_by")
        if merged_by is None:
            return None
        return merged_by["login"]

    def get_merged_at(self):
        """Get the timestamp when this pull request was merged.

        Returns:
            A datetime object representing when the pull request was merged,
            or None if the pull request hasn't been merged.
        """
        merged_at = self._pr.get("merged_at")
        if merged_at is None:
            return None
        return parse_timestring(merged_at)

    def is_work_in_progress(self):
        """Check whether this pull request is a draft."""
        return self._pr["draft"]

    def get_created_at(self):
        """Return when this pull request was created."""
        return parse_timestring(self._pr["created_at"])

    def get_updated_at(self):
        """Return when this pull request was last updated."""
        return parse_timestring(self._pr["updated_at"])

    def post_comment(self, body):
        """Post a comment on this pull request.

        Args:
            body: The comment text to post.

        Raises:
            ValidationFailed: If GitHub returns a 422 status (validation error).
            UnexpectedHttpStatus: If GitHub returns an unexpected status code.
        """
        data = {"body": body}
        response = self._gh._api_request(
            "POST", self._pr["comments_url"], body=json.dumps(data).encode("utf-8")
        )
        if response.status == 422:
            raise ValidationFailed(json.loads(response.text))
        if response.status != 201:
            raise UnexpectedHttpStatus(
                self._pr["comments_url"], response.status, headers=response.getheaders()
            )
        json.loads(response.text)

    def get_diff(self):
        """Get the diff of this pull request as GitHub shows it.

        Raises:
            UnexpectedHttpStatus: If GitHub refuses, e.g. because the diff is
                too large.
        """
        response = self._gh._api_request(
            "GET", self._pr["url"], headers={"Accept": "application/vnd.github.diff"}
        )
        if response.status != 200:
            raise UnexpectedHttpStatus(
                self._pr["url"], response.status, headers=response.getheaders()
            )
        return response.data

    def get_diff_refs(self):
        """Get the revisions the diff of this pull request is made from.

        The pull request is refreshed first. The start revision is the head
        of the target branch as GitHub last saw it; the merge base comes from
        comparing it with the head.
        """
        response = self._gh._api_request("GET", self._pr["url"])
        if response.status != 200:
            raise UnexpectedHttpStatus(
                self._pr["url"], response.status, headers=response.getheaders()
            )
        self._pr = json.loads(response.text)
        head_sha = self._pr["head"]["sha"]
        start_sha = self._pr["base"]["sha"]
        path = f"{self._pr['base']['repo']['url']}/compare/{start_sha}...{head_sha}?per_page=1"
        response = self._gh._api_request("GET", path)
        if response.status != 200:
            raise UnexpectedHttpStatus(
                path, response.status, headers=response.getheaders()
            )
        base_sha = json.loads(response.text)["merge_base_commit"]["sha"]
        from ...git.mapping import sha_to_revid

        return DiffRefs(
            head_revision=sha_to_revid(head_sha),
            base_revision=sha_to_revid(base_sha),
            start_revision=sha_to_revid(start_sha),
        )

    def iter_events(self):
        """Return the events in the history of this pull request.

        Regular commits are dated by their commit date, as GitHub does not
        record who pushed them and when. Force-pushes come through
        HeadRefForcePushedEvent, which does.

        Returns:
            List of ProposalEvent objects, oldest first.
        """
        owner, name, number = parse_github_pr_url(self.url)
        events = []
        cursor = None
        while True:
            data = self._gh._graphql_request(
                _TIMELINE_QUERY,
                owner=owner,
                name=name,
                number=number,
                cursor=cursor,
            )
            repo = data["repository"]
            if repo is None or repo["pullRequest"] is None:
                raise NoSuchProject(f"{owner}/{name}#{number}")
            items = repo["pullRequest"]["timelineItems"]
            for item in items["nodes"]:
                event = _timeline_event(item)
                if event is not None:
                    events.append(event)
            if not items["pageInfo"]["hasNextPage"]:
                break
            cursor = items["pageInfo"]["endCursor"]
        events.sort(key=lambda event: event.timestamp)
        return events

    def get_file_text(self, path, revision):
        """Return the contents of a file at a revision, via the GitHub API.

        The heads of pull requests from forks can be read from the target
        repository as well.
        """
        from ...git.mapping import default_mapping

        sha, _mapping = default_mapping.revision_id_bzr_to_foreign(revision)
        api_path = "repos/{}/contents/{}?ref={}".format(
            self._pr["base"]["repo"]["full_name"],
            urlutils.quote(path),
            sha.decode("ascii"),
        )
        response = self._gh._api_request(
            "GET", api_path, headers={"Accept": "application/vnd.github.raw+json"}
        )
        if response.status == 404:
            raise NoSuchFile(path)
        if response.status != 200:
            raise UnexpectedHttpStatus(
                api_path, response.status, headers=response.getheaders()
            )
        return response.data

    def iter_comments(self):
        """Iterate over the comments on this pull request as a whole.

        Review comments on lines of the diff are not included.
        """
        for page in self._gh._list_paged(
            self._pr["comments_url"], per_page=DEFAULT_PER_PAGE
        ):
            for comment in page:
                yield ProposalComment(
                    author=_login(comment["user"]),
                    body=comment["body"],
                    created_at=parse_timestring(comment["created_at"]),
                    url=comment["html_url"],
                )

    def iter_reviews(self):
        """Iterate over the submitted reviews of this pull request.

        Pending reviews, which have not been submitted yet, are skipped.
        """
        for page in self._gh._list_paged(
            self._pr["url"] + "/reviews", per_page=DEFAULT_PER_PAGE
        ):
            for review in page:
                if review["state"] == "PENDING":
                    continue
                commit_id = review["commit_id"]
                yield ProposalReview(
                    author=_login(review["user"]),
                    verdict=REVIEW_VERDICTS[review["state"]],
                    body=review["body"] or None,
                    submitted_at=parse_timestring(review["submitted_at"]),
                    revision=sha_to_revid(commit_id) if commit_id else None,
                    url=review["html_url"],
                )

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

        The comments go into a pending review, the replies are added to it
        and it is then submitted. If any step after creating the pending
        review fails, the pending review is deleted, since GitHub allows only
        one per user.

        The pull request is refreshed to check its head, and this replaces
        the cached state on ``self._pr`` as a side effect.

        Returns:
            URL of the review.
        """
        from ...git.mapping import default_mapping

        check_review(body, comments, replies, outcome)
        head_sha = default_mapping.revision_id_bzr_to_foreign(revision)[0].decode(
            "ascii"
        )
        self._refresh()
        actual = default_mapping.revision_id_foreign_to_bzr(
            self._pr["head"]["sha"].encode("ascii")
        )
        if actual != revision:
            raise HeadChanged(revision, actual)
        threads = [
            {
                "path": c.path,
                "line": c.line,
                "side": "LEFT" if c.side == DiffSide.OLD else "RIGHT",
                "body": c.body,
            }
            for c in comments
        ]
        data = self._gh._graphql_request(
            """
mutation ($pull: ID!, $commit: GitObjectID!, $threads: [DraftPullRequestReviewThread]) {
  addPullRequestReview(input: {pullRequestId: $pull, commitOID: $commit, threads: $threads}) {
    pullRequestReview { id }
  }
}
""",
            pull=self._pr["node_id"],
            commit=head_sha,
            threads=threads,
        )
        review_id = data["addPullRequestReview"]["pullRequestReview"]["id"]
        try:
            for reply in replies:
                self._gh._graphql_request(
                    """
mutation ($review: ID!, $thread: ID!, $text: String!) {
  addPullRequestReviewThreadReply(input: {
    pullRequestReviewId: $review, pullRequestReviewThreadId: $thread, body: $text
  }) { comment { id } }
}
""",
                    review=review_id,
                    thread=reply.thread_id,
                    text=reply.body,
                )
            data = self._gh._graphql_request(
                """
mutation ($review: ID!, $event: PullRequestReviewEvent!, $text: String) {
  submitPullRequestReview(input: {pullRequestReviewId: $review, event: $event, body: $text}) {
    pullRequestReview { url }
  }
}
""",
                review=review_id,
                event={
                    ReviewOutcome.COMMENT: "COMMENT",
                    ReviewOutcome.APPROVE: "APPROVE",
                    ReviewOutcome.REQUEST_CHANGES: "REQUEST_CHANGES",
                }[outcome],
                text=body,
            )
        except BaseException:
            # BaseException so that Ctrl-C still cleans up the pending
            # review, which would otherwise block further ones.
            try:
                self._gh._graphql_request(
                    """
mutation ($review: ID!) {
  deletePullRequestReview(input: {pullRequestReviewId: $review}) { clientMutationId }
}
""",
                    review=review_id,
                )
            except Exception:
                mutter("failed to delete pending review %s", review_id)
            raise
        return data["submitPullRequestReview"]["pullRequestReview"]["url"]


def _actor_fields(actor):
    """ProposalEvent fields for a GraphQL actor."""
    if actor is None:
        return {"actor": None}
    if actor["__typename"] == "Bot":
        # GraphQL leaves off the "[bot]" suffix that REST logins have.
        return {"actor": f"{actor['login']}[bot]", "actor_is_bot": True}
    return {"actor": actor["login"]}


def _timeline_event(item):
    """Convert a GraphQL pull request timeline item to a ProposalEvent.

    Returns:
        A ProposalEvent, or None for reviews that do not record an event
        (pending or dismissed).
    """
    kind = item["__typename"]
    if kind == "IssueComment":
        return ProposalEvent(
            kind=ProposalEventKind.COMMENT,
            timestamp=parse_timestring(item["createdAt"]),
            **_actor_fields(item["author"]),
        )
    if kind == "PullRequestReview":
        if item["state"] == "PENDING" or item["submittedAt"] is None:
            return None
        event_kind = _REVIEW_EVENT_KINDS[item["state"]]
        if event_kind is None:
            return None
        commit = item["commit"]
        return ProposalEvent(
            kind=event_kind,
            timestamp=parse_timestring(item["submittedAt"]),
            revision=sha_to_revid(commit["oid"]) if commit else None,
            **_actor_fields(item["author"]),
        )
    if kind == "PullRequestCommit":
        return ProposalEvent(
            kind=ProposalEventKind.PUSH,
            actor=None,
            timestamp=parse_timestring(item["commit"]["committedDate"]),
            revision=sha_to_revid(item["commit"]["oid"]),
        )
    if kind == "HeadRefForcePushedEvent":
        after = item["afterCommit"]
        return ProposalEvent(
            kind=ProposalEventKind.PUSH,
            timestamp=parse_timestring(item["createdAt"]),
            revision=sha_to_revid(after["oid"]) if after else None,
            **_actor_fields(item["actor"]),
        )
    raise ValueError(f"unexpected timeline item {kind}")


def parse_github_url(url):
    """Parse a GitHub repository URL to extract owner and repository name.

    Args:
        url: The GitHub repository URL to parse.

    Returns:
        A tuple of (owner, repo_name) extracted from the URL.

    Raises:
        NotGitHubUrl: If the URL is not a valid GitHub URL.

    Example:
        >>> parse_github_url("https://github.com/owner/repo.git")
        ('owner', 'repo')
    """
    (_scheme, _user, _password, host, _port, path) = urlutils.parse_url(url)
    if host != GITHUB_HOST:
        raise NotGitHubUrl(url)
    (owner, repo_name) = path.strip("/").split("/")
    if repo_name.endswith(".git"):
        repo_name = repo_name[:-4]
    return owner, repo_name


def parse_github_branch_url(branch):
    """Parse a GitHub branch URL to extract owner, repository name, and branch name.

    Args:
        branch: A branch object with user_url and name attributes.

    Returns:
        A tuple of (owner, repo_name, branch_name) extracted from the branch.

    Raises:
        NotGitHubUrl: If the branch URL is not a valid GitHub URL.
    """
    url = urlutils.strip_segment_parameters(branch.user_url)
    owner, repo_name = parse_github_url(url)
    return owner, repo_name, branch.name


def parse_github_pr_url(url):
    """Parse a GitHub pull request URL to extract owner, repository name, and PR ID.

    Args:
        url: The GitHub pull request URL to parse.

    Returns:
        A tuple of (owner, repo_name, pr_id) extracted from the URL.

    Raises:
        NotGitHubUrl: If the URL is not a valid GitHub URL.
        ValueError: If the URL is not a valid pull request URL format.

    Example:
        >>> parse_github_pr_url("https://github.com/owner/repo/pull/123")
        ('owner', 'repo', 123)
    """
    (_scheme, _user, _password, host, _port, path) = urlutils.parse_url(url)
    if host != GITHUB_HOST:
        raise NotGitHubUrl(url)
    try:
        (owner, repo_name, pull, pr_id) = path.strip("/").split("/")
    except IndexError as e:
        raise ValueError("Not a PR URL") from e

    if pull != "pull":
        raise ValueError("Not a PR URL")

    return (owner, repo_name, int(pr_id))


def github_url_to_bzr_url(url, branch_name):
    """Convert a GitHub URL to a Breezy-compatible URL.

    Args:
        url: The GitHub repository URL.
        branch_name: The name of the branch.

    Returns:
        A Breezy-compatible URL for the specified branch.
    """
    return git_url_to_bzr_url(url, branch_name)


def strip_optional(url):
    """Strip optional URL template parameters from a GitHub API URL.

    GitHub API URLs often contain template parameters like {/key}.
    This function removes everything from the first '{' onward.

    Args:
        url: The URL to strip template parameters from.

    Returns:
        The URL with template parameters removed.

    Example:
        >>> strip_optional("https://api.github.com/repos/owner/repo/pulls{/number}")
        'https://api.github.com/repos/owner/repo/pulls'
    """
    return url.split("{")[0]


class _LazyDict(dict):
    """A dictionary that lazily loads additional data on first access.

    This class is used to represent GitHub API objects that have partial data
    initially but can load complete data when needed. This allows for efficient
    handling of API responses that may not contain all fields by default.
    """

    def __init__(self, base, load_fn):
        """Initialize a lazy dictionary.

        Args:
            base: The initial dictionary data.
            load_fn: A callable that returns additional data to load.
        """
        self._load_fn = load_fn
        super().update(base)

    def _load_full(self):
        """Load the full data set and disable further lazy loading."""
        if self._load_fn is None:
            return
        super().update(self._load_fn())
        self._load_fn = None

    def __getitem__(self, key):
        """Get an item, loading full data if the key is not found initially.

        Args:
            key: The dictionary key to retrieve.

        Returns:
            The value associated with the key.

        Raises:
            KeyError: If the key is not found even after loading full data.
        """
        if self._load_fn is not None:
            try:
                return super().__getitem__(key)
            except KeyError:
                self._load_full()
        return super().__getitem__(key)

    def items(self):
        """Return dictionary items, ensuring full data is loaded first.

        Returns:
            A view of the dictionary's key-value pairs.
        """
        self._load_full()
        return super().items()

    def keys(self):
        """Return dictionary keys, ensuring full data is loaded first.

        Returns:
            A view of the dictionary's keys.
        """
        self._load_full()
        return super().keys()

    def values(self):
        """Return dictionary values, ensuring full data is loaded first.

        Returns:
            A view of the dictionary's values.
        """
        self._load_full()
        return super().values()

    def __contains__(self, key):
        """Check if a key exists, loading full data if not found initially.

        Args:
            key: The key to check for.

        Returns:
            True if the key exists, False otherwise.
        """
        if super().__contains__(key):
            return True
        if self._load_fn is not None:
            self._load_full()
            return super().__contains__(key)
        return False

    def __delitem__(self, name):
        """Delete an item from the dictionary.

        This operation is not supported for lazy dictionaries.

        Raises:
            NotImplementedError: Always raised as deletion is not supported.
        """
        raise NotImplementedError

    def __setitem__(self, name, value):
        """Set an item in the dictionary.

        This operation is not supported for lazy dictionaries.

        Raises:
            NotImplementedError: Always raised as item assignment is not supported.
        """
        raise NotImplementedError

    def get(self, name, default=None):
        """Get a value with a default, loading full data if key not found initially.

        Args:
            name: The key to retrieve.
            default: The default value if the key is not found.

        Returns:
            The value associated with the key, or the default value.
        """
        if not super().__contains__(name):
            self._load_full()
        return super().get(name, default)

    def pop(self):
        """Remove and return an item from the dictionary.

        This operation is not supported for lazy dictionaries.

        Raises:
            NotImplementedError: Always raised as pop is not supported.
        """
        raise NotImplementedError

    def popitem(self):
        """Remove and return an arbitrary key-value pair from the dictionary.

        This operation is not supported for lazy dictionaries.

        Raises:
            NotImplementedError: Always raised as popitem is not supported.
        """
        raise NotImplementedError

    def clear(self):
        """Remove all items from the dictionary.

        This operation is not supported for lazy dictionaries.

        Raises:
            NotImplementedError: Always raised as clear is not supported.
        """
        raise NotImplementedError


class GraphqlErrors(Exception):
    """Exception raised when GitHub GraphQL API returns errors.

    This exception is used to encapsulate GraphQL-specific errors
    returned by GitHub's GraphQL API.
    """

    def __init__(self, errors):
        """Initialize the GraphqlErrors exception.

        Args:
            errors: A list of error objects from the GraphQL API response.
        """
        self.errors = errors


class GitHub(Forge):
    """GitHub forge implementation for Breezy.

    This class provides integration with GitHub's API, allowing Breezy to interact
    with GitHub repositories, pull requests, and other GitHub-specific features.

    Attributes:
        name: The name identifier for this forge type.
        supports_merge_proposal_labels: Indicates support for pull request labels.
        supports_merge_proposal_commit_message: Indicates if custom commit messages are supported.
        supports_merge_proposal_title: Indicates support for pull request titles.
        supports_allow_collaboration: Indicates support for maintainer collaboration.
        merge_proposal_description_format: The format used for pull request descriptions.
    """

    name = "github"

    supports_merge_proposal_labels = True
    supports_merge_proposal_commit_message = False
    supports_merge_proposal_title = True
    supports_allow_collaboration = True
    merge_proposal_description_format = "markdown"

    def __repr__(self):
        """Return a string representation of the GitHub forge.

        Returns:
            A string representation of this GitHub forge instance.
        """
        return "GitHub()"

    def _graphql_request(self, body, **kwargs):
        """Make a GraphQL request to GitHub's API.

        Args:
            body: The GraphQL query string.
            **kwargs: Variables to include in the GraphQL request.

        Returns:
            The 'data' portion of the GraphQL response.

        Raises:
            UnexpectedHttpStatus: If the request returns a non-200 status.
            GraphqlErrors: If the GraphQL response contains errors.
        """
        headers = {}
        if self._token:
            headers["Authorization"] = f"token {self._token}"
        url = urlutils.join(self.transport.base, "graphql")
        response = self.transport.request(
            "POST",
            url,
            headers=headers,
            body=json.dumps(
                {
                    "query": body,
                    "variables": kwargs,
                }
            ).encode("utf-8"),
        )
        if response.status != 200:
            raise UnexpectedHttpStatus(
                url, response.status, headers=response.getheaders()
            )
        data = json.loads(response.text)
        if data.get("errors"):
            raise GraphqlErrors(data.get("errors"))
        return data["data"]

    def _api_url(self, path):
        """Construct the full API URL for a given path."""
        return urlutils.join(self.transport.base, path)

    def _api_request(self, method, path, body=None, headers=None):
        """Make a REST API request to GitHub's API.

        Args:
            method: The HTTP method (GET, POST, PATCH, DELETE, etc.).
            path: The API path relative to the base API URL.
            body: Optional request body data.
            headers: Optional headers, overriding the defaults.

        Returns:
            The HTTP response object.

        Raises:
            GitHubLoginRequired: If the request requires authentication and
                               the user is not logged in or token is invalid.
            UnexpectedHttpStatus: For other HTTP errors.
        """
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/vnd.github.v3+json",
            **(headers or {}),
        }
        if self._token:
            headers["Authorization"] = f"token {self._token}"
        try:
            response = self.transport.request(
                method,
                self._api_url(path),
                headers=headers,
                body=body,
                retries=3,
            )
        except UnexpectedHttpStatus as e:
            if e.code == 401:
                raise GitHubLoginRequired(self.base_url) from e
            else:
                raise
        if response.status == 401:
            raise GitHubLoginRequired(self.base_url)
        return response

    def _get_repo(self, owner, repo):
        """Get repository information from GitHub's API.

        Args:
            owner: The repository owner (user or organization).
            repo: The repository name.

        Returns:
            A dictionary containing the repository information from GitHub's API.

        Raises:
            NoSuchProject: If the repository doesn't exist or is not accessible.
            UnexpectedHttpStatus: For other HTTP errors.
        """
        path = f"repos/{owner}/{repo}"
        url = self._api_url(path)
        response = self._api_request("GET", path)
        if response.status == 404:
            raise NoSuchProject(path)
        if response.status == 200:
            return json.loads(response.text)
        raise UnexpectedHttpStatus(url, response.status, headers=response.getheaders())

    def _get_repo_pulls(self, path, head=None, state=None):
        """Get pull requests for a repository.

        Args:
            path: The API path for the repository's pulls endpoint.
            head: Optional filter by head branch name.
            state: Optional filter by pull request state (open, closed, all).

        Returns:
            A list of pull request objects from GitHub's API.

        Raises:
            NoSuchProject: If the repository doesn't exist or is not accessible.
            UnexpectedHttpStatus: For other HTTP errors.
        """
        path = path + "?"
        params = {}
        if head is not None:
            params["head"] = head
        if state is not None:
            params["state"] = state
        path += "&".join([f"{k}={urlutils.quote(v)}" for k, v in params.items()])
        url = self._api_url(path)
        response = self._api_request("GET", path)
        if response.status == 404:
            raise NoSuchProject(path)
        if response.status == 200:
            return json.loads(response.text)
        raise UnexpectedHttpStatus(url, response.status, headers=response.getheaders())

    def _create_pull(
        self,
        path,
        title,
        head,
        base,
        body=None,
        labels=None,
        assignee=None,
        draft=False,
        maintainer_can_modify=False,
    ):
        """Create a new pull request via GitHub's API.

        Args:
            path: The API endpoint path for creating the pull request.
            title: The pull request title.
            head: The head branch (source) in format 'owner:branch'.
            base: The base branch (target) name.
            body: Optional pull request description.
            labels: Optional list of label names to apply.
            assignee: Optional username to assign the pull request to.
            draft: Whether to create as a draft pull request.
            maintainer_can_modify: Whether to allow maintainer modifications.

        Returns:
            A dictionary containing the created pull request data from GitHub's API.

        Raises:
            PermissionDenied: If the user lacks permission to create the pull request.
            ValidationFailed: If GitHub returns validation errors.
            UnexpectedHttpStatus: For other HTTP errors.
        """
        data = {
            "title": title,
            "head": head,
            "base": base,
            "draft": draft,
            "maintainer_can_modify": maintainer_can_modify,
        }
        if labels is not None:
            data["labels"] = labels
        if assignee is not None:
            data["assignee"] = assignee
        if body:
            data["body"] = body

        url = self._api_url(path)
        response = self._api_request("POST", url, body=json.dumps(data).encode("utf-8"))
        if response.status == 403:
            raise PermissionDenied(path, response.text)
        if response.status == 422:
            raise ValidationFailed(json.loads(response.text))
        if response.status != 201:
            raise UnexpectedHttpStatus(
                url, response.status, headers=response.getheaders()
            )
        return json.loads(response.text)

    def _get_user_by_email(self, email):
        """Find a GitHub user by their email address.

        Args:
            email: The email address to search for.

        Returns:
            A dictionary containing user information from GitHub's API.

        Raises:
            KeyError: If no user is found with the given email.
            ValueError: If multiple users are found with the same email.
            UnexpectedHttpStatus: If the API request fails.
        """
        path = f"search/users?q={email}+in:email"
        url = self._api_url(path)
        response = self._api_request("GET", path)
        if response.status != 200:
            raise UnexpectedHttpStatus(
                url, response.status, headers=response.getheaders()
            )
        ret = json.loads(response.text)
        if ret["total_count"] == 0:
            raise KeyError(f"no user with email {email}")
        elif ret["total_count"] > 1:
            raise ValueError(f"more than one result for email {email}")
        return ret["items"][0]

    def _get_user(self, username=None):
        """Get user information from GitHub's API.

        Args:
            username: Optional username. If None, gets the authenticated user's info.

        Returns:
            A dictionary containing user information from GitHub's API.

        Raises:
            UnexpectedHttpStatus: If the API request fails.
        """
        path = f"users/{username}" if username else "user"
        url = self._api_url(path)
        response = self._api_request("GET", path)
        if response.status != 200:
            raise UnexpectedHttpStatus(
                url, response.status, headers=response.getheaders()
            )
        return json.loads(response.text)

    def _get_organization(self, name):
        """Get organization information from GitHub's API.

        Args:
            name: The organization name.

        Returns:
            A dictionary containing organization information from GitHub's API.

        Raises:
            UnexpectedHttpStatus: If the API request fails.
        """
        path = f"orgs/{name}"
        url = self._api_url(path)
        response = self._api_request("GET", path)
        if response.status != 200:
            raise UnexpectedHttpStatus(
                url, response.status, headers=response.getheaders()
            )
        return json.loads(response.text)

    def _list_paged(self, path, parameters=None, per_page=None):
        """Make paginated requests to GitHub's API.

        Args:
            path: The API endpoint path.
            parameters: Optional dictionary of query parameters.
            per_page: Optional number of items per page.

        Yields:
            Each page of results as returned by GitHub's API.

        Raises:
            UnexpectedHttpStatus: If any API request fails.
        """
        parameters = {} if parameters is None else dict(parameters.items())
        if per_page:
            parameters["per_page"] = str(per_page)
        page = 1
        url = self._api_url(path)
        while path:
            parameters["page"] = str(page)
            response = self._api_request(
                "GET",
                url
                + "?"
                + "&".join(
                    [f"{k}={urlutils.quote(v)}" for (k, v) in parameters.items()]
                ),
            )
            if response.status != 200:
                raise UnexpectedHttpStatus(
                    url, response.status, headers=response.getheaders()
                )
            data = json.loads(response.text)
            if not data:
                break
            yield data
            page += 1

    def _search_issues(self, query):
        """Search for issues/pull requests using GitHub's search API.

        Args:
            query: The search query string.

        Yields:
            Individual issue/pull request objects from the search results.
        """
        path = "search/issues"
        for page in self._list_paged(path, {"q": query}, per_page=DEFAULT_PER_PAGE):
            if not page["items"]:
                break
            yield from page["items"]

    def _create_fork(self, path, owner=None):
        """Create a fork of a repository.

        Args:
            path: The API endpoint path for creating the fork.
            owner: Optional organization to create the fork under.
                  If None, creates under the current user.

        Returns:
            A dictionary containing the created fork information from GitHub's API.

        Raises:
            UnexpectedHttpStatus: If the API request fails.
        """
        if owner and owner != self.current_user["login"]:
            path += f"?organization={owner}"
        url = self._api_url(path)
        response = self._api_request("POST", path)
        if response.status != 202:
            raise UnexpectedHttpStatus(
                url, response.status, headers=response.getheaders()
            )
        return json.loads(response.text)

    @property
    def base_url(self):
        """The base web URL for GitHub.

        Returns:
            The GitHub web URL (https://github.com).
        """
        return WEB_GITHUB_URL

    def __init__(self, transport):
        """Initialize the GitHub forge.

        Args:
            transport: The transport object for making HTTP requests to GitHub's API.
        """
        self._token = retrieve_github_token()
        if self._token is None:
            note("Accessing GitHub anonymously. To log in, run 'brz gh-login'.")
        self.transport = transport
        self._current_user = None

    @property
    def current_user(self):
        """Get information about the currently authenticated user.

        Returns:
            A dictionary containing the current user's information from GitHub's API.
            The result is cached after the first request.
        """
        if self._current_user is None:
            self._current_user = self._get_user()
        return self._current_user

    def publish_derived(
        self,
        local_branch,
        base_branch,
        name,
        project=None,
        owner=None,
        revision_id=None,
        overwrite=False,
        allow_lossy=True,
        tag_selector=None,
    ):
        """Publish a derived branch to GitHub, creating a fork if necessary.

        Args:
            local_branch: The local branch to publish.
            base_branch: The base branch this is derived from.
            name: The name for the published branch.
            project: Optional project name. If None, uses the base project name.
            owner: Optional owner. If None, uses the current user.
            revision_id: Optional specific revision to publish.
            overwrite: Whether to overwrite the remote branch if it exists.
            allow_lossy: Whether to allow lossy pushes if roundtrip fails.
            tag_selector: Optional function to select which tags to push.

        Returns:
            A tuple of (remote_branch, public_branch_url) for the published branch.

        Raises:
            NoRoundtrippingSupport: If lossy pushing is needed but not allowed.
        """
        if tag_selector is None:

            def tag_selector(t):
                return False

        base_owner, base_project, _base_branch_name = parse_github_branch_url(
            base_branch
        )
        base_repo = self._get_repo(base_owner, base_project)
        if owner is None:
            owner = self.current_user["login"]
        if project is None:
            project = base_repo["name"]
        try:
            remote_repo = self._get_repo(owner, project)
        except NoSuchProject:
            base_repo = self._get_repo(base_owner, base_project)
            remote_repo = self._create_fork(base_repo["forks_url"], owner)
            note(
                gettext("Forking new repository %s from %s")
                % (remote_repo["html_url"], base_repo["html_url"])
            )
        else:
            note(gettext("Reusing existing repository %s") % remote_repo["html_url"])
        remote_dir = controldir.ControlDir.open(
            git_url_to_bzr_url(remote_repo["ssh_url"])
        )
        try:
            push_result = remote_dir.push_branch(
                local_branch,
                revision_id=revision_id,
                overwrite=overwrite,
                name=name,
                tag_selector=tag_selector,
            )
        except errors.NoRoundtrippingSupport:
            if not allow_lossy:
                raise
            push_result = remote_dir.push_branch(
                local_branch,
                revision_id=revision_id,
                overwrite=overwrite,
                name=name,
                lossy=True,
                tag_selector=tag_selector,
            )
        return push_result.target_branch, github_url_to_bzr_url(
            remote_repo["clone_url"], name
        )

    def get_push_url(self, branch):
        """Get the push URL for a branch.

        Args:
            branch: A branch object to get the push URL for.

        Returns:
            The SSH URL suitable for pushing to the branch.
        """
        owner, project, branch_name = parse_github_branch_url(branch)
        repo = self._get_repo(owner, project)
        return github_url_to_bzr_url(repo["ssh_url"], branch_name)

    def get_web_url(self, branch):
        """Get the web URL for a branch.

        Args:
            branch: A branch object to get the web URL for.

        Returns:
            The GitHub web URL for viewing the branch or repository.
        """
        owner, project, branch_name = parse_github_branch_url(branch)
        repo = self._get_repo(owner, project)
        if branch_name:
            # TODO(jelmer): Don't hardcode this
            return repo["html_url"] + "/tree/" + branch_name
        else:
            return repo["html_url"]

    def get_derived_branch(
        self, base_branch, name, project=None, owner=None, preferred_schemes=None
    ):
        """Get a derived branch from a GitHub repository.

        Args:
            base_branch: The base branch to derive from.
            name: The derived branch name.
            project: Optional project name. If None, uses the base project name.
            owner: Optional owner. If None, uses the current user.
            preferred_schemes: Optional list of preferred URL schemes.

        Returns:
            A Branch object for the derived branch.

        Raises:
            NotBranchError: If the derived repository doesn't exist.
        """
        base_owner, base_project, _base_branch_name = parse_github_branch_url(
            base_branch
        )
        base_repo = self._get_repo(base_owner, base_project)
        if owner is None:
            owner = self.current_user["login"]
        if project is None:
            project = base_repo["name"]
        try:
            remote_repo = self._get_repo(owner, project)
        except NoSuchProject as e:
            raise errors.NotBranchError(f"{WEB_GITHUB_URL}/{owner}/{project}") from e
        if preferred_schemes is None:
            preferred_schemes = DEFAULT_PREFERRED_SCHEMES
        for scheme in preferred_schemes:
            if scheme in SCHEME_FIELD_MAP:
                github_url = remote_repo[SCHEME_FIELD_MAP[scheme]]
                break
        else:
            raise AssertionError
        full_url = github_url_to_bzr_url(github_url, name)
        return _mod_branch.Branch.open(full_url)

    def get_proposer(self, source_branch, target_branch):
        """Get a merge proposal builder for creating pull requests.

        Args:
            source_branch: The source branch for the merge proposal.
            target_branch: The target branch for the merge proposal.

        Returns:
            A GitHubMergeProposalBuilder instance for creating pull requests.
        """
        return GitHubMergeProposalBuilder(self, source_branch, target_branch)

    def iter_proposals(self, source_branch, target_branch, status="open"):
        """Iterate over pull requests between specific source and target branches.

        Args:
            source_branch: The source branch to filter by.
            target_branch: The target branch to filter by.
            status: The status filter ('open', 'closed', 'merged', or 'all').

        Yields:
            GitHubMergeProposal instances matching the criteria.
        """
        (source_owner, source_repo_name, source_branch_name) = parse_github_branch_url(
            source_branch
        )
        (target_owner, target_repo_name, target_branch_name) = parse_github_branch_url(
            target_branch
        )
        target_repo = self._get_repo(target_owner, target_repo_name)
        state = {"open": "open", "merged": "closed", "closed": "closed", "all": "all"}
        pulls = self._get_repo_pulls(
            strip_optional(target_repo["pulls_url"]),
            head=target_branch_name,
            state=state[status],
        )
        for pull in pulls:
            if (status == "closed" and pull["merged"]) or (
                status == "merged" and not pull["merged"]
            ):
                continue
            if pull["head"]["ref"] != source_branch_name:
                continue
            if pull["head"]["repo"] is None:
                # Repo has gone the way of the dodo
                continue
            if (
                pull["head"]["repo"]["owner"]["login"] != source_owner
                or pull["head"]["repo"]["name"] != source_repo_name
            ):
                continue
            yield GitHubMergeProposal(self, pull)

    def hosts(self, branch):
        """Check if this forge hosts the given branch.

        Args:
            branch: A branch object to check.

        Returns:
            True if this GitHub forge hosts the branch, False otherwise.
        """
        try:
            parse_github_branch_url(branch)
        except NotGitHubUrl:
            return False
        else:
            return True

    @classmethod
    def probe_from_hostname(cls, hostname, possible_transports=None):
        """Probe for GitHub forge support based on hostname.

        Args:
            hostname: The hostname to check for GitHub support.
            possible_transports: Optional list of existing transports to reuse.

        Returns:
            A GitHub forge instance if the hostname is GitHub.

        Raises:
            UnsupportedForge: If the hostname is not GitHub.
        """
        if hostname == GITHUB_HOST:
            transport = get_transport_from_url(
                API_GITHUB_URL, possible_transports=possible_transports
            )
            return cls(transport)
        raise UnsupportedForge(hostname)

    @classmethod
    def probe_from_url(cls, url, possible_transports=None):
        """Probe for GitHub forge support based on URL.

        Args:
            url: The URL to check for GitHub support.
            possible_transports: Optional list of existing transports to reuse.

        Returns:
            A GitHub forge instance if the URL is a GitHub URL.

        Raises:
            UnsupportedForge: If the URL is not a GitHub URL.
        """
        try:
            parse_github_url(url)
        except NotGitHubUrl as e:
            raise UnsupportedForge(url) from e
        transport = get_transport_from_url(
            API_GITHUB_URL, possible_transports=possible_transports
        )
        return cls(transport)

    @classmethod
    def iter_instances(cls):
        """Iterate over available GitHub forge instances.

        Yields:
            GitHub forge instances. Only yields the main github.com instance.
        """
        yield cls(get_transport_from_url(API_GITHUB_URL))

    def _lazy_proposal(self, summary):
        """Create a merge proposal from a summary of a pull request.

        The rest of the pull request is retrieved when it is first needed.

        Args:
            summary: Dictionary with at least the API URL of the pull request
                under "url".
        """
        url = summary["url"]

        def retrieve_full():
            response = self._api_request("GET", url)
            if response.status != 200:
                raise UnexpectedHttpStatus(
                    url, response.status, headers=response.getheaders()
                )
            return json.loads(response.text)

        return GitHubMergeProposal(self, _LazyDict(summary, retrieve_full))

    def _search_summaries(self, qualifiers, status):
        """Search for pull request summaries.

        Args:
            qualifiers: Search qualifiers, e.g. ["author:jelmer"].
            status: The status filter ('open', 'closed', 'merged', or 'all').

        Yields:
            Pull request summary dicts as returned by the search API.
        """
        query = ["is:pr"]
        if status == "open":
            query.append("is:open")
        elif status == "closed":
            query.append("is:unmerged")
            # Also use "is:closed" otherwise unmerged open pull requests are
            # also included.
            query.append("is:closed")
        elif status == "merged":
            query.append("is:merged")
        query.extend(qualifiers)
        for issue in self._search_issues(query=" ".join(query)):
            yield issue["pull_request"]

    def _search_proposals(self, qualifiers, status):
        """Search for pull requests.

        Args:
            qualifiers: Search qualifiers, e.g. ["author:jelmer"].
            status: The status filter ('open', 'closed', 'merged', or 'all').

        Yields:
            GitHubMergeProposal instances.
        """
        for summary in self._search_summaries(qualifiers, status):
            yield self._lazy_proposal(summary)

    def iter_my_proposals(self, status="open", author=None):
        """Iterate over pull requests authored by a user.

        Args:
            status: The status filter ('open', 'closed', 'merged', or 'all').
            author: Optional author username. If None, uses the current authenticated user.

        Yields:
            GitHubMergeProposal instances representing the user's pull requests.
        """
        if author is None:
            author = self.current_user["login"]
        yield from self._search_proposals([f"author:{author}"], status)

    def iter_my_review_requests(self, status="open"):
        """Iterate over pull requests the current user is asked to review.

        This includes review requests for teams the user is a member of.
        Pull requests in archived repositories are left out.
        """
        seen = set()
        for qualifier in ("review-requested:@me", "team-review-requested:@me"):
            for summary in self._search_summaries(
                ["archived:false", qualifier], status
            ):
                if summary["url"] in seen:
                    continue
                seen.add(summary["url"])
                yield self._lazy_proposal(summary)

    def iter_my_reviewed_proposals(self, status="open"):
        """Iterate over pull requests the current user has reviewed.

        Pull requests in archived repositories are left out.
        """
        return self._search_proposals(["archived:false", "reviewed-by:@me"], status)

    def _graphql_paged(self, query, path, items="nodes", cursor=None, **variables):
        """Iterate over a connection in a GraphQL query, following its pages.

        Args:
            query: GraphQL query that takes a $cursor variable.
            path: Keys leading from the result to the connection, which
                must include pageInfo { hasNextPage endCursor }.
            items: Name of the connection field to yield from ("nodes" or
                "edges").
            cursor: Cursor to start after.
            **variables: Other variables for the query.
        """
        while True:
            connection = self._graphql_request(query, cursor=cursor, **variables)
            for key in path:
                connection = connection[key]
                if connection is None:
                    raise KeyError(key)
            yield from connection[items]
            if not connection["pageInfo"]["hasNextPage"]:
                return
            cursor = connection["pageInfo"]["endCursor"]

    def _iter_my_teams(self):
        """Iterate over the teams of the current user as (org, slug)."""
        login = self.current_user["login"]
        for org in self._graphql_paged(
            _ORGANIZATIONS_QUERY, ["viewer", "organizations"]
        ):
            for team in self._graphql_paged(
                _TEAMS_QUERY, ["organization", "teams"], org=org["login"], login=login
            ):
                yield org["login"], team["slug"]

    def _my_repositories(self, exclude):
        """List the repositories the current user maintains.

        These are the repositories the user owns or is a direct collaborator
        on, plus those that teams the user is a member of have write access
        to. Archived repositories are left out.

        Args:
            exclude: Path prefixes of repositories and teams ("org/team") to
                leave out.

        Returns:
            Sorted list of repository names (owner/repo).
        """
        repos = list(
            self._graphql_paged(_OWN_REPOSITORIES_QUERY, ["viewer", "repositories"])
        )
        for org, slug in self._iter_my_teams():
            if under_path_prefix(f"{org}/{slug}", exclude):
                continue
            edges = self._graphql_paged(
                _TEAM_REPOSITORIES_QUERY,
                ["organization", "team", "repositories"],
                items="edges",
                org=org,
                slug=slug,
            )
            repos.extend(
                edge["node"]
                for edge in edges
                if edge["permission"] in ("ADMIN", "MAINTAIN", "WRITE")
            )
        return sorted(
            {
                repo["nameWithOwner"]
                for repo in repos
                if not repo["isArchived"]
                and not under_path_prefix(repo["nameWithOwner"], exclude)
            }
        )

    def _iter_repository_pulls(self, repos, states):
        """Iterate over the pull requests of repositories.

        Args:
            repos: Repository names (owner/repo).
            states: GraphQL pull request states to include.

        Yields:
            Tuples of repository name and pull request node.
        """
        for i in range(0, len(repos), _REPOSITORIES_PER_QUERY):
            batch = repos[i : i + _REPOSITORIES_PER_QUERY]
            params = ["$states: [PullRequestState!]"]
            fields = []
            variables = {"states": states}
            for j, repo in enumerate(batch):
                variables[f"o{j}"], variables[f"n{j}"] = repo.split("/", 1)
                params.append(f"$o{j}: String!, $n{j}: String!")
                fields.append(
                    f"r{j}: repository(owner: $o{j}, name: $n{j}) {{ "
                    f"pullRequests(states: $states, first: 100) {_PULLS_FIELDS} }}"
                )
            query = f"query({', '.join(params)}) {{ {' '.join(fields)} }}"
            data = self._graphql_request(query, **variables)
            for j, repo in enumerate(batch):
                # A repository can disappear between listing and this query.
                if data[f"r{j}"] is None:
                    continue
                pulls = data[f"r{j}"]["pullRequests"]
                for pr in pulls["nodes"]:
                    yield repo, pr
                if not pulls["pageInfo"]["hasNextPage"]:
                    continue
                for pr in self._graphql_paged(
                    _REPOSITORY_PULLS_QUERY,
                    ["repository", "pullRequests"],
                    cursor=pulls["pageInfo"]["endCursor"],
                    owner=variables[f"o{j}"],
                    name=variables[f"n{j}"],
                    states=states,
                ):
                    yield repo, pr

    def iter_proposals_in_my_projects(self, status="open", exclude=()):
        """Iterate over pull requests in repositories the current user maintains.

        These are the repositories the user owns or is a direct collaborator
        on, plus those that teams the user is a member of have write access
        to. Archived repositories are left out.

        The list of repositories is gathered up front, so the first pull
        request is yielded only after all orgs and teams have been walked.

        Args:
            status: The status filter ('open', 'closed', 'merged', or 'all').
            exclude: Path prefixes of repositories ("org", "org/repo") or teams
                ("org/team") to leave out.

        Yields:
            GitHubMergeProposal instances.
        """
        states = {
            "open": ["OPEN"],
            "closed": ["CLOSED"],
            "merged": ["MERGED"],
            "all": ["OPEN", "CLOSED", "MERGED"],
        }[status]
        repos = self._my_repositories(exclude)
        for repo, pr in self._iter_repository_pulls(repos, states):
            api_url = urlutils.join(
                self.transport.base, f"repos/{repo}/pulls/{pr['number']}"
            )
            yield self._lazy_proposal(
                {"url": api_url, "html_url": pr["url"], "number": pr["number"]}
            )

    def get_proposal_by_url(self, url):
        """Get a merge proposal by its GitHub URL.

        Args:
            url: The GitHub pull request URL.

        Returns:
            A GitHubMergeProposal instance representing the pull request.

        Raises:
            UnsupportedForge: If the URL is not a GitHub pull request URL.
            UnexpectedHttpStatus: If the API request fails.
        """
        try:
            (owner, repo, pr_id) = parse_github_pr_url(url)
        except NotGitHubUrl as e:
            raise UnsupportedForge(url) from e
        api_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pr_id}"
        response = self._api_request("GET", api_url)
        if response.status != 200:
            raise UnexpectedHttpStatus(
                api_url, response.status, headers=response.getheaders()
            )
        data = json.loads(response.text)
        return GitHubMergeProposal(self, data)

    def iter_my_forks(self, owner=None):
        """Iterate over repositories that are forks owned by a user.

        Args:
            owner: The owner username. If None, uses the current authenticated user.

        Yields:
            Full repository names (owner/repo) of repositories that are forks.
        """
        path = f"/users/{owner}/repos" if owner else "/user/repos"
        for page in self._list_paged(path, per_page=DEFAULT_PER_PAGE):
            for project in page:
                if not project["fork"]:
                    continue
                yield project["full_name"]

    def delete_project(self, path):
        """Delete a GitHub repository.

        Args:
            path: The repository path in format 'owner/repo'.

        Returns:
            None for successful deletion (204), or parsed JSON for 200 responses.

        Raises:
            NoSuchProject: If the repository doesn't exist.
            UnexpectedHttpStatus: For other HTTP errors.
        """
        path = "repos/" + path
        url = self._api_url(path)
        response = self._api_request("DELETE", url)
        if response.status == 404:
            raise NoSuchProject(path)
        if response.status == 204:
            return
        if response.status == 200:
            return json.loads(response.text)
        raise UnexpectedHttpStatus(url, response.status, headers=response.getheaders())

    def create_project(
        self,
        path,
        *,
        homepage=None,
        private=False,
        has_issues=True,
        has_projects=False,
        has_wiki=False,
        summary=None,
    ):
        """Create a new GitHub repository.

        Args:
            path: The repository path in format 'owner/repo'.
            homepage: Optional homepage URL for the repository.
            private: Whether to create a private repository.
            has_issues: Whether to enable the issues feature.
            has_projects: Whether to enable the projects feature.
            has_wiki: Whether to enable the wiki feature.
            summary: Optional repository description.

        Returns:
            A dictionary containing the created repository information for non-201 responses.

        Raises:
            UnexpectedHttpStatus: If the API request fails with an unexpected status.
        """
        _owner, _name = path.split("/")
        path = "repos"
        data = {
            "name": "name",
            "description": summary,
            "homepage": homepage,
            "private": private,
            "has_issues": has_issues,
            "has_projects": has_projects,
            "has_wiki": has_wiki,
        }
        url = self._api_url(path)
        response = self._api_request("POST", url, body=json.dumps(data).encode("utf-8"))
        if response.status != 201:
            return json.loads(response.text)
        raise UnexpectedHttpStatus(url, response.status, headers=response.getheaders())

    def get_current_user(self):
        """Get the username of the currently authenticated user.

        Returns:
            The GitHub username of the authenticated user, or None if not authenticated.
        """
        if self._token is not None:
            return self.current_user["login"]
        return None

    def get_user_url(self, username):
        """Get the web URL for a GitHub user profile.

        Args:
            username: The GitHub username.

        Returns:
            The GitHub web URL for the user's profile page.
        """
        return urlutils.join(self.base_url, username)


class GitHubMergeProposalBuilder(MergeProposalBuilder):
    """Builder for creating GitHub pull requests (merge proposals).

    This class handles the creation of pull requests on GitHub by gathering
    the necessary information and making the appropriate API calls.
    """

    def __init__(self, gh, source_branch, target_branch):
        """Initialize the merge proposal builder.

        Args:
            gh: The GitHub forge instance.
            source_branch: The source branch for the pull request.
            target_branch: The target branch for the pull request.
        """
        self.gh = gh
        self.source_branch = source_branch
        self.target_branch = target_branch
        (
            self.target_owner,
            self.target_repo_name,
            self.target_branch_name,
        ) = parse_github_branch_url(self.target_branch)
        (
            self.source_owner,
            self.source_repo_name,
            self.source_branch_name,
        ) = parse_github_branch_url(self.source_branch)

    def get_infotext(self):
        """Determine the initial comment for the merge proposal.

        Returns:
            A string containing information about the source and target branches.
        """
        info = []
        info.append(
            "Merge {} into {}:{}\n".format(
                self.source_branch_name, self.target_owner, self.target_branch_name
            )
        )
        info.append(f"Source: {self.source_branch.user_url}\n")
        info.append(f"Target: {self.target_branch.user_url}\n")
        return "".join(info)

    def get_initial_body(self):
        """Get a body for the proposal for the user to modify.

        Returns:
            A str or None. GitHub doesn't provide a default body template,
            so this always returns None.
        """
        return None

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
        """Create a pull request on GitHub.

        Args:
            description: The pull request description/body.
            title: Optional custom title. If None, determined from description.
            reviewers: Optional list of reviewer usernames or email addresses.
            labels: Optional list of label names to apply to the pull request.
            prerequisite_branch: Not supported by GitHub (raises PrerequisiteBranchUnsupported).
            commit_message: Ignored (GitHub doesn't support custom commit messages).
            work_in_progress: Whether to create as a draft pull request.
            allow_collaboration: Whether to allow maintainer modifications.
            delete_source_after_merge: Whether to delete the source branch after merge.

        Returns:
            A GitHubMergeProposal instance representing the created pull request.

        Raises:
            PrerequisiteBranchUnsupported: If prerequisite_branch is provided.
            MergeProposalExists: If a pull request already exists for these branches.
            ValidationFailed: If GitHub returns validation errors.
        """
        if prerequisite_branch is not None:
            raise PrerequisiteBranchUnsupported(self)
        # Note that commit_message is ignored, since github doesn't support it.
        # TODO(jelmer): Probe for right repo name
        if self.target_repo_name.endswith(".git"):
            self.target_repo_name = self.target_repo_name[:-4]
        if title is None:
            title = determine_title(description)
        target_repo = self.gh._get_repo(self.target_owner, self.target_repo_name)
        assignees: list[dict[str, Any]] | None = []
        if reviewers:
            assignees = []
            for reviewer in reviewers:
                if "@" in reviewer:
                    user = self.gh._get_user_by_email(reviewer)
                else:
                    user = self.gh._get_user(reviewer)
                assignees.append(user["login"])
        else:
            assignees = None
        kwargs: dict[str, Any] = {}
        if delete_source_after_merge is not None:
            kwargs["delete_branch_on_merge"] = delete_source_after_merge
        try:
            pull_request = self.gh._create_pull(
                strip_optional(target_repo["pulls_url"]),
                title=title,
                body=description,
                head=f"{self.source_owner}:{self.source_branch_name}",
                base=self.target_branch_name,
                labels=labels,
                assignee=assignees,
                draft=work_in_progress,
                maintainer_can_modify=allow_collaboration,
                **kwargs,
            )
        except ValidationFailed as e:
            # TODO(jelmer): Check the actual error message rather than assuming
            # a merge proposal exists?
            raise MergeProposalExists(self.source_branch.user_url) from e
        return GitHubMergeProposal(self.gh, pull_request)
