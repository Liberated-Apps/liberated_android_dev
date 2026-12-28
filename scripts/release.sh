#!/usr/bin/env bash
# Build the Linux executables and publish them as a prerelease after you confirm.
# Usage: scripts/release.sh [tag]
set -euo pipefail
cd "$(dirname "$0")/.."

TAG="${1:-dev-$(date +%Y%m%d-%H%M)}"
BRANCH=$(git rev-parse --abbrev-ref HEAD)
LOG=/tmp/ladev-release.log

[ "$BRANCH" != "main" ] || echo "Note: you are releasing from main."
if [ -n "$(git status --porcelain)" ]; then
  echo "Uncommitted changes. Commit them first so the release matches the code."
  exit 1
fi
if ! git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null 2>&1; then
  echo "Branch '$BRANCH' is not on GitHub yet. Push it first (after confirming)."
  exit 1
fi

scripts/check.sh || exit 1

echo "Building executables..."
if ! bash scripts/build-linux.sh >"$LOG" 2>&1; then
  echo "BUILD FAILED. Last 40 lines:"
  tail -n 40 "$LOG"
  exit 1
fi

ASSETS=()
for file in dist/LiberatedAndroidDev dist/android-dev; do
  [ -x "$file" ] || { echo "ERROR: missing $file"; exit 1; }
  ASSETS+=("$file")
done

echo "Release $TAG (branch $BRANCH) will contain:"
printf '  %s\n' "${ASSETS[@]}"
read -r -p "Publish this prerelease to GitHub? Type yes to continue: " answer || true
[ "$answer" = "yes" ] || { echo "Cancelled."; exit 1; }

gh release create "$TAG" "${ASSETS[@]}" \
  --prerelease \
  --target "$BRANCH" \
  --title "Dev build: $TAG ($BRANCH)" \
  --notes "Linux executables built from branch \`$BRANCH\`."

gh release view "$TAG" --json url -q .url
