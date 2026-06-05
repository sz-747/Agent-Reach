<h1 align="center">👁️ Agent Reach — X edition</h1>

<p align="center">
  <strong>Give your AI agent read access to X (Twitter)</strong>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg?style=for-the-badge" alt="MIT License"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.10+-green.svg?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.10+"></a>
</p>

<p align="center">
  <a href="#status">Status</a> · <a href="#quick-start">Quick Start</a> · <a href="#x-board">X Board</a> · <a href="#security">Security</a>
</p>

---

## Status

> ⚠️ **Right now this build only supports X (Twitter).**
>
> The codebase still contains channel files for other platforms (YouTube, Reddit, GitHub, LinkedIn, etc.), but they are **not configured or verified** here — only the X/Twitter path is set up and tested. Treat anything else as scaffolding, not a working feature.

| Platform | What works | How |
|----------|------------|-----|
| 🐦 **X / Twitter** | Read a tweet, read a user's recent posts, browse timeline, search, long-form / Article, thread, user lookup | `twitter-cli` with cookie auth |

---

## How it works

Agent Reach is scaffolding, not a wrapper. After setup, your agent calls the upstream tool — [`twitter-cli`](https://github.com/public-clis/twitter-cli) — **directly**. The `twitter.py` channel only checks whether that tool is installed and authenticated (used by `agent-reach doctor`); it does not proxy the calls.

```
channels/twitter.py  →  twitter-cli (cookie auth)  ←  your agent calls this directly
```

---

## Quick Start

### 1. Install

```bash
pip install -e .
pipx install twitter-cli   # or: uv tool install twitter-cli
```

### 2. Give it your X cookies

Cookie auth means **no paid API**. Use a **dedicated secondary / burner account** (see [Security](#security)).

1. Log in to [x.com](https://x.com) in your browser.
2. Export your cookies with the [Cookie-Editor](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm) Chrome extension.
3. Hand the `auth_token` and `ct0` values to your agent (or set them as env vars):

```bash
export TWITTER_AUTH_TOKEN="xxx"   # the auth_token cookie
export TWITTER_CT0="yyy"          # the ct0 cookie
```

Agent Reach stores these locally at `~/.agent-reach/config.yaml` (file permission 600). They are never uploaded.

> 🍪 Cookie-Editor export only — **do not** use QR-scan login.

### 3. Verify

```bash
agent-reach doctor       # shows whether twitter-cli is installed + authenticated
twitter status           # twitter-cli's own auth check (expects "ok: true")
```

Once the Twitter row is green, your agent can run things like:

```bash
twitter tweet <url>           # read a single tweet
twitter user-posts <handle>   # read someone's recent original posts
twitter search "<query>"      # search tweets
```

---

## X Board

A local, self-contained HTML viewer that proves the fetch works. Give it a list of accounts to follow and it fetches each person's recent original posts through `twitter-cli`, then writes (and opens) a single HTML page — each account gets an "N posts fetched" badge and the header shows an overall status line.

```bash
# 1. List the accounts you want to watch (one @handle per line)
cp scripts/follow.sample.txt ~/.agent-reach/follow.txt
#    then edit ~/.agent-reach/follow.txt

# 2. Build the board
python scripts/x_board.py
```

| Flag | Default | What it does |
|------|---------|--------------|
| `--file` | `~/.agent-reach/follow.txt` | Follow-list path (one `@handle` per line) |
| `-n`, `--count` | `10` | Posts to fetch per account |
| `--out` | `~/.agent-reach/x-board.html` | Output HTML path |
| `--no-open` | — | Write the page but don't open the browser |
| `--timeout` | `60` | Per-account fetch timeout (seconds) |

Exit codes: `0` all accounts fetched, `1` partial (page still written), `2` setup error (no cookies, or follow-list missing/empty).

> 🔒 Credentials are never written into the output HTML. The board reads cookies from `~/.agent-reach/config.yaml` exactly as `agent-reach configure` wrote them.

---

## Use from another agent (MCP)

The X Board proves the fetch works for **you**. The MCP server exposes the same fetch to **another AI agent** — so a consuming agent (Claude Code, Claude Desktop, any MCP client) can pull a follow-list's recent posts on demand and decide what to do with them. No database, no persistence: the tools return JSON and the consumer owns it.

**Prerequisites** (same machine the consuming agent runs on):

```bash
pip install agent-reach[mcp]      # the MCP server deps
agent-reach configure             # store your X cookies once (burner account)
agent-reach doctor                # confirm twitter-cli is on PATH and cookies are set
```

**Register the server** with the consuming agent. Claude Code:

```bash
claude mcp add agent-reach -- python -m agent_reach.integrations.mcp_server
```

…or, for an MCP client that reads a JSON config (Claude Desktop, mcporter):

```json
{
  "mcpServers": {
    "agent-reach": {
      "command": "python",
      "args": ["-m", "agent_reach.integrations.mcp_server"]
    }
  }
}
```

**Tools**

| Tool | Signature | Returns |
|------|-----------|---------|
| `fetch_follows` | `fetch_follows(handles?: list[str], count?: int = 10)` | Recent original posts for each handle. Omit `handles` to use the saved follow-list at `~/.agent-reach/follow.txt`. |
| `fetch_user_posts` | `fetch_user_posts(handle: str, count?: int = 10)` | Recent original posts for one handle. |

Both return **original posts only** (no replies or reposts) in a stable, project-owned schema, so upstream `twitter-cli` changes don't break consumers. A per-handle failure is carried as a structured `error` marker on that account — one rate-limited handle never sinks the whole call.

```jsonc
// fetch_follows(handles=["OpenAI"], count=1)
{
  "ok": true,
  "count": 1,
  "accounts": [
    {
      "handle": "OpenAI",
      "display_name": "OpenAI",
      "fetched_count": 1,
      "error": null,
      "posts": [
        {
          "id": "1799...",
          "handle": "OpenAI",
          "text": "…",
          "created_at": "2026-06-05T10:00:00+00:00",
          "url": "https://x.com/OpenAI/status/1799...",
          "likes": 1234,
          "retweets": 56
        }
      ]
    }
  ]
}
```

> 🧠 **Keep `count` small.** Every post lands in the consuming agent's context window. The default is **10** per account and the hard ceiling is **50** — asking for more is clamped, not honored.
>
> 🔒 Cookies never appear in tool output. The server reads them from `~/.agent-reach/config.yaml`, exactly like the X Board.

---

## Security

| Measure | Details |
|---------|---------|
| 🔒 **Credentials stored locally** | Cookies live only in `~/.agent-reach/config.yaml` (permission 600). Never uploaded, never embedded in output. |
| 👀 **Fully open source** | Audit the code and the upstream `twitter-cli` anytime. |
| 🧩 **Swappable** | Don't like `twitter-cli`? Replace the one backend behind `channels/twitter.py` — that's the point of scaffolding. |

### 🍪 Use a burner account

> ⚠️ **Ban risk:** Driving X through cookies/scripts **can be detected and may get the account restricted or banned.** Always use a **dedicated secondary account**, never your main one — a cookie is full login access, so a secondary account also limits the blast radius if it ever leaks.

### Uninstall

```bash
agent-reach uninstall            # removes ~/.agent-reach/ (incl. tokens) + skill files
agent-reach uninstall --dry-run  # preview only
pip uninstall agent-reach        # remove the Python package itself
```

---

## Credits

This is an X-focused build derived from [Agent Reach](https://github.com/Panniantong/Agent-Reach) (MIT). The X capability is powered by [`twitter-cli`](https://github.com/public-clis/twitter-cli).

## License

[MIT](LICENSE)
