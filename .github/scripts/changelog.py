# Builds the release notes of an automatic release from the upstream commits a sync brought in
# (.github/workflows/sync-upstream.yml, release-notes). Run by the workflow with the full history of
# the branch, so `git log prev..head` holds exactly the commits this release adds over the last one.
#   python .github/scripts/changelog.py --prev <sha> --head <sha> --tag <tag> --out notes.md
# The upstream release notes (the v* tags the range spans) come from the GitHub API; a failed call
# leaves that section out instead of failing the release.
import argparse, json, os, re, subprocess, time, urllib.request

GROUPS = [('feat', '✨ 新功能'), ('fix', '🐛 修复'), ('perf', '⚡ 性能'), ('refactor', '♻️ 重构'),
          ('docs', '📝 文档'), ('test', '✅ 测试'), ('build', '📦 构建'), ('ci', '🤖 CI 流水线'),
          ('style', '🎨 代码风格'), ('chore', '🔧 杂项')]
OTHER = ('other', '📌 其他')
MAX_PER_GROUP = 25
HEADER = re.compile(r'^(?P<type>[a-zA-Z]+)(?:\((?P<scope>[^)]*)\))?!?:\s*(?P<desc>.+)$')
PR = re.compile(r'\(#(\d+)\)\s*$')


def git(*args):
    return subprocess.run(['git', *args], capture_output=True, text=True, check=True).stdout


def api(path, token):
    req = urllib.request.Request('https://api.github.com' + path)
    req.add_header('Accept', 'application/vnd.github+json')
    req.add_header('User-Agent', 'nx2android-sync')
    if token:
        req.add_header('Authorization', 'token ' + token)
    for attempt in range(3):   # a release's notes are a nice-to-have: retry, then leave the section out
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except Exception:
            time.sleep(1.5)
    return None


def new_upstream_tags(prev, head):
    """The v* tags this range reaches for the first time, oldest first."""
    out = []
    for line in git('for-each-ref', '--format=%(refname:short)\t%(*objectname)\t%(objectname)', 'refs/tags').splitlines():
        name, deref, obj = line.split('\t')
        commit = deref or obj
        if '-sync-' in name or not re.match(r'^v\d', name):
            continue
        if subprocess.run(['git', 'merge-base', '--is-ancestor', commit, head]).returncode:
            continue   # not in this history
        if prev and not subprocess.run(['git', 'merge-base', '--is-ancestor', commit, prev]).returncode:
            continue   # already released with the previous one
        out.append(name)
    out.sort(key=lambda t: int(git('rev-list', '--count', t).strip() or 0))
    return out


def commits(prev, head):
    fmt = '%H\x1f%an\x1f%s'
    args = ['log', '--no-merges', f'--format={fmt}', f'{prev}..{head}'] if prev else ['log', '--no-merges', f'--format={fmt}', head]
    out = []
    for line in git(*args).splitlines():
        if not line.strip():
            continue
        sha, author, subject = line.split('\x1f', 2)
        out.append((sha, author, subject))
    return out


