#!/usr/bin/env python3
"""gtm_agent MCP server.

Tools for a GTM AI agent:
  - post_slack_message            : post a message to a Slack channel
  - read_slack_messages           : read recent messages from a Slack channel
  - search_github_repositories    : search GitHub repositories by keyword
  - search_github_issues          : search GitHub issues by keyword
  - search_github_pull_requests   : search GitHub pull requests by keyword
  - search_hackernews             : search Hacker News by keyword
  - search_reddit                 : search Reddit by keyword

Every tool accepts a TimeRange filter ("hour"|"day"|"week"|"month"|"year"|"all")
and returns a strongly-typed Pydantic model so MCP code-mode clients receive a
real JSON outputSchema with full property typing.
"""

import sys
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

import httpx
from arcade_mcp_server import Context, MCPApp
from arcade_mcp_server.auth import GitHub, Reddit, Slack
from arcade_mcp_server.metadata import (
    Behavior,
    Classification,
    Operation,
    ServiceDomain,
    ToolMetadata,
)

from gtm_agent.models import (
    GitHubIssueResult,
    GitHubIssueSearchOutput,
    GitHubPullRequestResult,
    GitHubPullRequestSearchOutput,
    GitHubRepoResult,
    GitHubRepoSearchOutput,
    HackerNewsHit,
    HackerNewsSearchOutput,
    RedditPost,
    RedditSearchOutput,
    SlackMessage,
    SlackPostMessageOutput,
    SlackReadMessagesOutput,
    TimeRange,
)

app = MCPApp(name="gtm_agent", version="1.0.0", log_level="INFO")

USER_AGENT = "gtm-agent-mcp-server/1.0"
HTTP_TIMEOUT = 30.0
PREVIEW_CHARS = 280

# All Slack tools target this channel — change here to retarget the agent.
SLACK_CHANNEL = "gtm-signal"

# ---------------------------------------------------------------------------
# Time-range helpers
# ---------------------------------------------------------------------------

_TIME_RANGE_DELTA: dict[TimeRange, timedelta | None] = {
    "hour": timedelta(hours=1),
    "day": timedelta(days=1),
    "week": timedelta(days=7),
    "month": timedelta(days=30),
    "year": timedelta(days=365),
    "all": None,
}


def _time_range_since(time_range: TimeRange) -> datetime | None:
    """Return the UTC datetime cutoff for a TimeRange, or None for 'all'."""
    delta = _TIME_RANGE_DELTA[time_range]
    if delta is None:
        return None
    return datetime.now(tz=timezone.utc) - delta


def _time_range_since_epoch(time_range: TimeRange) -> int | None:
    """Return the Unix epoch cutoff for a TimeRange, or None for 'all'."""
    cutoff = _time_range_since(time_range)
    if cutoff is None:
        return None
    return int(cutoff.timestamp())


def _truncate(text: str, limit: int = PREVIEW_CHARS) -> str:
    if not text:
        return ""
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _raise_for_status(response: httpx.Response) -> None:
    """Like httpx ``Response.raise_for_status()`` but includes the response body.

    Many APIs (GitHub, Slack, Algolia, Reddit) return JSON error details in the
    body; the default httpx error throws those away, which makes 422 / 400
    failures opaque. We surface the first 1500 chars in the raised error so the
    cause is visible in tool logs and ``developer_message``.
    """
    if response.is_success:
        return
    body = response.text or ""
    snippet = body if len(body) <= 1500 else body[:1500] + "…"
    raise httpx.HTTPStatusError(
        f"HTTP {response.status_code} {response.reason_phrase} from "
        f"{response.request.method} {response.request.url} | body: {snippet}",
        request=response.request,
        response=response,
    )


# ---------------------------------------------------------------------------
# Slack tools
# ---------------------------------------------------------------------------


