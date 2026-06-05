# Xiaohongshu Setup Guide

## Description
Read and search Xiaohongshu notes. Powered by [xhs-cli](https://github.com/jackwener/xiaohongshu-cli) (star 1.5K, one-line pipx install).

## Prerequisites
- Python 3.10+ (pipx install)
- Logged in to xiaohongshu.com in your browser (used to export cookies)

## Steps the Agent Can Do Automatically

### 1. Install xhs-cli
```bash
pipx install xiaohongshu-cli
```

### 2. Log in (extract cookies from the browser)
```bash
xhs login
```

> This automatically extracts cookies from the browser. If automatic extraction fails, you can import them manually (see below).

### 3. Verify
```bash
agent-reach doctor
```

You should see Xiaohongshu shown as available.

## Steps the User Must Do Manually

If `xhs login` automatic extraction fails, you need to import cookies manually:

> **Recommended: Cookie-Editor browser export (most reliable)**
>
> 1. Install the [Cookie-Editor](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm) extension in Chrome
> 2. Log in to xiaohongshu.com in your browser
> 3. Click the Cookie-Editor icon -> Export -> Header String
> 4. Send the exported string to the Agent and run: `agent-reach configure xhs-cookies "exported cookie string"`
>
> **Note**: Do not rely on QR code login; the Cookie-Editor export method is the simplest and most reliable.

## Usage Examples

Search notes:
```bash
xhs search "keyword"
```

Read note details:
```bash
xhs read NOTE_ID
```

View comments:
```bash
xhs comments NOTE_ID
```

## FAQ

**Q: Cookies expired?**
A: Re-run `xhs login` or re-export via Cookie-Editor.

**Q: Xiaohongshu shows an IP risk warning?**
A: We recommend using a residential proxy: `export HTTP_PROXY="http://user:pass@ip:port"`.

**Q: xhs-cli doesn't support my system?**
A: Make sure Python 3.10+ and pipx are installed. Just run `pipx install xiaohongshu-cli`.

## Alternative: Docker MCP

If you are already using the [xiaohongshu-mcp](https://github.com/xpzouying/xiaohongshu-mcp) Docker setup, it also works:

```bash
docker run -d \
  --name xiaohongshu-mcp \
  -p 18060:18060 \
  xpzouying/xiaohongshu-mcp

mcporter config add xiaohongshu http://localhost:18060/mcp
```

xhs-cli is the currently recommended approach; it does not require Docker and is simpler to install.