def classify(subject):
    m = HEADER.match(subject)
    if m:
        return m.group('type').lower(), m.group('desc').strip()
    return OTHER[0], subject


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--prev', default='')
    p.add_argument('--head', default='HEAD')
    p.add_argument('--tag', required=True)
    p.add_argument('--repo', required=True, help='owner/name of the fork the release is published on')
    p.add_argument('--upstream', required=True, help='owner/name of the upstream repository')
    p.add_argument('--assets-file', default='', help='the release\'s asset names, one per line')
    p.add_argument('--out', required=True)
    a = p.parse_args()

    token = os.environ.get('GITHUB_TOKEN', '')
    head_sha = git('rev-parse', '--short=7', a.head).strip()
    prev_sha = git('rev-parse', '--short=7', a.prev).strip() if a.prev else ''
    rows = commits(a.prev, a.head)

    by_type = {}
    for sha, author, subject in rows:
        kind, desc = classify(subject)
        m = PR.search(desc)
        pr = m.group(1) if m else ''
        if m:
            desc = desc[:m.start()].strip()
        by_type.setdefault(kind, []).append((sha[:7], desc, pr, author))

    lines = [f'# nx2android {a.tag}', '']
    if rows:
        span = f'`{prev_sha}` → `{head_sha}`' if prev_sha else f'首次同步至 `{head_sha}`'
        lines += [f'自动同步上游 [{a.upstream}](https://github.com/{a.upstream}) 并构建：{span}，'
                  f'共 **{len(rows)}** 个提交。', '']
    else:
        lines += [f'本次没有新的上游提交：上游 [{a.upstream}](https://github.com/{a.upstream}) 自上一版本以来'
                  f'没有变化，或本版本由已同步的提交重新构建。当前对应上游 `{head_sha}`。', '']
    lines += ['| 项目 | 内容 |', '| --- | --- |',
              f'| 版本 | `{a.tag}` |',
              f'| 上游提交 | `{head_sha}` |',
              f'| 提交数 | {len(rows)} |',
              f'| 上游提交时间 | {git("show", "-s", "--format=%cd", "--date=format:%Y-%m-%d %H:%M UTC", a.head).strip()} |',
              f'| 完整对比 | [查看 diff](https://github.com/{a.repo}/compare/{prev_sha}...{head_sha}) |'
              if prev_sha and prev_sha != head_sha else f'| 完整对比 | [上游仓库](https://github.com/{a.upstream}) |', '']

    tags = new_upstream_tags(a.prev, a.head)
    if tags:
        lines += ['## 上游版本更新', '']
        for t in tags:
            lines.append(f'- **[{t}](https://github.com/{a.upstream}/releases/tag/{t})** 已合入本版本')
        lines.append('')
        for t in tags:
            rel = api(f'/repos/{a.upstream}/releases/tags/{t}', token)
            body = (rel or {}).get('body') or ''
            if not body.strip():
                continue
            body = body.strip()
            if len(body) > 3000:
                body = body[:3000].rstrip() + '\n\n…（上游说明过长，已截断）'
            lines += [f'<details><summary>上游 {t} 的发布说明</summary>', '', body, '', '</details>', '']

    if by_type:
        lines += ['## 本版本变更', '']
    order = [k for k, _ in GROUPS] + ['other']
    labels = dict(GROUPS); labels.update({OTHER[0]: OTHER[1]})
    for kind in order:
        items = by_type.get(kind)
        if not items:
            continue
        lines += [f'### {labels.get(kind, kind)}（{len(items)}）', '']
        for sha, desc, pr, author in items[:MAX_PER_GROUP]:
            link = f'https://github.com/{a.upstream}/commit/{sha}'
            tail = f' ([#{pr}](https://github.com/{a.upstream}/pull/{pr}))' if pr else ''
            lines.append(f'- [{sha}]({link}) {desc}{tail}')
        if len(items) > MAX_PER_GROUP:
            lines.append(f'- …另有 {len(items) - MAX_PER_GROUP} 个提交，见上方完整对比')
        lines.append('')

    assets = []
    if a.assets_file and os.path.isfile(a.assets_file):
        assets = [line.strip() for line in open(a.assets_file, encoding='utf-8') if line.strip()]
    platforms = [('windows-x64.zip', 'Windows (x64)'), ('macos-arm64.zip', 'macOS (Apple Silicon)'),
                 ('linux-x64.zip', 'Linux (x64)'), ('linux-x64.AppImage', 'Linux (x64) · AppImage'),
                 ('linux-arm64.zip', 'Linux (arm64)'), ('linux-arm64.AppImage', 'Linux (arm64) · AppImage')]
    table = []
    for suffix, label in platforms:
        name = next((f for f in assets if f.endswith(suffix)), '')
        table.append(f'| {label} | ' + (f'`{name}`' if name else '本次未包含，下次运行自动补齐') + ' |')
    missing = [label for suffix, label in platforms if not any(f.endswith(suffix) for f in assets)]

    lines += ['## 下载', '', '| 平台 | 文件 |', '| --- | --- |', *table, '']
    if missing:
        lines += [f'> 本次缺 {"、".join(missing)}（多为 macOS runner 排队），已发布的其余平台可直接使用；'
                  '下一次运行会补齐缺失的产物并更新本页。', '']
    lines += [f'由 [`sync-upstream.yml`](https://github.com/{a.repo}/blob/main/.github/workflows/sync-upstream.yml) '
              '每 8 小时自动生成。', '']

    with open(a.out, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines))
    print(f'{a.out}: {len(rows)} commits, {len(tags)} upstream tags')


if __name__ == '__main__':
    main()
