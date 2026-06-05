#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""X Board — a local, self-contained HTML viewer for fetched X (Twitter) posts.

Reads a user-edited follow-list (one @handle per line), fetches each person's
recent *original* posts through the already-installed ``twitter-cli``, and writes
a single self-contained HTML page (auto-opened in the browser). The page both
displays the posts and proves the fetch worked: each account gets an
"N posts fetched" badge and the page header shows an overall status line.

This is a read-only glue-layer helper. It does NOT modify Agent-Reach or any
upstream source, adds no new runtime dependencies (stdlib only for parsing and
rendering), and involves no LLM. The fetch + map layer lives in
``agent_reach.x_fetch`` and is shared with the MCP server; this file is the
HTML-rendering consumer of it. Cookies are loaded from
``~/.agent-reach/config.yaml`` exactly as ``agent-reach configure`` wrote them.
Credentials are never written into the output HTML.

Usage (run with the Agent-Reach venv interpreter so ``twitter`` is on PATH):

    python scripts/x_board.py
    python scripts/x_board.py --file ~/.agent-reach/follow.txt -n 10
    python scripts/x_board.py --out ~/.agent-reach/x-board.html --no-open

Exit codes:
    0  all accounts fetched OK
    1  partial — some (or all) accounts errored; the page is still written/opened
    2  setup error — no cookies configured, or the follow-list is missing/empty
"""

from __future__ import annotations

import argparse
import html

# ``subprocess`` is imported (though this module no longer calls it directly) so
# the shared fetch path stays patchable as ``x_board.subprocess`` in tests.
import subprocess  # noqa: F401  (re-exported for tests)
import sys
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote as _urlquote

# Re-export the shared fetch + map layer so ``import x_board`` keeps exposing the
# full surface (back-compat for tests and any existing callers).
from agent_reach.x_fetch import (  # noqa: F401
    DEFAULT_FOLLOW_FILE,
    SAMPLE_FOLLOW_FILE,
    AccountResult,
    Post,
    XBoardError,
    build_subprocess_env,
    extract_display_name,
    fetch_accounts,
    fetch_handle,
    filter_original_posts,
    load_cookies,
    normalize_post,
    parse_follow_list,
    resolve_handles,
    resolve_twitter_exe,
)

# The output path is board-specific (HTML viewer) and stays here.
DEFAULT_OUTPUT_FILE = Path.home() / ".agent-reach" / "x-board.html"


# ── Render layer ─────────────────────────────────────────────────────────────


def _parse_dt(value: str) -> Optional[datetime]:
    """Parse an ISO-8601 or Twitter-native timestamp; ``None`` if unparseable."""
    if not value:
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        pass
    try:
        return datetime.strptime(text, "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        return None


def format_relative_time(created_at: str, now: Optional[datetime] = None) -> str:
    """Compact relative age (``now``/``30m``/``3h``/``2d``); absolute date if old
    (>= 7 days); the raw string if it can't be parsed. Pure (pass ``now``)."""
    dt = _parse_dt(created_at)
    if dt is None:
        return created_at or ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if now is None:  # pragma: no cover - exercised via tests with explicit now
        now = datetime.now(timezone.utc)
    seconds = max((now - dt).total_seconds(), 0)
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    if seconds < 7 * 86400:
        return f"{int(seconds // 86400)}d"
    return dt.astimezone(timezone.utc).strftime("%b %d, %Y")


def format_absolute_time(created_at: str) -> str:
    """Absolute UTC timestamp for hover titles; raw string if unparseable."""
    dt = _parse_dt(created_at)
    if dt is None:
        return created_at or ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