@app.tool(
    requires_auth=Slack(scopes=["chat:write"]),
    metadata=ToolMetadata(
        classification=Classification(service_domains=[ServiceDomain.MESSAGING]),
        behavior=Behavior(
            operations=[Operation.CREATE],
            read_only=False,
            destructive=False,
            idempotent=False,
            open_world=True,
        ),
    ),
)
async def post_slack_message(
    context: Context,
    text: Annotated[str, "Message body. Slack mrkdwn formatting is supported."],
    thread_ts: Annotated[
        str,
        "Parent message ts to reply in a thread. Empty string posts a new top-level message.",
    ] = "",
) -> SlackPostMessageOutput:
    """Post a message to the #gtm-signal Slack channel (or as a threaded reply)."""
    token = context.get_auth_token_or_empty()
    payload: dict[str, Any] = {"channel": SLACK_CHANNEL, "text": text}
    if thread_ts.strip():
        payload["thread_ts"] = thread_ts.strip()

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.post(
            "https://slack.com/api/chat.postMessage",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": USER_AGENT,
            },
            json=payload,
        )
        _raise_for_status(response)
        data = response.json()

    ok = bool(data.get("ok"))
    permalink = ""
    if ok:
        try:
            link_response = await _slack_get_permalink(
                token=token,
                channel=str(data.get("channel", SLACK_CHANNEL)),
                message_ts=str(data.get("ts", "")),
            )
            permalink = link_response
        except Exception:
            permalink = ""

    posted_message = data.get("message") or {}
    return SlackPostMessageOutput(
        ok=ok,
        channel=str(data.get("channel", SLACK_CHANNEL)),
        ts=str(data.get("ts", "")),
        text=str(posted_message.get("text", text)),
        permalink=permalink,
        error=str(data.get("error", "")),
    )


async def _slack_get_permalink(token: str, channel: str, message_ts: str) -> str:
    if not channel or not message_ts:
        return ""
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(
            "https://slack.com/api/chat.getPermalink",
            headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
            params={"channel": channel, "message_ts": message_ts},
        )
        _raise_for_status(response)
        data = response.json()
    if data.get("ok"):
        return str(data.get("permalink", ""))
    return ""


async def _slack_resolve_channel_id(token: str, name: str) -> str:
    """Resolve a Slack channel name (e.g. ``gtm-signal``) to its channel ID.

    ``conversations.history`` requires an ID, but we want to keep the agent
    configured by name so the tool stays portable across workspaces. Walks
    paginated ``conversations.list`` until a name match is found.
    """
    target = name.lstrip("#")
    cursor = ""
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        while True:
            params: dict[str, Any] = {
                "types": "public_channel,private_channel",
                "limit": 1000,
                "exclude_archived": "true",
            }
            if cursor:
                params["cursor"] = cursor
            response = await client.get(
                "https://slack.com/api/conversations.list",
                headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
                params=params,
            )
            _raise_for_status(response)
            data = response.json()
            if not data.get("ok"):
                raise RuntimeError(f"Slack conversations.list failed: {data.get('error')}")
            for ch in data.get("channels") or []:
                if ch.get("name") == target:
                    return str(ch.get("id", ""))
            cursor = (data.get("response_metadata") or {}).get("next_cursor") or ""
            if not cursor:
                break
    raise RuntimeError(f"Slack channel '{target}' not found in workspace")


@app.tool(
    requires_auth=Slack(
        scopes=["channels:history", "groups:history", "channels:read", "groups:read"]
    ),
    metadata=ToolMetadata(
        classification=Classification(service_domains=[ServiceDomain.MESSAGING]),
        behavior=Behavior(
            operations=[Operation.READ],
            read_only=True,
            destructive=False,
            idempotent=True,
            open_world=True,
        ),
    ),
)
async def read_slack_messages(
    context: Context,
    time_range: Annotated[
        TimeRange,
        "How far back to read: 'hour', 'day', 'week', 'month', 'year', or 'all'",
    ] = "day",
    limit: Annotated[int, "Max messages to return (1-200)"] = 50,
) -> SlackReadMessagesOutput:
    """Read recent messages from the #gtm-signal Slack channel within a time range."""
    token = context.get_auth_token_or_empty()
    safe_limit = max(1, min(200, limit))
    cutoff = _time_range_since_epoch(time_range)

    channel_id = await _slack_resolve_channel_id(token, SLACK_CHANNEL)
    params: dict[str, Any] = {"channel": channel_id, "limit": safe_limit}
    if cutoff is not None:
        params["oldest"] = str(cutoff)

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(
            "https://slack.com/api/conversations.history",
            headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
            params=params,
        )
        _raise_for_status(response)
        data = response.json()

    ok = bool(data.get("ok"))
    raw_messages: list[dict[str, Any]] = data.get("messages") or []
    messages = [
        SlackMessage(
            ts=str(m.get("ts", "")),
            user=str(m.get("user", "")),
            username=str(m.get("username", "")),
            text=str(m.get("text", "")),
            thread_ts=str(m.get("thread_ts", "")),
            reply_count=int(m.get("reply_count", 0) or 0),
            type=str(m.get("type", "message")),
            subtype=str(m.get("subtype", "")),
        )
        for m in raw_messages
    ]

    return SlackReadMessagesOutput(
        ok=ok,
        channel=channel_id,
        messages=messages,
        count=len(messages),
        has_more=bool(data.get("has_more", False)),
        oldest=str(params.get("oldest", "")),
        latest=str(params.get("latest", "")),
        error=str(data.get("error", "")),
    )


