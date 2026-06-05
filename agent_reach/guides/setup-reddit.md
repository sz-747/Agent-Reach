# Reddit Setup Guide

## Description

Reddit blocks almost all direct non-browser access (including datacenter and ISP proxy IPs), and the JSON API returns 403.

Agent Reach implements Reddit search and reading via **rdt-cli**:
- **Search**: `rdt search "keyword"`
- **Read full post + comments**: `rdt read POST_ID`

Free, no proxy needed, no API Key needed, no login needed.

## Steps the Agent Can Do Automatically

1. Check whether rdt-cli is available:
```bash
which rdt && echo "installed" || echo "not installed"
```

2. If not installed, install it automatically:
```bash
pipx install rdt-cli
```

Or one-click install:
```bash
agent-reach install --env=auto --channels=reddit
```

## Usage Examples

Search Reddit content:
```bash
rdt search "python best practices" -n 5
```

Read a full post and comments:
```bash
rdt read POST_ID
```

## Steps the User Must Do Manually

None. rdt-cli is installed automatically via `agent-reach install --env=auto`.

## Fallback: Exa Search

If you have already configured Exa (via mcporter), you can also search Reddit content through Exa:

```bash
mcporter call 'exa.web_search_exa(query: "python best practices", numResults: 5, includeDomains: ["reddit.com"])'
```

rdt-cli is the currently recommended approach and works without any extra configuration.
