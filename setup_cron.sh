#!/bin/bash
# setup_cron.sh - Install a weekly cron job for Grant Finder Agent.
#
# This runs every Monday at 7:00 AM local time.
# Edit the schedule below if you prefer a different day/time.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$(which python3)"
CRON_CMD="0 7 * * 1 cd $SCRIPT_DIR && $PYTHON run_weekly.py >> grant_finder_cron.log 2>&1"

echo "Installing weekly cron job..."
echo "Schedule: Every Monday at 7:00 AM"
echo "Command: $CRON_CMD"
echo ""

# Add to crontab (preserving existing entries)
(crontab -l 2>/dev/null | grep -v "grant_finder"; echo "$CRON_CMD") | crontab -

echo "Cron job installed! Verify with: crontab -l"
echo ""
echo "To remove: crontab -e  (then delete the grant_finder line)"