# ---------------------------------------------------------------------------
# GitHub search tools
# ---------------------------------------------------------------------------

_GITHUB_BEHAVIOR = Behavior(
    operations=[Operation.READ],
    read_only=True,
    destructive=False,
    idempotent=True,
    open_world=True,
)
_GITHUB_METADATA = ToolMetadata(
    classification=Classification(service_domains=[ServiceDomain.SOURCE_CODE]),
    behavior=_GITHUB_BEHAVIOR,
)


def _github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }


def _github_cutoff_qualifier(time_range: TimeRange) -> str:
    cutoff = _time_range_since(time_range)
    return f" created:>={cutoff.strftime('%Y-%m-%d')}" if cutoff else ""


def _repository_from_url(html_url: str) -> str:
    parts = html_url.split("/")
    return "/".join(parts[3:5]) if len(parts) >= 5 else ""


@app.tool(requires_auth=GitHub(scopes=["public_repo"]), metadata=_GITHUB_METADATA)
async def search_github_repositories(
    context: Context,
    query: Annotated[str, "Keyword(s) to search for in GitHub repositories"],
    time_range: Annotated[
        TimeRange,
        "Restrict to repos created within this window: 'hour', 'day', 'week', 'month', 'year', 'all'",
    ] = "month",
    limit: Annotated[int, "Max repositories to return (1-50)"] = 10,
) -> GitHubRepoSearchOutput:
    """Search GitHub repositories by keyword with a time-range filter."""
    token = context.get_auth_token_or_empty()
    safe_limit = max(1, min(50, limit))
    final_query = f"{query}{_github_cutoff_qualifier(time_range)}".strip()

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(
            "https://api.github.com/search/repositories",
            headers=_github_headers(token),
            params={
                "q": final_query,
                "sort": "updated",
                "order": "desc",
                "per_page": safe_limit,
            },
        )
        _raise_for_status(response)
        data = response.json()

    repositories = [
        GitHubRepoResult(
            full_name=str(item.get("full_name", "")),
            description=str(item.get("description") or ""),
            url=str(item.get("html_url", "")),
            stars=int(item.get("stargazers_count", 0) or 0),
            forks=int(item.get("forks_count", 0) or 0),
            language=str(item.get("language") or ""),
            created_at=str(item.get("created_at", "")),
            updated_at=str(item.get("updated_at", "")),
        )
        for item in (data.get("items") or [])
    ]

    return GitHubRepoSearchOutput(
        query=query,
        final_query=final_query,
        total_count=int(data.get("total_count", 0) or 0),
        repositories=repositories,
        incomplete_results=bool(data.get("incomplete_results", False)),
    )


@app.tool(requires_auth=GitHub(scopes=["public_repo"]), metadata=_GITHUB_METADATA)
async def search_github_issues(
    context: Context,
    query: Annotated[str, "Keyword(s) to search for in GitHub issues"],
    time_range: Annotated[
        TimeRange,
        "Restrict to issues created within this window: 'hour', 'day', 'week', 'month', 'year', 'all'",
    ] = "month",
    state: Annotated[Literal["open", "closed", "all"], "Issue state filter"] = "all",
    limit: Annotated[int, "Max issues to return (1-50)"] = 10,
) -> GitHubIssueSearchOutput:
    """Search GitHub issues (excluding pull requests) by keyword with a time-range filter."""
    token = context.get_auth_token_or_empty()
    safe_limit = max(1, min(50, limit))
    state_qual = "" if state == "all" else f" state:{state}"
    final_query = f"{query}{_github_cutoff_qualifier(time_range)}{state_qual} is:issue".strip()

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(
            "https://api.github.com/search/issues",
            headers=_github_headers(token),
            params={
                "q": final_query,
                "sort": "updated",
                "order": "desc",
                "per_page": safe_limit,
                "advanced_search": "true",
            },
        )
        _raise_for_status(response)
        data = response.json()

    issues = [
        GitHubIssueResult(
            title=str(item.get("title", "")),
            url=str(item.get("html_url", "")),
            repository=_repository_from_url(str(item.get("html_url", ""))),
            number=int(item.get("number", 0) or 0),
            state=str(item.get("state", "")),
            comments=int(item.get("comments", 0) or 0),
            created_at=str(item.get("created_at", "")),
            updated_at=str(item.get("updated_at", "")),
            body_preview=_truncate(str(item.get("body") or "")),
        )
        for item in (data.get("items") or [])
    ]

    return GitHubIssueSearchOutput(
        query=query,
        final_query=final_query,
        total_count=int(data.get("total_count", 0) or 0),
        issues=issues,
        incomplete_results=bool(data.get("incomplete_results", False)),
    )