_CSS = """
* { box-sizing: border-box; }
body { margin: 0; background: #f5f7fa; color: #14171a; line-height: 1.5;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
.statusbar { position: sticky; top: 0; z-index: 10; display: flex; flex-wrap: wrap;
  justify-content: space-between; align-items: center; gap: 8px; padding: 14px 20px;
  color: #fff; font-weight: 600; box-shadow: 0 1px 4px rgba(0,0,0,.15); }
.statusbar.ok { background: #17a673; }
.statusbar.warn { background: #d9822b; }
.statusbar .mark { margin-right: 6px; }
.status-meta { font-weight: 400; font-size: .85rem; opacity: .95; }
main { max-width: 720px; margin: 0 auto; padding: 20px 16px 60px; }
.account { background: #fff; border: 1px solid #e1e8ed; border-radius: 12px;
  margin-bottom: 22px; overflow: hidden; }
.acct-head { display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
  padding: 14px 16px; border-bottom: 1px solid #eef3f6; }
.acct-head .name { font-weight: 700; }
.acct-head .handle { color: #657786; text-decoration: none; }
.acct-head .handle:hover { text-decoration: underline; }
.badge { margin-left: auto; font-size: .8rem; font-weight: 600;
  padding: 3px 10px; border-radius: 999px; }
.badge.ok { background: #e3f6ee; color: #0f7a52; }
.badge.err { background: #fdecea; color: #b3261e; }
.post { padding: 14px 16px; border-bottom: 1px solid #f2f5f7; }
.post:last-child { border-bottom: none; }
.post-text { word-wrap: break-word; margin-bottom: 8px; }
.post-meta { display: flex; align-items: center; gap: 16px; font-size: .85rem; color: #657786; }
.post-meta .permalink { margin-left: auto; color: #1d9bf0; text-decoration: none; }
.post-meta .permalink:hover { text-decoration: underline; }
.error-card { padding: 14px 16px; background: #fdf6f5; }
.error-reason { color: #b3261e; font-weight: 600; margin-bottom: 6px; }
.hint { color: #657786; font-size: .85rem; }
.hint code { background: #eef3f6; padding: 1px 5px; border-radius: 4px; }
.empty { padding: 14px 16px; color: #657786; font-style: italic; }
footer { text-align: center; color: #8a99a8; font-size: .8rem; padding: 20px; }
""".strip()


def _render_post(post: Post, now: datetime) -> str:
    text = html.escape(post.text).replace("\n", "<br>")
    rel = html.escape(format_relative_time(post.created_at, now))
    absolute = html.escape(format_absolute_time(post.created_at))
    permalink = html.escape(post.permalink, quote=True)
    return (
        '    <article class="post">\n'
        f'      <div class="post-text">{text}</div>\n'
        '      <div class="post-meta">\n'
        f'        <span class="time" title="{absolute}">{rel}</span>\n'
        f'        <span class="stat">&#9829; {post.likes}</span>\n'
        f'        <span class="stat">&#8646; {post.retweets}</span>\n'
        f'        <a class="permalink" href="{permalink}" target="_blank" rel="noopener">open &#8599;</a>\n'
        '      </div>\n'
        '    </article>'
    )


def _render_account(result: AccountResult, now: datetime) -> str:
    name = html.escape(result.display_name or ("@" + result.handle))
    handle = html.escape(result.handle)
    # URL-encode for the href path; html.escape (quote=True) the display text.
    handle_url = html.escape(_urlquote(result.handle, safe=""))
    if result.error:
        badge = '<span class="badge err">fetch failed</span>'
        inner = (
            '    <div class="error-card">\n'
            f'      <div class="error-reason">{html.escape(result.error)}</div>\n'
            '      <div class="hint">If this keeps happening, your cookies may be stale — '
            're-run <code>agent-reach configure twitter-cookies</code>.</div>\n'
            '    </div>'
        )
    else:
        badge = f'<span class="badge ok">{result.fetched_count} posts fetched</span>'
        if result.posts:
            inner = "\n".join(_render_post(p, now) for p in result.posts)
        else:
            inner = '    <div class="empty">No original posts in the fetched window.</div>'
    return (
        '  <section class="account">\n'
        '    <div class="acct-head">\n'
        f'      <span class="name">{name}</span>\n'
        f'      <a class="handle" href="https://x.com/{handle_url}" target="_blank" rel="noopener">@{handle}</a>\n'
        f'      {badge}\n'
        '    </div>\n'
        f'{inner}\n'
        '  </section>'
    )


