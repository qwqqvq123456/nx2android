#!/usr/bin/env bash
# Merges the upstream repository into this fork and decides whether a release has to be built
# (.github/workflows/sync-upstream.yml). Writes build/tag/sha/prev to $GITHUB_OUTPUT.
#   UPSTREAM=shirai91/nx2android  UPSTREAM_BRANCH=main  REPO=<fork owner/name>  FORCE=true|false
# A conflict aborts the merge, leaves the branch untouched and opens an issue: the next run retries.
set -euo pipefail

UPSTREAM="${UPSTREAM:?}"
UPSTREAM_BRANCH="${UPSTREAM_BRANCH:-main}"
REPO="${REPO:?}"
FORCE="${FORCE:-false}"
BRANCH="${GITHUB_REF_NAME:-main}"
export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:?}}"

out() { echo "$1=$2" >>"$GITHUB_OUTPUT"; }
build=false
out build false

git config user.name "nx2android sync"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

# 1. the upstream history and its tags: git describe names the bundles after the upstream version
git remote remove upstream 2>/dev/null || true
git remote add upstream "https://github.com/${UPSTREAM}.git"
fetched=false
for i in 1 2 3; do
  if git fetch --tags --prune upstream "$UPSTREAM_BRANCH"; then fetched=true; break; fi
  echo "fetch from ${UPSTREAM} failed (attempt $i), retrying"; sleep 5
done
[ "$fetched" = true ] || { echo "::error::could not fetch ${UPSTREAM}"; exit 1; }

before=$(git rev-parse HEAD)

# 2. merge: a fast-forward while the fork has no commits of its own, a merge commit otherwise
if ! git merge --no-edit "upstream/${UPSTREAM_BRANCH}"; then
  conflicts=$(git diff --name-only --diff-filter=U | head -20 | tr '\n' ' ')
  git merge --abort || true
  echo "::error::merging ${UPSTREAM}/${UPSTREAM_BRANCH} into ${BRANCH} conflicts: ${conflicts}"
  gh issue create --repo "$REPO" \
    --title "上游同步冲突：${UPSTREAM}/${UPSTREAM_BRANCH} 与 ${BRANCH} 无法自动合并" \
    --body "自动同步在 $(date -u '+%Y-%m-%d %H:%M UTC') 失败，分支未被修改。

冲突文件：\`${conflicts}\`

手动解决后下一次运行（每 8 小时）会自动继续：

\`\`\`
git fetch upstream && git merge upstream/${UPSTREAM_BRANCH}
git push origin ${BRANCH}
\`\`\`

运行记录：${GITHUB_SERVER_URL}/${REPO}/actions/runs/${GITHUB_RUN_ID}" || true
  exit 1
fi

after=$(git rev-parse HEAD)
echo "merged ${UPSTREAM}/${UPSTREAM_BRANCH}: ${before:0:7} -> ${after:0:7}"

# 3. push the merge and the upstream tags (the versions git describe reports)
if [ "$before" != "$after" ]; then
  pushed=false
  for i in 1 2 3; do
    if git push origin "HEAD:${BRANCH}"; then pushed=true; break; fi
    echo "push failed (attempt $i), retrying"; sleep 5
  done
  [ "$pushed" = true ] || { echo "::error::could not push ${BRANCH}"; exit 1; }
fi
git push origin --tags >/dev/null 2>&1 || echo "::warning::could not mirror every upstream tag"

# 4. one name per commit: v<upstream version>-sync-<commit date>-<sha>, so a rerun reuses it
base=$(git describe --tags --abbrev=0 --match 'v[0-9]*' --exclude '*-sync-*' HEAD 2>/dev/null || echo "v0.0.0")
stamp=$(git show -s --format=%cd --date=format:%Y%m%d HEAD)
short=$(git rev-parse --short=7 HEAD)
tag="${base}-sync-${stamp}-${short}"

# 5. the range the notes cover: everything since the last release of this fork
prev_tag=$(gh api "repos/${REPO}/releases?per_page=30" --jq '.[].tag_name' 2>/dev/null \
  | grep -v -x -F "$tag" | head -1 || true)
prev=""
if [ -n "$prev_tag" ] && git rev-parse -q --verify "refs/tags/${prev_tag}^{commit}" >/dev/null; then
  prev=$(git rev-parse "refs/tags/${prev_tag}^{commit}")
else
  # the first release of this fork: cover everything it gained from upstream since .github/sync-baseline,
  # the commit it stood at before this pipeline existed
  prev="$before"
  if [ -f .github/sync-baseline ]; then
    base_commit=$(head -1 .github/sync-baseline | tr -d '[:space:]')
    if [ -n "$base_commit" ] && git rev-parse -q --verify "${base_commit}^{commit}" >/dev/null \
      && git merge-base --is-ancestor "$base_commit" "$after"; then
      prev="$base_commit"
    fi
  fi
fi

# 6. build what this commit's release does not have yet: one run is enough for all of them, and a
#    platform a failed build left out (the macOS runner's capacity crunch) is the only one rebuilt later
expected='windows-x64.zip macos-arm64.zip linux-x64.zip linux-x64.AppImage linux-arm64.zip linux-arm64.AppImage'
missing=''
out missing ''
if gh release view "$tag" --repo "$REPO" >/dev/null 2>&1; then
  draft=$(gh release view "$tag" --repo "$REPO" --json isDraft --jq '.isDraft' 2>/dev/null || echo false)
  assets=$(gh release view "$tag" --repo "$REPO" --json assets --jq '.assets[].name' 2>/dev/null || true)
  for want in $expected; do
    case " ${assets} " in
    *"${want}"*) ;;
    *) missing="${missing:+${missing} }${want}" ;;
    esac
  done
  if [ "$FORCE" = true ]; then
    echo "release ${tag} exists: rebuilding every bundle (force)"
    missing=''
    build=true
    out build true
  elif [ "$draft" = true ]; then
    echo "release ${tag} is still a draft (a publish failed): rebuilding so it can be published"
    missing=''
    build=true
    out build true
  elif [ -n "$missing" ]; then
    echo "release ${tag} is missing ${missing}: building them"
    build=true
    out build true
  else
    echo "release ${tag} already has every bundle: nothing to do"
  fi
else
  build=true
  out build true
fi
out missing "$missing"

# 7. tag only what is about to be built: the bundles are named by git describe, so the tag has to
#    exist before the build, but a run that builds nothing must not leave a tag without a release
if [ "$build" = true ]; then
  if git rev-parse -q --verify "refs/tags/${tag}" >/dev/null; then
    echo "tag ${tag} already points at this commit"
  else
    git tag -a "$tag" -m "nx2android ${tag}
上游 ${UPSTREAM}@${after:0:7} 的自动构建。" HEAD
    for i in 1 2 3; do
      if git push origin "refs/tags/${tag}"; then break; fi
      echo "tag push failed (attempt $i), retrying"; sleep 5
    done
  fi
fi

out tag "$tag"
out sha "$after"
out prev "$prev"
out base "$base"
out commits "$(git rev-list --count "${prev}..${after}" 2>/dev/null || echo 0)"

{
  echo "### 上游同步"
  echo ""
  echo "- 上游：\`${UPSTREAM}/${UPSTREAM_BRANCH}\`"
  echo "- 提交：\`${before:0:7}\` → \`${after:0:7}\`"
  echo "- 版本：\`${tag}\`"
} >>"$GITHUB_STEP_SUMMARY"