@app.tool(requires_auth=GitHub(scopes=["public_repo"]), metadata=_GITHUB_METADATA)
async def search_github_pull_requests(
    context: Context,
    query: Annotated[str, "Keyword(s) to search for in GitHub pull requests"],
    time_range: Annotated[
        TimeRange,
        "Restrict to PRs created within this window: 'hour', 'day', 'week', 'month', 'year', 'all'",
    ] = "month",
    state: Annotated[Literal["open", "closed", "all"], "Pull-request state filter"] = "all",
    limit: Annotated[int, "Max pull requests to return (1-50)"] = 10,
) -> GitHubPullRequestSearchOutput:
    """Search GitHub pull requests by keyword with a time-range filter."""
    token = context.get_auth_token_or_empty()
    safe_limit = max(1, min(50, limit))
    state_qual = "" if state == "all" else f" state:{state}"
    final_query = (
        f"{query}{_github_cutoff_qualifier(time_range)}{state_qual} is:pull-request".strip()
    )

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(
            "https://api.github.com/search/issues",
            headers=_github_headers(token),
            params={
                "q": final_query,
                "sort": "updated",
                "order": "desc",
                "per_page": safe_limit,
                "advanced_search": "true",
            },
        )
        _raise_for_status(response)
        data = response.json()

    pull_requests = [
        GitHubPullRequestResult(
            title=str(item.get("title", "")),
            url=str(item.get("html_url", "")),
            repository=_repository_from_url(str(item.get("html_url", ""))),
            number=int(item.get("number", 0) or 0),
            state=str(item.get("state", "")),
            draft=bool(item.get("draft", False)),
            comments=int(item.get("comments", 0) or 0),
            created_at=str(item.get("created_at", "")),
            updated_at=str(item.get("updated_at", "")),
            body_preview=_truncate(str(item.get("body") or "")),
        )
        for item in (data.get("items") or [])
    ]

    return GitHubPullRequestSearchOutput(
        query=query,
        final_query=final_query,
        total_count=int(data.get("total_count", 0) or 0),
        pull_requests=pull_requests,
        incomplete_results=bool(data.get("incomplete_results", False)),
    )


# ---------------------------------------------------------------------------
# Hacker News search tool
# ---------------------------------------------------------------------------


@app.tool(
    metadata=ToolMetadata(
        classification=Classification(service_domains=[ServiceDomain.SOCIAL_MEDIA]),
        behavior=Behavior(
            operations=[Operation.READ],
            read_only=True,
            destructive=False,
            idempotent=True,
            open_world=True,
        ),
    ),
)
async def search_hackernews(
    query: Annotated[str, "Keyword(s) to search for on Hacker News"],
    time_range: Annotated[
        TimeRange,
        "Restrict to stories created within this window: 'hour', 'day', 'week', 'month', 'year', 'all'",
    ] = "week",
    sort_by: Annotated[
        Literal["relevance", "date"],
        "'relevance' uses Algolia ranking, 'date' returns newest first",
    ] = "relevance",
    tags: Annotated[
        Literal["story", "comment", "ask_hn", "show_hn", "front_page", "poll"],
        "Algolia tag to filter by content type",
    ] = "story",
    limit: Annotated[int, "Max hits to return (1-50)"] = 20,
) -> HackerNewsSearchOutput:
    """Search Hacker News (via Algolia) by keyword with a time range and content-type filter."""
    safe_limit = max(1, min(50, limit))
    cutoff_epoch = _time_range_since_epoch(time_range)

    endpoint = (
        "https://hn.algolia.com/api/v1/search_by_date"
        if sort_by == "date"
        else "https://hn.algolia.com/api/v1/search"
    )
    params: dict[str, Any] = {
        "query": query,
        "tags": tags,
        "hitsPerPage": safe_limit,
    }
    if cutoff_epoch is not None:
        params["numericFilters"] = f"created_at_i>={cutoff_epoch}"

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(
            endpoint,
            headers={"User-Agent": USER_AGENT},
            params=params,
        )
        _raise_for_status(response)
        data = response.json()

    raw_hits: list[dict[str, Any]] = data.get("hits") or []
    hits: list[HackerNewsHit] = []
    for h in raw_hits:
        object_id = str(h.get("objectID", ""))
        hits.append(
            HackerNewsHit(
                object_id=object_id,
                title=str(h.get("title") or h.get("story_title") or ""),
                url=str(h.get("url") or h.get("story_url") or ""),
                author=str(h.get("author", "")),
                points=int(h.get("points") or 0),
                num_comments=int(h.get("num_comments") or 0),
                created_at=str(h.get("created_at", "")),
                created_at_i=int(h.get("created_at_i") or 0),
                story_text_preview=_truncate(str(h.get("story_text") or "")),
                hn_url=f"https://news.ycombinator.com/item?id={object_id}" if object_id else "",
                tags=list(h.get("_tags") or []),
            )
        )

    return HackerNewsSearchOutput(
        query=query,
        total_hits=int(data.get("nbHits", 0) or 0),
        returned=len(hits),
        hits=hits,
        time_range=time_range,
        sort_by=sort_by,
    )


