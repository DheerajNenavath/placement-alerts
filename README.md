# placement-alerts

Checks the IIT Bombay placements blog every 5 minutes on GitHub Actions and sends a
push notification through [ntfy](https://ntfy.sh) for walk-ins and for posts that
mention a watched roll number or name.

Nothing personal lives in this repo. Everything private is an encrypted
GitHub Actions secret:

| Secret | What it holds |
|---|---|
| `STATE_JSON` | browser login cookies from a manual SSO login (never a password) |
| `CONFIG_JSON` | blog URL, ntfy topic, watched roll numbers and names |
| `STATE_KEY` | key that encrypts the run state kept in the Actions cache |

The workflow logs show only counts, such as "20 posts scanned, 0 alerts".

## When the login expires
You get a "Placement blog: log in again" notification. On the Mac:

    cd ~/Documents/PlacementAlerts && .venv/bin/python checker.py login && ./upload_login.sh

## Stop it
Actions → placement-alerts → ⋯ → Disable workflow.

Note: GitHub pauses scheduled workflows in repos with no activity for 60 days.
