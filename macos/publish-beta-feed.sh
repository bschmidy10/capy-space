#!/usr/bin/env bash
# Rebuild and publish the beta update feed: beta-appcast.xml on the rolling "beta-channel" release, which Capy Space
# reads while Get Beta Updates is on. It lists the newest beta and the newest regular release (merge-appcast.py),
# so people on beta also get regular releases. Run by macos-publish-beta.yml with --beta <new beta's appcast.xml>,
# and by macos-publish.yml after a regular release with no arguments.
#
# Needs GH_TOKEN, GH_REPO, SPARKLE_PRIVATE_KEY and GITHUB_SHA; runs on macOS (Sparkle's sign_update).
set -euo pipefail
cd "$(dirname "$0")"
: "${GH_REPO:?}" "${SPARKLE_PRIVATE_KEY:?}" "${GITHUB_SHA:?}"
private_key="$SPARKLE_PRIVATE_KEY"
unset SPARKLE_PRIVATE_KEY

work="$(mktemp -d "${RUNNER_TEMP:-/tmp}/capy-beta-feed.XXXXXX")"
trap 'rm -rf "$work"' EXIT

has_beta_release=0
gh release view beta-channel --json tagName >/dev/null 2>&1 && has_beta_release=1
if [[ $# -eq 0 && $has_beta_release -eq 0 ]]; then
  echo "No beta feed yet: nothing to refresh."
  exit 0
fi

inputs=()
if curl --fail --silent --show-error --location --proto '=https' \
     "https://github.com/$GH_REPO/releases/latest/download/appcast.xml" -o "$work/stable.xml"; then
  inputs+=("$work/stable.xml")
else
  echo "No regular release feed yet."
fi
if [[ $has_beta_release -eq 1 ]] && gh release download beta-channel --pattern beta-appcast.xml --dir "$work/current"; then
  inputs+=("$work/current/beta-appcast.xml")
fi
python3 merge-appcast.py --out "$work/beta-appcast.xml" "$@" ${inputs[@]+"${inputs[@]}"}

# Sign the feed itself (SURequireSignedFeed): the same tools and key as the regular feed in macos.yml.
sparkle_version=2.10.1
package="Sparkle-$sparkle_version.tar.xz"
tools="$work/sparkle"
mkdir "$tools"
digest="$(gh api "repos/sparkle-project/Sparkle/releases/tags/$sparkle_version" --jq ".assets[] | select(.name == \"$package\") | .digest")"
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
curl --fail --silent --show-error --location --proto '=https' \
  "https://github.com/sparkle-project/Sparkle/releases/download/$sparkle_version/$package" -o "$tools/$package"
printf '%s  %s\n' "${digest#sha256:}" "$tools/$package" | shasum -a 256 -c
tar -xf "$tools/$package" -C "$tools"
printf '%s\n' "$private_key" | "$tools/bin/sign_update" --ed-key-file - "$work/beta-appcast.xml"
printf '%s\n' "$private_key" | "$tools/bin/sign_update" --ed-key-file - --verify "$work/beta-appcast.xml"
unset private_key

if [[ $has_beta_release -eq 0 ]]; then
  gh release create beta-channel --prerelease --target "$GITHUB_SHA" --title "Beta update feed" \
    --notes "The update feed Capy Space reads while Get Beta Updates is on. Download betas from their own releases."
fi
gh release upload beta-channel "$work/beta-appcast.xml" --clobber
echo "Published the beta feed."
