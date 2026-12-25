#!/bin/bash
# Netlify runs this before each deploy: exit 0 = skip (shows as "Canceled"), anything else = deploy.
# Only app files need a deploy; the JSON data is read straight from GitHub.
# With no build cache, Netlify sets CACHED_COMMIT_REF to the same commit as COMMIT_REF, which would
# always look unchanged, so in that case compare with the commit before this one.
base="$CACHED_COMMIT_REF"
if [ -z "$base" ] || [ "$base" = "$COMMIT_REF" ]; then base="$COMMIT_REF^"; fi
git diff --quiet "$base" "$COMMIT_REF" -- index.html nba.html sw.js manifest.webmanifest netlify.toml netlify-ignore.sh '*.png'