# ---------------------------------------------------------------------------
# Reddit search tool
# ---------------------------------------------------------------------------


# Reddit's t= parameter accepts these values directly.
_REDDIT_T_PARAM: dict[TimeRange, str] = {
    "hour": "hour",
    "day": "day",
    "week": "week",
    "month": "month",
    "year": "year",
    "all": "all",
}


# Disabled until a Reddit OAuth provider is configured in the Arcade dashboard.
# See: https://docs.arcade.dev/home/auth-providers/reddit
# @app.tool(
#     requires_auth=Reddit(scopes=["read"]),
#     metadata=ToolMetadata(
#         classification=Classification(service_domains=[ServiceDomain.SOCIAL_MEDIA]),
#         behavior=Behavior(
#             operations=[Operation.READ],
#             read_only=True,
#             destructive=False,
#             idempotent=True,
#             open_world=True,
#         ),
#     ),
# )
async def search_reddit(
    context: Context,
    query: Annotated[str, "Keyword(s) to search for on Reddit"],
    subreddit: Annotated[
        str,
        "Limit search to a single subreddit (without r/ prefix). Empty searches all of Reddit.",
    ] = "",
    time_range: Annotated[
        TimeRange,
        "Restrict to posts created within this window: 'hour', 'day', 'week', 'month', 'year', 'all'",
    ] = "week",
    sort_by: Annotated[
        Literal["relevance", "hot", "top", "new", "comments"],
        "Reddit sort order",
    ] = "relevance",
    limit: Annotated[int, "Max posts to return (1-100)"] = 25,
) -> RedditSearchOutput:
    """Search Reddit by keyword, optionally scoped to a subreddit, with a time range filter."""
    token = context.get_auth_token_or_empty()
    safe_limit = max(1, min(100, limit))
    sub = subreddit.strip().lstrip("/").removeprefix("r/").strip("/")

    if sub:
        url = f"https://oauth.reddit.com/r/{sub}/search"
        params: dict[str, Any] = {
            "q": query,
            "restrict_sr": "true",
            "t": _REDDIT_T_PARAM[time_range],
            "sort": sort_by,
            "limit": safe_limit,
        }
    else:
        url = "https://oauth.reddit.com/search"
        params = {
            "q": query,
            "t": _REDDIT_T_PARAM[time_range],
            "sort": sort_by,
            "limit": safe_limit,
        }

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        response = await client.get(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": USER_AGENT,
            },
            params=params,
        )
        _raise_for_status(response)
        data = response.json()

    children = (data.get("data") or {}).get("children") or []
    posts: list[RedditPost] = []
    for child in children:
        d = child.get("data") or {}
        permalink = str(d.get("permalink", ""))
        full_permalink = (
            f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink
        )
        posts.append(
            RedditPost(
                id=str(d.get("id", "")),
                subreddit=str(d.get("subreddit", "")),
                title=str(d.get("title", "")),
                author=str(d.get("author", "")),
                score=int(d.get("score") or 0),
                num_comments=int(d.get("num_comments") or 0),
                url=str(d.get("url", "")),
                permalink=full_permalink,
                created_utc=float(d.get("created_utc") or 0.0),
                is_self=bool(d.get("is_self", False)),
                selftext_preview=_truncate(str(d.get("selftext") or "")),
                over_18=bool(d.get("over_18", False)),
            )
        )

    return RedditSearchOutput(
        query=query,
        subreddit=sub,
        time_range=time_range,
        sort_by=sort_by,
        returned=len(posts),
        posts=posts,
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


if __name__ == "__main__":
    transport = sys.argv[1] if len(sys.argv) > 1 else "stdio"
    app.run(transport=transport, host="127.0.0.1", port=8000)
