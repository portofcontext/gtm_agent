"""Strongly-typed Pydantic output models for gtm_agent tools.

Every tool returns a concrete Pydantic model so MCP code-mode clients
receive a real ``outputSchema`` (object + properties) and can rely on
field names/types when generating code.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# A shared time-range vocabulary every search tool accepts.
# Tools translate this into their native filter (numeric timestamp,
# search qualifier, Slack oldest/latest, etc.).
TimeRange = Literal["hour", "day", "week", "month", "year", "all"]


# ---------------------------------------------------------------------------
# Slack
# ---------------------------------------------------------------------------


class SlackPostMessageOutput(BaseModel):
    ok: bool = Field(description="True when Slack accepted the message")
    channel: str = Field(description="Channel ID the message was posted to")
    ts: str = Field(description="Slack message timestamp (also the message ID)")
    text: str = Field(description="Text that was actually posted")
    permalink: str = Field(default="", description="Permalink to the message, empty if unavailable")
    error: str = Field(default="", description="Slack error code if ok is False")


class SlackMessage(BaseModel):
    ts: str = Field(description="Message timestamp / ID")
    user: str = Field(
        default="", description="User ID of the author, empty for bot/system messages"
    )
    username: str = Field(default="", description="Display name when present")
    text: str = Field(description="Message text body")
    thread_ts: str = Field(default="", description="Parent thread timestamp, empty if not threaded")
    reply_count: int = Field(default=0, description="Number of thread replies")
    type: str = Field(default="message", description="Slack message type")
    subtype: str = Field(
        default="", description="Slack message subtype, empty for regular messages"
    )


class SlackReadMessagesOutput(BaseModel):
    ok: bool = Field(description="True when Slack returned messages")
    channel: str = Field(description="Channel ID that was read")
    messages: list[SlackMessage] = Field(description="Messages in newest-first order")
    count: int = Field(description="Number of messages returned")
    has_more: bool = Field(default=False, description="True if more pages exist beyond this batch")
    oldest: str = Field(default="", description="Unix timestamp filter applied as lower bound")
    latest: str = Field(default="", description="Unix timestamp filter applied as upper bound")
    error: str = Field(default="", description="Slack error code if ok is False")


# ---------------------------------------------------------------------------
# GitHub
# ---------------------------------------------------------------------------


class GitHubRepoResult(BaseModel):
    full_name: str = Field(description="owner/repo")
    description: str = Field(default="", description="Repository description")
    url: str = Field(description="HTML URL of the repository")
    stars: int = Field(description="Star count")
    forks: int = Field(description="Fork count")
    language: str = Field(default="", description="Primary language, empty if unknown")
    created_at: str = Field(description="ISO 8601 creation timestamp")
    updated_at: str = Field(description="ISO 8601 last-update timestamp")


class GitHubIssueResult(BaseModel):
    title: str = Field(description="Issue title")
    url: str = Field(description="HTML URL of the issue")
    repository: str = Field(description="owner/repo derived from the issue URL")
    number: int = Field(description="Issue number")
    state: str = Field(description="open or closed")
    comments: int = Field(description="Comment count")
    created_at: str = Field(description="ISO 8601 creation timestamp")
    updated_at: str = Field(description="ISO 8601 last-update timestamp")
    body_preview: str = Field(default="", description="First 280 characters of the body")


class GitHubPullRequestResult(BaseModel):
    title: str = Field(description="Pull request title")
    url: str = Field(description="HTML URL of the pull request")
    repository: str = Field(description="owner/repo derived from the PR URL")
    number: int = Field(description="Pull request number")
    state: str = Field(description="open or closed")
    draft: bool = Field(default=False, description="True if the PR is in draft state")
    comments: int = Field(description="Review-comment count")
    created_at: str = Field(description="ISO 8601 creation timestamp")
    updated_at: str = Field(description="ISO 8601 last-update timestamp")
    body_preview: str = Field(default="", description="First 280 characters of the body")


class GitHubRepoSearchOutput(BaseModel):
    query: str = Field(description="The keyword query that was searched")
    final_query: str = Field(description="Final GitHub query string sent to the API")
    total_count: int = Field(description="Total repository matches reported by GitHub")
    repositories: list[GitHubRepoResult] = Field(description="Top repository matches")
    incomplete_results: bool = Field(
        default=False,
        description="True if GitHub flagged the result set as incomplete",
    )


class GitHubIssueSearchOutput(BaseModel):
    query: str = Field(description="The keyword query that was searched")
    final_query: str = Field(description="Final GitHub query string sent to the API")
    total_count: int = Field(description="Total issue matches reported by GitHub")
    issues: list[GitHubIssueResult] = Field(description="Top issue matches")
    incomplete_results: bool = Field(
        default=False,
        description="True if GitHub flagged the result set as incomplete",
    )


class GitHubPullRequestSearchOutput(BaseModel):
    query: str = Field(description="The keyword query that was searched")
    final_query: str = Field(description="Final GitHub query string sent to the API")
    total_count: int = Field(description="Total pull-request matches reported by GitHub")
    pull_requests: list[GitHubPullRequestResult] = Field(description="Top pull-request matches")
    incomplete_results: bool = Field(
        default=False,
        description="True if GitHub flagged the result set as incomplete",
    )


# ---------------------------------------------------------------------------
# Hacker News
# ---------------------------------------------------------------------------


class HackerNewsHit(BaseModel):
    object_id: str = Field(description="Algolia object ID, also the HN item ID")
    title: str = Field(description="Story or comment title")
    url: str = Field(
        default="", description="External story URL, empty for Ask HN/Show HN/comments"
    )
    author: str = Field(description="HN username")
    points: int = Field(description="Score (upvotes minus downvotes)")
    num_comments: int = Field(description="Comment count")
    created_at: str = Field(description="ISO 8601 creation timestamp")
    created_at_i: int = Field(description="Unix epoch creation timestamp")
    story_text_preview: str = Field(
        default="", description="First 280 characters of the story text, if any"
    )
    hn_url: str = Field(description="HN discussion URL (news.ycombinator.com/item?id=...)")
    tags: list[str] = Field(
        default_factory=list, description="Algolia tag list (story, comment, ask_hn, ...)"
    )


class HackerNewsSearchOutput(BaseModel):
    query: str = Field(description="Keyword query that was searched")
    total_hits: int = Field(description="Total matches reported by Algolia")
    returned: int = Field(description="Number of hits in this response")
    hits: list[HackerNewsHit] = Field(description="Matched hits ranked by Algolia")
    time_range: TimeRange = Field(description="Time-range filter that was applied")
    sort_by: Literal["relevance", "date"] = Field(description="How results were sorted")


# ---------------------------------------------------------------------------
# Reddit
# ---------------------------------------------------------------------------


class RedditPost(BaseModel):
    id: str = Field(description="Reddit post ID (without t3_ prefix)")
    subreddit: str = Field(description="Subreddit name without the r/ prefix")
    title: str = Field(description="Post title")
    author: str = Field(description="Author username")
    score: int = Field(description="Net upvotes")
    num_comments: int = Field(description="Comment count")
    url: str = Field(description="External link or self-post URL")
    permalink: str = Field(description="Full reddit.com permalink to the discussion")
    created_utc: float = Field(description="Unix epoch creation timestamp")
    is_self: bool = Field(description="True if this is a self/text post")
    selftext_preview: str = Field(default="", description="First 280 characters of selftext if any")
    over_18: bool = Field(default=False, description="NSFW flag")


class RedditSearchOutput(BaseModel):
    query: str = Field(description="Keyword query that was searched")
    subreddit: str = Field(
        default="", description="Subreddit filter applied, empty for all of reddit"
    )
    time_range: TimeRange = Field(description="Time-range filter that was applied")
    sort_by: Literal["relevance", "hot", "top", "new", "comments"] = Field(
        description="Reddit sort that was used"
    )
    returned: int = Field(description="Number of posts returned")
    posts: list[RedditPost] = Field(description="Matched posts")
