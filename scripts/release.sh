#!/usr/bin/env bash
# Build the Linux executables and publish them as a GitHub release after you confirm.
# Usage:
#   scripts/release.sh v0.1.0             # full public release
#   scripts/release.sh --prerelease [tag] # dev prerelease (default: dev-YYYYMMDD-HHMM)
set -euo pipefail
cd "$(dirname "$0")/.."

PRERELEASE=0
if [ "${1:-}" = "--prerelease" ]; then
  PRERELEASE=1
  shift
fi

if [ -n "${1:-}" ]; then
  TAG="$1"
  [[ "$TAG" == dev-* || "$TAG" == *-* ]] && PRERELEASE=1
else
  TAG="dev-$(date +%Y%m%d-%H%M)"
  PRERELEASE=1
fi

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
for file in dist/Liberated-Android-Dev-Linux dist/liberated-android-dev-cli-linux; do
  [ -x "$file" ] || { echo "ERROR: missing $file"; exit 1; }
  ASSETS+=("$file")
done

KIND=$([ "$PRERELEASE" -eq 1 ] && echo "prerelease" || echo "release")
echo "GitHub $KIND $TAG (branch $BRANCH) will contain:"
printf '  %s\n' "${ASSETS[@]}"
read -r -p "Publish this $KIND to GitHub? Type yes to continue: " answer || true
[ "$answer" = "yes" ] || { echo "Cancelled."; exit 1; }

GH_ARGS=(release create "$TAG" "${ASSETS[@]}" --target "$BRANCH")
if [ "$PRERELEASE" -eq 1 ]; then
  GH_ARGS+=(--prerelease --title "Dev build: $TAG ($BRANCH)"
            --notes "Linux executables built from branch \`$BRANCH\`.")
else
  GH_ARGS+=(--title "Liberated Android Dev $TAG" --generate-notes)
fi

gh "${GH_ARGS[@]}"
gh release view "$TAG" --json url -q .url
