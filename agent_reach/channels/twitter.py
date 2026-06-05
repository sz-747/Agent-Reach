# -*- coding: utf-8 -*-
"""Twitter/X — check if twitter-cli or bird CLI is available."""

import shutil
import subprocess

from .base import Channel


class TwitterChannel(Channel):
    name = "twitter"
    description = "Twitter/X tweets"
    backends = ["twitter-cli", "bird CLI (legacy)"]
    tier = 1

    def can_handle(self, url: str) -> bool:
        from urllib.parse import urlparse
        d = urlparse(url).netloc.lower()
        return "x.com" in d or "twitter.com" in d

    def check(self, config=None):
        # The active X fetch backend (config ``x_backend``, default twitter_cli)
        # decides what "ready" means. The twscrape backend is opt-in (the native-x
        # extra), so when it is selected we report its readiness instead of the
        # twitter-cli binary's — and flag a selected-but-uninstalled extra before a
        # fetch hits it.
        if self._active_backend(config) == "twscrape":
            return self._check_twscrape_backend()

        # Default path (unchanged): prefer twitter-cli, fall back to bird/birdx.
        twitter = shutil.which("twitter")
        bird = shutil.which("bird") or shutil.which("birdx")

        if twitter:
            return self._check_twitter_cli(twitter)
        elif bird:
            return self._check_bird(bird)
        else:
            return "warn", (
                "Twitter CLI not installed. Installation:\n"
                "  pipx install twitter-cli\n"
                "or:\n"
                "  uv tool install twitter-cli"
            )

    def _active_backend(self, config=None) -> str:
        """Resolve the configured X fetch backend name (default ``twitter_cli``)."""
        try:
            from agent_reach.config import DEFAULT_X_BACKEND, Config

            cfg = config if config is not None else Config()
            return str(cfg.get("x_backend", DEFAULT_X_BACKEND)).lower()
        except Exception:
            return "twitter_cli"

    def _check_twscrape_backend(self):
        """Report readiness of the opt-in twscrape backend (native-x extra)."""
        try:
            import twscrape  # noqa: F401  (presence probe only)
        except ImportError:
            return "warn", (
                "X backend is set to 'twscrape' but the native-x extra is not installed.\n"
                "  Fix: pip install agent-reach[native-x]\n"
                "  Or set x_backend back to twitter_cli (the default) in "
                "~/.agent-reach/config.yaml"
            )
        return "ok", (
            "X backend 'twscrape' active (native-x extra installed; cookie-seeded, "
            "in-process fetch). twitter_cli remains the default fallback."
        )

    def _check_twitter_cli(self, binary: str):
        try:
            r = subprocess.run(
                [binary, "status"], capture_output=True,
                encoding="utf-8", errors="replace", timeout=10
            )
            output = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 0 and "ok: true" in output:
                return "ok", (
                    "twitter-cli fully available (search, read tweets, timeline, long-form/Article, "
                    "user lookup, thread)"
                )
            if "not_authenticated" in output:
                return "warn", (
                    "twitter-cli installed but Not authenticated. Setup:\n"
                    "  export TWITTER_AUTH_TOKEN=\"xxx\"\n"
                    "  export TWITTER_CT0=\"yyy\"\n"
                    "or make sure you are logged in to x.com in a browser"
                )
            return "warn", (
                "twitter-cli installed but authentication check failed. Run:\n"
                "  twitter -v status for detailed information"
            )
        except Exception:
            return "warn", "twitter-cli installed but connection failed"

    def _check_bird(self, binary: str):
        try:
            r = subprocess.run(
                [binary, "check"], capture_output=True,
                encoding="utf-8", errors="replace", timeout=10
            )
            output = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 0:
                return "ok", "bird CLI available (read, search tweets, including long-form/X Article)"
            if "Missing credentials" in output or "missing" in output.lower():
                return "warn", (
                    "bird CLI installed but Authentication not configured. Set environment variables:\n"
                    "  export AUTH_TOKEN=\"xxx\"\n"
                    "  export CT0=\"yyy\""
                )
            return "warn", (
                "bird CLI installed but authentication check failed."
            )
        except Exception:
            return "warn", "bird CLI installed but connection failed"
