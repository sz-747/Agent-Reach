# Social Media & Communities

Xiaohongshu, Douyin, Twitter/X, Weibo, Bilibili, V2EX, Reddit.

## Xiaohongshu / XiaoHongShu (xhs-cli)

### Stable, reliable commands

```bash
# Search notes (recommended entry point)
xhs search "query"

# Read note details (must use a URL or ID from search results, not a bare note_id)
xhs read NOTE_ID_OR_URL

# View comments
xhs comments NOTE_ID_OR_URL

# Browse trending
xhs hot

# Recommended feed
xhs feed
```

### Known unstable commands (v0.6.4)

```bash
# The following commands may currently return an API error, use with caution:
xhs user USER_ID          # may return {code: -1}
xhs user-posts USER_ID    # may return {code: -1}
xhs favorites              # may return an API error
```

### Important notes

> **Install**: `pipx install xiaohongshu-cli`, then `xhs login` (automatically extracts the Cookie from the browser).
>
> **xsec_token restriction**: Xiaohongshu enforces an xsec_token mechanism, so you **cannot read directly with a bare note_id**. The correct flow is: first run `xhs search` or `xhs feed` to get results, then use the URL/ID from the results with `xhs read`. Manually constructing a note_id will be blocked.
>
> **Rate limiting**: High-frequency requests (bulk searches, deep comment paging) will trigger a CAPTCHA; this is a platform restriction that cannot be bypassed. We recommend leaving a 2-3 second interval between operations.
>
> **POST operation risks**: Write operations such as posting (post), commenting (comment), and liking (like) may return 406 in v0.6.x due to signature issues. If you need them, we recommend downgrading to v0.3.5 (`pipx install xiaohongshu-cli==0.3.5`).

## Douyin / Douyin

### Install & configure

`douyin-mcp-server` is a **stdio-mode** MCP server; you must install it first, then register it with mcporter:

```bash
# 1. Install
pipx install douyin-mcp-server

# 2. Find the install path
pipx runpip douyin-mcp-server show -f 2>/dev/null | grep "Location" \
  || find ~/.local -name "douyin-mcp-server" 2>/dev/null | head -1

# 3. Register with mcporter (using stdio mode, replace the path with the output of the previous step)
mcporter config add douyin --command "/path/to/douyin-mcp-server" --scope home
```

> **Note**: `agent-reach install --channels douyin` does not yet support the Douyin channel (Douyin is in the "optional channels pending unlock" list).
> HTTP mode (`mcporter config add douyin http://localhost:18070/mcp`) **does not work properly**, please use the stdio method above.

### Usage

```bash
# Parse video info
mcporter call 'douyin.parse_douyin_video_info(share_link: "https://v.douyin.com/xxx/")'

# Get watermark-free download link
mcporter call 'douyin.get_douyin_download_link(share_link: "https://v.douyin.com/xxx/")'

# Extract video transcript
mcporter call 'douyin.extract_douyin_text(share_link: "https://v.douyin.com/xxx/")'
```

> **No login required**

## Twitter/X (twitter-cli)

### Stable commands

```bash
# Home timeline (most stable)
twitter feed -n 20

# Read a single tweet (including replies)
twitter tweet URL_OR_ID

# Read a long post / X Article
twitter article URL_OR_ID

# User timeline
twitter user-posts @username -n 20

# User profile
twitter user @username
```

### Potentially unstable commands

```bash
# Search tweets (Twitter frequently changes its GraphQL endpoint, may 404)
twitter search "query" -n 10
# If search returns 404, upgrade twitter-cli: pipx upgrade twitter-cli

# likes (after 2024 you can only see your own, a platform restriction)
twitter likes
```

### Important notes

