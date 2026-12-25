#!/usr/bin/env bash
# Commits and pushes the data files a workflow just built.
#   bash save_data.sh "commit message" file [file ...]
# Files that don't exist are skipped. If the push still fails after 5 tries this exits 1, so the run shows a red X
# in GitHub instead of a green check with old data.
set -u
msg="$1"; shift
git config user.name "github-actions"
git config user.email "github-actions@users.noreply.github.com"
for f in "$@"; do [ -e "$f" ] && git add -- "$f"; done
if git diff --staged --quiet; then echo "No changes to save"; exit 0; fi
git commit -q -m "$msg" || { echo "::error::Could not commit: $msg"; exit 1; }
for i in 1 2 3 4 5; do
  if git pull -q --rebase --autostash && git push -q; then echo "Saved: $msg"; exit 0; fi
  git rebase --abort 2>/dev/null
  echo "Save attempt $i failed, trying again"; sleep "${SAVE_WAIT:-$((i * 5))}"
done
echo "::error::New data was built but could not be saved to the repo. The app is still showing the old data. Run this workflow again."
exit 1
