#!/usr/bin/env bash
# Copy the shared Common/cdg_common into this folder's src/ before deploying DR-13 as a Databricks App.
# Only this folder is uploaded, so the app needs its own copy. Run it before every deploy: the copy does not update
# itself. Locally the app and tests use Common/ directly, so the copy is never used here. src/cdg_common is git-ignored.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
source="$here/../Common/cdg_common"
target="$here/src/cdg_common"
[ -d "$source" ] || { echo "Cannot find $source" >&2; exit 1; }
rm -rf "$target"
cp -R "$source" "$target"
find "$target" -name __pycache__ -type d -prune -exec rm -rf {} +
echo "Copied Common/cdg_common to src/cdg_common. Now deploy this folder."
