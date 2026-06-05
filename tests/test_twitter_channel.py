# -*- coding: utf-8 -*-

from unittest.mock import Mock, patch

from agent_reach.channels.twitter import TwitterChannel


def _cp(stdout="", stderr="", returncode=0):
    m = Mock()
    m.stdout = stdout
    m.stderr = stderr
    m.returncode = returncode
    return m


# --- twitter-cli tests ---

def test_check_twitter_cli_found_and_auth_ok():
    """twitter-cli found + twitter status ok → ok."""
    channel = TwitterChannel()
    with patch("shutil.which", side_effect=lambda name: "/usr/local/bin/twitter" if name == "twitter" else None), patch(
        "subprocess.run",
        return_value=_cp(stdout="ok: true\nusername: testuser\n", returncode=0),
    ):
        status, message = channel.check()
    assert status == "ok"
    assert "twitter-cli" in message
    assert "fully available" in message


def test_check_twitter_cli_found_auth_missing():
    """twitter-cli found + not_authenticated → warn about auth."""
    channel = TwitterChannel()
    with patch("shutil.which", side_effect=lambda name: "/usr/local/bin/twitter" if name == "twitter" else None), patch(
        "subprocess.run",
        return_value=_cp(
            stderr="ok: false\nerror:\n  code: not_authenticated\n",
            returncode=1,
        ),
    ):
        status, message = channel.check()
    assert status == "warn"
    assert "Not authenticated" in message


# --- bird CLI fallback tests ---

def test_check_bird_fallback_auth_ok():
    """No twitter-cli, but bird found + bird check ok → ok."""
    channel = TwitterChannel()
    def which_side_effect(name):
        if name == "bird":
            return "/usr/local/bin/bird"
        return None
    with patch("shutil.which", side_effect=which_side_effect), patch(
        "subprocess.run",
        return_value=_cp(stdout="Authenticated as @user\n", returncode=0),
    ):
        status, message = channel.check()
    assert status == "ok"
    assert "bird" in message


def test_check_bird_fallback_auth_missing():
    """No twitter-cli, bird found but Missing credentials → warn."""
    channel = TwitterChannel()
    def which_side_effect(name):
        if name == "bird":
            return "/usr/local/bin/bird"
        return None
    with patch("shutil.which", side_effect=which_side_effect), patch(
        "subprocess.run",
        return_value=_cp(stderr="Missing credentials\n", returncode=1),
    ):
        status, message = channel.check()
    assert status == "warn"
    assert "Authentication not configured" in message


# --- neither installed ---

def test_check_nothing_installed():
    """Neither twitter-cli nor bird → warn with install hint."""
    channel = TwitterChannel()
    with patch("shutil.which", return_value=None):
        status, message = channel.check()
    assert status == "warn"
    assert "twitter-cli" in message


# --- twitter-cli preferred over bird ---

def test_twitter_cli_preferred_over_bird():
    """When both are installed, twitter-cli is used."""
    channel = TwitterChannel()
    def which_side_effect(name):
        if name == "twitter":
            return "/usr/local/bin/twitter"
        if name == "bird":
            return "/usr/local/bin/bird"
        return None
    with patch("shutil.which", side_effect=which_side_effect), patch(
        "subprocess.run",
        return_value=_cp(stdout="ok: true\n", returncode=0),
    ):
        status, message = channel.check()
    assert status == "ok"
    assert "twitter-cli" in message


# --- active backend reporting (U4) ---


class _FakeConfig:
    def __init__(self, **values):
        self._values = values

    def get(self, key, default=None):
        return self._values.get(key, default)


def test_default_backend_unchanged_twitter_cli_path():
    """x_backend unset → today's twitter-cli detection path, byte-for-byte."""
    channel = TwitterChannel()
    cfg = _FakeConfig()  # no x_backend → default twitter_cli
    with patch("shutil.which", side_effect=lambda n: "/usr/local/bin/twitter" if n == "twitter" else None), patch(
        "subprocess.run", return_value=_cp(stdout="ok: true\n", returncode=0)
    ):
        status, message = channel.check(cfg)
    assert status == "ok"
    assert "twitter-cli" in message and "fully available" in message


def test_twscrape_backend_selected_but_extra_missing():
    """x_backend=twscrape without the native-x extra → warn + remediation."""
    channel = TwitterChannel()
    cfg = _FakeConfig(x_backend="twscrape")
    # Force the twscrape import to fail regardless of what's installed.
    with patch.dict("sys.modules", {"twscrape": None}):
        status, message = channel.check(cfg)
    assert status == "warn"
    assert "agent-reach[native-x]" in message


def test_twscrape_backend_selected_and_extra_present():
    """x_backend=twscrape with the extra importable → ok, twscrape active."""
    channel = TwitterChannel()
    cfg = _FakeConfig(x_backend="twscrape")
    fake_twscrape = Mock()
    with patch.dict("sys.modules", {"twscrape": fake_twscrape}):
        status, message = channel.check(cfg)
    assert status == "ok"
    assert "twscrape" in message.lower()


def test_twscrape_check_does_not_probe_twitter_cli_binary():
    """Selecting twscrape short-circuits before any twitter-cli/bird lookup."""
    channel = TwitterChannel()
    cfg = _FakeConfig(x_backend="twscrape")
    which = Mock(return_value=None)
    fake_twscrape = Mock()
    with patch("shutil.which", which), patch.dict("sys.modules", {"twscrape": fake_twscrape}):
        status, _ = channel.check(cfg)
    assert status == "ok"
    which.assert_not_called()  # twscrape path never touches the binary detection