def render_html(results: List[AccountResult], generated_at: datetime) -> str:
    """Render account results into one self-contained HTML document string.

    Inline CSS only — no external assets, fonts, or remote images. Every dynamic
    value is HTML-escaped. The renderer only ever receives display data, never
    cookies, so credentials cannot leak into the output.
    """
    if isinstance(generated_at, datetime):
        now = generated_at if generated_at.tzinfo else generated_at.replace(tzinfo=timezone.utc)
        stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    else:  # pragma: no cover - defensive; callers pass a datetime
        now = datetime.now(timezone.utc)
        stamp = str(generated_at)

    total = len(results)
    ok_count = sum(1 for r in results if not r.error)
    plural = "s" if total != 1 else ""
    if total and ok_count == total:
        status_class, mark = "ok", "&#9989;"  # ✅
        status_text = f"All {total} account{plural} OK"
    else:
        status_class, mark = "warn", "&#9888;"  # ⚠
        status_text = f"{ok_count} of {total} accounts OK"

    body = "\n".join(_render_account(r, now) for r in results)

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>X Board</title>\n"
        f"<style>{_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<header class="statusbar {status_class}">\n'
        f'  <div class="status-main"><span class="mark">{mark}</span> {html.escape(status_text)}</div>\n'
        f'  <div class="status-meta">{total} account{plural} &middot; fetched {html.escape(stamp)}</div>\n'
        "</header>\n"
        "<main>\n"
        f"{body}\n"
        "</main>\n"
        '<footer>Generated by X Board &middot; a read-only viewer over twitter-cli. '
        "No login details are stored in this file.</footer>\n"
        "</body>\n"
        "</html>\n"
    )


# ── CLI orchestration ────────────────────────────────────────────────────────


def main(argv: Optional[List[str]] = None) -> int:
    """Parse args, run the fetch→render pipeline, write+open the board.

    Returns an exit code: 0 all OK, 1 partial/all-failed (page still written),
    2 setup error (no cookies / missing or empty follow-list).
    """
    argv = sys.argv[1:] if argv is None else list(argv)
    parser = argparse.ArgumentParser(
        prog="x_board",
        description="Build a local HTML board of recent original X posts for a follow-list.",
    )
    parser.add_argument("--file", default=str(DEFAULT_FOLLOW_FILE),
                        help=f"Follow-list path (default: {DEFAULT_FOLLOW_FILE}).")
    parser.add_argument("-n", "--count", type=int, default=10,
                        help="Original posts to show per account (default: 10).")
    parser.add_argument("--out", default=str(DEFAULT_OUTPUT_FILE),
                        help=f"Output HTML path (default: {DEFAULT_OUTPUT_FILE}).")
    parser.add_argument("--no-open", action="store_true",
                        help="Do not open the page in a browser after writing it.")
    parser.add_argument("--timeout", type=int, default=60,
                        help="Per-account fetch timeout in seconds (default: 60).")
    args = parser.parse_args(argv)

    try:
        auth_token, ct0 = load_cookies()
    except XBoardError as exc:
        print(f"[setup] {exc}", file=sys.stderr)
        return 2

    try:
        handles = parse_follow_list(args.file)
    except XBoardError as exc:
        print(f"[setup] {exc}", file=sys.stderr)
        return 2
    if not handles:
        print(
            f"[setup] No handles found in {args.file}. Add one @handle per line "
            f"(see {SAMPLE_FOLLOW_FILE}).",
            file=sys.stderr,
        )
        return 2

    env = build_subprocess_env(auth_token, ct0)

    twitter_exe = resolve_twitter_exe()
    results: List[AccountResult] = []
    for handle in handles:
        print(f"  fetching @{handle} ...", file=sys.stderr)
        results.append(
            fetch_handle(handle, args.count, env, timeout=args.timeout, twitter_exe=twitter_exe)
        )

    document = render_html(results, datetime.now(timezone.utc))
    out_path = Path(args.out).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(document, encoding="utf-8")
    print(f"Wrote {out_path}", file=sys.stderr)

    if not args.no_open:
        try:
            webbrowser.open(out_path.resolve().as_uri())
        except Exception:  # pragma: no cover - browser env dependent
            print("  (could not open a browser automatically; open the file manually)", file=sys.stderr)

    ok_count = sum(1 for r in results if not r.error)
    return 0 if ok_count == len(results) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