> **Install**: `pipx install twitter-cli` (make sure it's v0.8.5+)
>
> **Authentication**: We recommend exporting with Cookie-Editor and then setting the environment variables `TWITTER_AUTH_TOKEN` + `TWITTER_CT0`. Automatic extraction is not available in SSH/Docker/headless environments.
>
> **IP risk control**: Do not make frequent calls on a VPS/data-center IP, especially followers/following, as there is a risk of being banned. Use a residential proxy or a local environment.
>
> **search may break**: Twitter frequently modifies its GraphQL API, and the search command may return 404 at any time. If you hit this, first run `pipx upgrade twitter-cli`. If the latest version still doesn't work, it means the upstream hasn't caught up with Twitter's changes yet; use `twitter feed` instead.
>
> **Output format**: We recommend using `--yaml` or `--json` for structured output, which is friendlier for AI agents.

### Follow-list digest via Agent-Reach's own MCP server

Besides the raw `twitter-cli` commands above, Agent-Reach ships its **own** MCP
server with two read-only tools that return a curated follow-list's recent
**original** posts (replies and reposts/retweets excluded) as a stable JSON shape
the project owns. Reach for these when you want a clean cross-account digest;
reach for `twitter user-posts` when you want one account's full raw timeline.

**Register the server once** (on the consuming agent's machine):

```bash
pip install agent-reach[mcp]

# Claude Code:
claude mcp add agent-reach -- python -m agent_reach.integrations.mcp_server

# …or any MCP client that reads JSON config (Claude Desktop, mcporter):
#   "mcpServers": {
#     "agent-reach": { "command": "python", "args": ["-m", "agent_reach.integrations.mcp_server"] }
#   }
```

Prerequisites: X cookies configured (`agent-reach configure`) and the `twitter`
CLI resolvable in the server's environment. Run `agent-reach doctor` to confirm.

**Tools** (call them as native MCP tools once registered, or via mcporter):

```bash
# fetch_follows(handles?: string[], count?: int = 10)
#   Omit handles to read the saved follow-list at ~/.agent-reach/follow.txt.
mcporter call 'agent-reach.fetch_follows(handles: ["sama", "OpenAI"], count: 10)'
mcporter call 'agent-reach.fetch_follows()'

# fetch_user_posts(handle: string, count?: int = 10) — single account
mcporter call 'agent-reach.fetch_user_posts(handle: "sama", count: 5)'
```

**Response shape** (original posts only):

```json
{
  "ok": true,
  "count": 1,
  "accounts": [
    {
      "handle": "sama",
      "display_name": "Sam Altman",
      "fetched_count": 1,
      "error": null,
      "posts": [
        {
          "id": "1799…",
          "handle": "sama",
          "text": "…",
          "created_at": "2026-06-05T10:00:00+00:00",
          "url": "https://x.com/sama/status/1799…",
          "likes": 1234,
          "retweets": 56
        }
      ]
    }
  ]
}
```

> - **Partial failure is structured, not fatal**: a handle that fails (rate limit,
>   suspended, etc.) gets a non-null `error` on its account; siblings still return
>   their posts and the overall call stays `"ok": true`.
> - **Setup failure** (no cookies; `handles` omitted and the follow-list is
>   missing/empty) returns `{"ok": false, "error": "…"}` — an actionable message,
>   never a tool crash.
> - **`count` is clamped to `[1, 50]`** (default `10`). Every post lands in your
>   context window, so prefer small counts; asking for more is clamped, not honored.
> - **Credentials never appear in tool output** — cookies are read from
>   `~/.agent-reach/config.yaml` and injected only into the subprocess environment.

## Weibo / Weibo

```bash
# Read using Jina Reader
curl -s "https://r.jina.ai/https://weibo.com/USER_ID/POST_ID"
```

> Weibo is mainly accessed via web scraping; we recommend using the general web reading method.

## Bilibili / Bilibili

```bash
# Get video metadata
yt-dlp --dump-json "https://www.bilibili.com/video/BVxxx"

# Download subtitles
yt-dlp --write-sub --write-auto-sub --sub-lang "zh-Hans,zh,en" --convert-subs vtt --skip-download -o "/tmp/%(id)s" "URL"
```

> **Note**: Server IPs may hit a 412 error. Use `--cookies-from-browser chrome` or configure a proxy.

## V2EX (public API)

No authentication required; call the public API directly.

### Trending topics

```bash
curl -s "https://www.v2ex.com/api/topics/hot.json" -H "User-Agent: agent-reach/1.0"
```

### Node topics

```bash
# node_name e.g.: python, tech, jobs, qna, programmers
curl -s "https://www.v2ex.com/api/topics/show.json?node_name=python&page=1" -H "User-Agent: agent-reach/1.0"
```

### Topic details

```bash
# topic_id is taken from the URL, e.g. https://www.v2ex.com/t/1234567
curl -s "https://www.v2ex.com/api/topics/show.json?id=TOPIC_ID" -H "User-Agent: agent-reach/1.0"
```

### Topic replies

```bash
curl -s "https://www.v2ex.com/api/replies/show.json?topic_id=TOPIC_ID&page=1" -H "User-Agent: agent-reach/1.0"
```

### User info

```bash
curl -s "https://www.v2ex.com/api/members/show.json?username=USERNAME" -H "User-Agent: agent-reach/1.0"
```

### Python usage example

```python
from agent_reach.channels.v2ex import V2EXChannel

ch = V2EXChannel()

# Get trending posts
topics = ch.get_hot_topics(limit=10)
for t in topics:
    print(f"[{t['node_title']}] {t['title']} ({t['replies']} replies)")

# Get node posts
node_topics = ch.get_node_topics("python", limit=5)

# Get post details + replies
topic = ch.get_topic(1234567)
print(topic["title"], "—", topic["author"])

# Get user info
user = ch.get_user("Livid")
```

> **Node list**: https://www.v2ex.com/planes

## Reddit (rdt-cli)

```bash
# Search posts
rdt search "query" --limit 10

# Read full post + comments
rdt read POST_ID

# Browse a subreddit
rdt sub python --limit 20

# Browse trending
rdt popular --limit 10

# Browse /r/all
rdt all --limit 10
```

> **Install**: `pipx install rdt-cli` (make sure it's v0.4.2+). You can search and read without logging in.
> Features that require login: `rdt feed --subs-only` (subscription list), `rdt saved` (favorites).
> We recommend using `--yaml` output, which is friendlier for AI agents.
