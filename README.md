<h1 align="center">👁️ Agent Reach</h1>

<p align="center">
  <strong>Give your AI Agent one-click access to the internet</strong>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg?style=for-the-badge" alt="MIT License"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.10+-green.svg?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.8+"></a>
  <a href="https://github.com/Panniantong/agent-reach/stargazers"><img src="https://img.shields.io/github/stars/Panniantong/agent-reach?style=for-the-badge" alt="GitHub Stars"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> · <a href="#supported-platforms">Platforms</a> · <a href="#design-philosophy">Philosophy</a>
</p>

---

## Why Agent Reach?

AI Agents can already help you write code, edit docs, and manage projects — but ask one to go find something on the internet and it comes up empty:

- 📺 "Tell me what this YouTube tutorial covers" → **can't**, no access to subtitles
- 🐦 "Search Twitter and see how people rate this product" → **can't**, the Twitter API costs money
- 📖 "Check Reddit for anyone who hit the same bug" → **403 blocked**, server IP rejected
- 📕 "Check the reviews of this product on Xiaohongshu" → **can't open it**, login required to view
- 📺 "There's a tech video on Bilibili, summarize it for me" → **can't connect**, overseas/server IPs are blocked
- 🔍 "Search the web for the latest LLM framework comparison" → **no good search**, either paid or low quality
- 🌐 "Read this web page for me" → **gets back a pile of HTML tags**, unreadable
- 📦 "What does this GitHub repo do? What's in the Issues?" → works, but auth config is a pain
- 📡 "Subscribe to these RSS feeds and tell me when there's an update" → you have to install a library and write code yourself

**None of this is hard to build — it just takes effort to configure yourself.**

Every platform has its own barrier: a paid API, a block to bypass, an account to log in, data to clean. You have to hit each pitfall, install each tool, tune each config one by one. Just getting an Agent to read a single tweet can take half a day.

**Agent Reach turns this into one sentence:**

```
Install Agent Reach: https://raw.githubusercontent.com/Panniantong/agent-reach/main/docs/install.md
```

Copy that to your Agent, and a few minutes later it can read tweets, search Reddit, watch YouTube, and browse Xiaohongshu.

**Already installed? Update in one sentence too:**

```
Update Agent Reach: https://raw.githubusercontent.com/Panniantong/agent-reach/main/docs/update.md
```

> ⭐ **Star this project** — we keep tracking changes across platforms and adding new channels. You don't have to watch them yourself: if a platform blocks us we fix it, if there's a new channel we add it.

### ✅ Before you use it, you might want to know

| | |
|---|---|
| 💰 **Completely free** | All tools are open source, all APIs are free. The only possible cost is a server proxy ($1/month) — local computers don't need one |
| 🔒 **Privacy safe** | Cookies stay local. Never uploaded. Fully open source — audit anytime |
| 🔄 **Kept up to date** | Upstream tools (yt-dlp, twitter-cli, rdt-cli, Jina Reader, etc.) are tracked and updated regularly so you don't have to |
| 🤖 **Works with any Agent** | Claude Code, OpenClaw, Cursor, Windsurf… any Agent that can run commands |
| 🩺 **Built-in diagnostics** | `agent-reach doctor` — one command tells you what works, what doesn't, and how to fix it |

---

## Supported Platforms

