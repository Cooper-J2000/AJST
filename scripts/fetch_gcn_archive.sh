#!/bin/bash
# Fetch all historical GCN circulars from NASA into the catadata/gcn/archive/
# Usage: bash scripts/fetch_gcn_archive.sh
set -euo pipefail

DEST="$(cd "$(dirname "$0")/.." && pwd)/catadata/gcn/archive"
mkdir -p "$DEST"

# The temp directory is on the same filesystem as the target (under DEST's parent), so the final mv is an atomic replacement
WORK="$(mktemp -d "$(dirname "$DEST")/.fetch_gcn.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

echo "Downloading GCN circular archive from gcn.nasa.gov ..."
curl -L --fail --retry 3 -o "$WORK/archive.json.tar.gz" \
    https://gcn.nasa.gov/circulars/archive.json.tar.gz

echo "Extracting ..."
mkdir "$WORK/extract"
tar xzf "$WORK/archive.json.tar.gz" -C "$WORK/extract"

NEW="$WORK/extract/archive.json"
if [ ! -d "$NEW" ]; then
    echo "ERROR: archive.json/ directory not found in the tarball" >&2
    exit 1
fi

# The old archive is replaced only after extraction succeeds (the old directory is renamed as a backup first, deleted after success; a failed replacement rolls back)
BACKUP="$(dirname "$DEST")/archive.backup.$$"
if [ -d "$DEST" ]; then mv "$DEST" "$BACKUP"; fi
mv "$NEW" "$DEST" || {
    echo "ERROR: failed to replace the archive; rolling back to the old archive" >&2
    [ -d "$BACKUP" ] && [ ! -d "$DEST" ] && mv "$BACKUP" "$DEST"
    exit 1
}
rm -rf "$BACKUP"

echo "Done: $(ls "$DEST" | wc -l) circulars in $DEST"
