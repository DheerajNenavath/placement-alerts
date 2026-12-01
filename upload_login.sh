#!/bin/bash
# Run on your Mac after `checker.py login` to send the fresh login to GitHub.
# Needs the GitHub CLI (brew install gh; gh auth login). Never prints cookie values.
set -euo pipefail
cd "$(dirname "$0")"
gh secret set STATE_JSON --repo DheerajNenavath/placement-alerts < state.json
gh workflow run check.yml --repo DheerajNenavath/placement-alerts
echo "New login uploaded; a check is running on GitHub now."