| Platform | Works out of the box | Unlocked after config | How to configure |
|------|---------|-----------|-------|
| 🌐 **Web** | Read any web page | — | No config needed |
| 📺 **YouTube** | Subtitle extraction + video search | — | No config needed |
| 📡 **RSS** | Read any RSS/Atom feed | — | No config needed |
| 🔍 **Web search** | — | Web-wide semantic search | Auto-configured (MCP integration, free, no key) |
| 📦 **GitHub** | Read public repos + search | Private repos, open Issue/PR, Fork | Tell your Agent "help me log in to GitHub" |
| 🐦 **Twitter/X** | Read a single tweet | Search tweets, browse timeline, post | Tell your Agent "help me configure Twitter" |
| 📺 **Bilibili** | Local: subtitle extraction + search | Works on servers too | Tell your Agent "help me configure a proxy" |
| 📖 **Reddit** | Search + read posts and comments (via rdt-cli) | Cookie | Requires auth (`rdt login`), see [rdt-cli](https://github.com/public-clis/rdt-cli) |
| 📕 **Xiaohongshu** | — | Read, search, post, comment, like | Tell your Agent "help me configure Xiaohongshu" |
| 🎵 **Douyin** | — | Video parsing, watermark-free download links | Tell your Agent "help me configure Douyin" |
| 💼 **LinkedIn** | Jina Reader for public pages | Profile details, company pages, job search | Tell your Agent "help me configure LinkedIn" |
| 💬 **WeChat Articles** | Search + read Official Account articles (full Markdown) | — | No config needed |
| 📰 **Weibo** | Trending, search content/users/topics, user feeds, comments | — | No config needed |
| 💻 **V2EX** | Hot topics, node topics, topic detail + replies, user profile | — | No config needed |
| 📈 **Xueqiu** | Stock quotes, search stocks, hot posts, hot stock rankings | — | Tell your Agent "help me configure Xueqiu" |
| 🎙️ **Xiaoyuzhou Podcast** | — | Podcast audio to text (Whisper transcription, free key) | Tell your Agent "help me configure Xiaoyuzhou Podcast" |

> **Not sure how to configure it? You don't need to read the docs.** Just tell your Agent "help me configure XXX" — it knows what's needed and will guide you step by step.
>
> 🍪 For platforms that need cookies (Twitter, Xiaohongshu, etc.), **prefer** the Chrome extension [Cookie-Editor](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm) to export cookies and send them to your Agent. The flow is consistent: log in via browser → export with Cookie-Editor → send to Agent. Simpler and more reliable than QR scanning.
>
> 🔒 Cookies stay local. Never uploaded. Fully open source — audit anytime.
> 💻 Local computers don't need a proxy. A proxy is only needed when deployed on a server (~$1/month).

---

## Quick Start

> ⚠️ **OpenClaw users: confirm exec permission is enabled first**
>
> Agent Reach relies on the Agent running shell commands (`pip install`, `mcporter`, `twitter`, etc.). If your OpenClaw uses the default `messaging` tool profile, the Agent won't be able to run commands. **Enable exec permission before installing:**
>
> ```bash
> openclaw config set tools.profile "coding"
> ```
> Or set `"tools": { "profile": "coding" }` in `~/.openclaw/openclaw.json`.
> After setting it, restart the Gateway (`openclaw gateway restart`) and start a new conversation. Other platforms (Claude Code, Cursor, Windsurf, etc.) are not affected by this restriction.

Copy this to your AI Agent (Claude Code, OpenClaw, Cursor, etc.):

```
Install Agent Reach: https://raw.githubusercontent.com/Panniantong/agent-reach/main/docs/install.md
```

That's the only step. The Agent handles everything else on its own.

> 🔄 **Already installed?** Update in one sentence:
> ```
> Update Agent Reach: https://raw.githubusercontent.com/Panniantong/agent-reach/main/docs/update.md
> ```

> 🛡️ **Worried about security?** Use safe mode — it won't auto-install system packages, it just tells you what's needed:
> ```
> Install Agent Reach (safe mode): https://raw.githubusercontent.com/Panniantong/agent-reach/main/docs/install.md
> Use the --safe flag when installing
> ```

<details>
<summary>What does it do? (click to expand)</summary>

1. **Install the CLI tool** — `pip install` sets up the `agent-reach` command line
2. **Install system dependencies** — auto-detect and install Node.js, gh CLI, mcporter, twitter-cli, rdt-cli, etc.
3. **Configure the search engine** — integrate Exa via MCP (free, no API key)
4. **Detect the environment** — determine whether it's a local computer or a server, and give matching config advice
5. **Register SKILL.md** — install the usage guide in the Agent's skills directory, so that whenever the Agent gets a request like "search Twitter" or "watch this video", it automatically knows which upstream tool to call

After installation, `agent-reach doctor` is one command that tells you the status of every channel.
</details>

---

## Works Out of the Box

No configuration needed — just tell your Agent:

- "Read this link" → `curl https://r.jina.ai/URL` reads any web page
- "What does this GitHub repo do?" → `gh repo view owner/repo`
- "What does this video cover?" → `yt-dlp --dump-json URL` extracts subtitles
- "Read this tweet" → `twitter tweet URL`
- "Subscribe to this RSS" → `feedparser` parses it
- "Search GitHub for LLM frameworks" → `gh search repos "LLM framework"`

**No commands to remember.** Once the Agent has read SKILL.md, it knows what to call.

---

## Design Philosophy

**Agent Reach is scaffolding, not a framework.**

Every time you set up the environment for a new Agent, you spend time finding tools, installing dependencies, and tuning configs — what reads Twitter? How do you bypass Reddit blocks? How do you extract YouTube subtitles? Every time, you re-do the same work.

What Agent Reach does is simple: **it does that tool selection and configuration work for you.**

After installation, the Agent calls the upstream tools directly (twitter-cli, rdt-cli, xhs-cli, yt-dlp, mcporter, gh CLI, etc.) — no need to go through an Agent Reach wrapper layer.

### 🔌 Every channel is pluggable

Behind each platform is a standalone upstream tool. **Not happy with one? Just swap it out.**

```
channels/
├── web.py          → Jina Reader     ← swap to Firecrawl, Crawl4AI…
├── twitter.py      → twitter-cli       ← swap to the official API…
├── youtube.py      → yt-dlp          ← swap to YouTube API, Whisper…
├── github.py       → gh CLI          ← swap to REST API, PyGithub…
├── bilibili.py     → yt-dlp          ← swap to bilibili-api…
├── reddit.py       → rdt-cli         ← search + read, cookie auth required
├── xiaohongshu.py  → mcporter MCP    ← swap to other XHS tools…
├── douyin.py       → mcporter MCP    ← swap to other Douyin tools…
├── linkedin.py     → linkedin-mcp    ← swap to LinkedIn API…
├── wechat.py       → Exa (+ Camoufox) ← search + read WeChat Official Account articles
├── rss.py          → feedparser      ← swap to atoma…
├── exa_search.py   → mcporter MCP    ← swap to Tavily, SerpAPI…
└── __init__.py     → Channel registry (for doctor checks)
```

Each channel file is only responsible for checking whether its upstream tool is available (the `check()` method), providing status info to `agent-reach doctor`. The actual reading and searching is done by the Agent calling the upstream tools directly.

### Current Tool Choices

| Scenario | Tool | Why |
|------|------|-----------|
| Read web pages | [Jina Reader](https://github.com/jina-ai/reader) | 9.8K stars, free, no API key needed |
| Read tweets | [twitter-cli](https://github.com/public-clis/twitter-cli) | 2.1K stars, cookie login, search/read tweets/timeline/long posts |
| Reddit | [rdt-cli](https://github.com/public-clis/rdt-cli) | 304 stars, cookie auth, search + full text + comments |
| Video subtitles + search | [yt-dlp](https://github.com/yt-dlp/yt-dlp) | 154K stars, handles YouTube + Bilibili + 1800 sites |
| Bilibili enhanced | [bili-cli](https://github.com/public-clis/bilibili-cli) | 590 stars, hot/rank/search/feed |
| Search the web | [Exa](https://exa.ai) via [mcporter](https://github.com/nicobailon/mcporter) | AI semantic search, MCP integration, no key |
| GitHub | [gh CLI](https://cli.github.com) | Official tool, full API after auth |
| Read RSS | [feedparser](https://github.com/kurtmckee/feedparser) | Python ecosystem standard, 2.3K stars |
| Xiaohongshu | [xhs-cli](https://github.com/jackwener/xiaohongshu-cli) | 1.5K stars, one-line pipx install, search/read/comment/post |
| Douyin | [douyin-mcp-server](https://github.com/yzfly/douyin-mcp-server) | MCP server, no login needed, video parsing + watermark-free download |
| LinkedIn | [linkedin-scraper-mcp](https://github.com/stickerdaniel/linkedin-mcp-server) | ⭐1.2K, MCP server, browser automation |
| WeChat Articles | [Exa](https://exa.ai) (search + read) + [Camoufox](https://github.com/daijro/camoufox) (optional) | Zero-config search + full article reading, optional Camoufox enhancement |

> 📌 These are all the *current* choices. Not happy with one? Just swap out the corresponding file. That's exactly the point of scaffolding.

### Optional implementation for Douyin / Xiaohongshu script extraction

If you don't just want to "parse Douyin video info" but also want unified handling of:

- Douyin video script extraction
- Xiaohongshu video note script extraction
- Xiaohongshu image-and-text note body + image text extraction
- Fixed output of `script.md` and `info.json`

you can point the `douyin` mcporter alias at another compatible implementation:

- [social-post-extractor-mcp](https://github.com/JNHFlow21/social-post-extractor-mcp)

This implementation keeps backward compatibility with the old tool names:

- `parse_douyin_video_info`
- `get_douyin_download_link`
- `extract_douyin_text`

and adds unified tools:

- `parse_social_post_info`
- `extract_social_post_script`

So from Agent Reach's point of view, it's still just a `douyin` server in `mcporter` — only with more complete capabilities.

---

## Security

Agent Reach is designed with security in mind:

| Measure | Details |
|------|------|
| 🔒 **Credentials stored locally** | Cookies and tokens are only stored on your machine at `~/.agent-reach/config.yaml`, with file permission 600 (owner read/write only). Never uploaded |
| 🛡️ **Safe mode** | `agent-reach install --safe` won't modify the system automatically — it just lists what's needed and lets you decide whether to install |
| 👀 **Fully open source** | The code is transparent and can be audited anytime. All dependency tools are open-source projects too |
| 🔍 **Dry Run** | `agent-reach install --dry-run` previews all operations without making any changes |
| 🧩 **Pluggable architecture** | Don't trust a component? Just swap out the corresponding channel file — it won't affect the others |

### 🍪 Cookie security advice

> ⚠️ **Ban risk reminder:** For platforms that log in with cookies (Twitter, Xiaohongshu, etc.), calling them via scripts/APIs **carries a risk of being detected and banned by the platform**. Always use a **dedicated secondary account**, not your main account.

For platforms that need cookies (Twitter, Xiaohongshu), we recommend using a **dedicated secondary account** rather than your main account, for two reasons:
1. **Ban risk** — the platform may detect non-browser API call behavior, leading to the account being restricted or banned
2. **Security risk** — a cookie is equivalent to full login access; using a secondary account limits the blast radius if credentials are ever leaked

### 📦 Installation methods

| Method | Command | Best for |
|------|------|---------|
| One-click fully automatic (default) | `agent-reach install --env=auto` | Personal computers, dev environments |
| Safe mode | `agent-reach install --env=auto --safe` | Production servers, shared machines |
| Preview only | `agent-reach install --env=auto --dry-run` | See what it would do first |

### 🗑️ Uninstall

```bash
agent-reach uninstall
```

This removes: `~/.agent-reach/` (including all tokens/cookies), each Agent's skill files, and the MCP config in mcporter.

```bash
# Preview only, don't actually delete
agent-reach uninstall --dry-run

# Only delete skill files, keep token config (for reinstalling)
agent-reach uninstall --keep-config
```

To uninstall the Python package itself: `pip uninstall agent-reach`

---

## Contributing

This project was entirely vibe-coded 🎸 There might be some imperfections here and there — please bear with us. If you hit a bug, go ahead and open an [Issue](https://github.com/Panniantong/agent-reach/issues) and I'll fix it ASAP.

**Want a new channel?** Just open an Issue to tell us, or submit a PR yourself.

**Want to add one locally?** Just have your Agent clone the repo and modify it — each channel is a single standalone file, easy to add.

[PRs](https://github.com/Panniantong/agent-reach/pulls) are always welcome!

---

## ⭐ Why it's worth a Star

I use this project every day myself, so I'll keep maintaining it.

- When there are new needs or channels people request, I'll add them over time
- For each channel I'll do my best to keep it **working, usable, and free**
- When a platform changes its anti-scraping or its API, I'll find a way to solve it

Contributing my part to the Web 4.0 infrastructure.

Give it a Star so you can find it next time you need it. ⭐

---

## FAQ

<details>
<summary><strong>How to search Twitter/X with AI agent for free (no API)?</strong></summary>

Agent Reach uses twitter-cli with cookie auth — zero API fees. Install with `pipx install twitter-cli`, make sure you're logged into x.com in your browser, then your agent can search with `twitter search "query"` and read tweets with `twitter tweet URL`.
</details>

<details>
<summary><strong>How to get YouTube video transcripts for AI?</strong></summary>

`yt-dlp --dump-json "https://youtube.com/watch?v=xxx"` extracts video metadata; `yt-dlp --write-sub --skip-download "URL"` extracts subtitles. Uses yt-dlp under the hood, supports multiple languages. No API key needed.
</details>

<details>
<summary><strong>How to let an AI Agent read Reddit (403 errors)?</strong></summary>

Agent Reach uses [rdt-cli](https://github.com/public-clis/rdt-cli) for Reddit. Reddit has required authentication since 2024, so after installing you need to run `rdt login`. Install with `pipx install rdt-cli`, then `rdt login` (auto-extracts cookies from your browser). After that, the Agent can search with `rdt search "query"` and read full posts and comments with `rdt read POST_ID`.
</details>

<details>
<summary><strong>How to let an AI Agent read Xiaohongshu?</strong></summary>

Install `pipx install xiaohongshu-cli`, then `xhs login` (auto-extracts cookies from your browser). After that, the Agent can search notes with `xhs search "query"`, read details with `xhs read NOTE_ID`, and view comments with `xhs comments NOTE_ID`. No Docker needed.
</details>

<details>
<summary><strong>How to let an AI Agent parse Douyin videos?</strong></summary>

After installing douyin-mcp-server, the Agent can use `mcporter call 'douyin.parse_douyin_video_info(share_link: "share_url")'` to parse video info and get watermark-free download links. No login required — just send the Douyin share link to the Agent. See https://github.com/yzfly/douyin-mcp-server
</details>

<details>
<summary><strong>Compatible with Claude Code / Cursor / OpenClaw / Windsurf?</strong></summary>

Yes! Agent Reach is an installer + configuration tool — any AI coding agent that can run shell commands can use it. Works with Claude Code, Cursor, OpenClaw, Windsurf, Codex, and more. Just `pip install agent-reach`, run `agent-reach install`, and the agent can start using the upstream tools immediately.

**OpenClaw note:** If your OpenClaw is using the default `messaging` tool profile, the agent won't be able to run shell commands. Enable exec first: `openclaw config set tools.profile "coding"` (or set `"tools": { "profile": "coding" }` in `~/.openclaw/openclaw.json`), then restart the Gateway and start a new conversation before installing.
</details>

<details>
<summary><strong>Is this free? Any API costs?</strong></summary>

100% free. All backends are open-source tools (twitter-cli, rdt-cli, xhs-cli, yt-dlp, Jina Reader, Exa, etc.) that don't require paid API keys. The only optional cost is a residential proxy (~$1/month) if you need Bilibili access from an overseas server.
</details>

---

## Credits

[twitter-cli](https://github.com/public-clis/twitter-cli) · [rdt-cli](https://github.com/public-clis/rdt-cli) · [xhs-cli](https://github.com/jackwener/xiaohongshu-cli) · [bili-cli](https://github.com/public-clis/bilibili-cli) · [yt-dlp](https://github.com/yt-dlp/yt-dlp) · [Jina Reader](https://github.com/jina-ai/reader) · [Exa](https://exa.ai) · [mcporter](https://github.com/nicobailon/mcporter) · [feedparser](https://github.com/kurtmckee/feedparser) · [douyin-mcp-server](https://github.com/yzfly/douyin-mcp-server) · [linkedin-scraper-mcp](https://github.com/stickerdaniel/linkedin-mcp-server)

## Contact

- 📧 **Email:** pnt01@foxmail.com
- 🐦 **Twitter/X:** [@Neo_Reidlab](https://x.com/Neo_Reidlab)

For collaboration or questions, add me on WeChat — I'll invite you to the community group:

<p align="center">
  <img src="docs/wechat-group-qr.jpg" width="280" alt="WeChat QR">
</p>

> For bug reports and feature requests, please use [GitHub Issues](https://github.com/Panniantong/Agent-Reach/issues) — easier to track.

## License

[MIT](LICENSE)

## Friends

[FluxNode](https://fluxnode.org) — Low-cost AI API gateway, 90% off official pricing, pay-as-you-go or subscription. Works with OpenClaw, Claude Code, and any Agent.

[OpenClaw for Enterprise](https://github.com/littleben/openclaw-for-enterprise) — Enterprise-grade multi-user OpenClaw deployment, use AI directly in Feishu/Lark, container isolation, one-command management.

[OpenClaw on Tencent Cloud](https://www.tencentcloud.com/act/pro/intl-openclaw?referral_code=G76Y819A&lang=en&pg=) — Deploy the OpenClaw all-in-one assistant on Tencent Cloud Lighthouse in seconds, smoothly connect Agent Reach through chat, and give your OpenClaw one-click internet power.

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=Panniantong/Agent-Reach&type=Date&v=20260309)](https://star-history.com/#Panniantong/Agent-Reach&Date)
