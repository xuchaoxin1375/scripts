# Git 镜像单点配置

把 GitHub 加速前缀收敛到一处：`~/.config/git/github-mirror.inc`，由全局 `includeIf` 只对
`RepoRoot` 下的仓库生效（默认 Windows 为 `C:/repos`，Linux/macOS 为 `~/repos`）。fetch 走当前可用镜像，push 仍回原站；镜像失败时按冷却退避自动切换候选或直连。

## 实现边界

GitHub 镜像有两套独立实现，互不调用，也不共享冷却状态：

| 实现 | 位置 | 负责 | 状态与依赖 |
| --- | --- | --- | --- |
| PowerShell | `PS/Git/Git.psm1`、`PS/TestLinks/TestLinks.psm1`、`PS/RepoSync/RepoSync.psm1` | git 仓库的镜像选择、测速、冷却与回退（`Update-GitMirrorConfig`、`gitm`、`Update-ReposesConfiged`） | 只用 PowerShell 与 git；状态保存在 `github-mirror.json`，不依赖 Python |
| Python（skill） | `network-access` skill 的 `scripts/check_github_mirrors.py` | 按 raw、archive、Release（Range 前若干字节）与 git 传输分别核验候选前缀 | 纯标准库；只读探测，不写 git 配置或冷却，适合跨平台体检 |

PowerShell 的核心探测是 `TestLinks` 的 `Get-FastestGithubMirror`（逐候选 `git ls-remote --heads` 计时），
不调用 Python；需要按资源类型体检或跨平台探测时，另跑 skill 脚本。两套候选列表手工同步：PowerShell 用
`TestLinks.psm1` 的 `$GithubMirrors`，Python 用 `SEED_PREFIXES`；每次实测的环境、日期与结果记录在 skill 的
`references/local-observations.md`。候选不是自动新鲜抓取，也不保存永久可用域名清单；临时覆盖用
`-Candidates` / `$env:PsGithubMirrorCandidates` / `-GithubMirrorCandidates`（PowerShell）或
`--prefix` / `--from-file`（Python）。

`PS/Git/scripts/repair_mirror_remotes.py` 是下方 `Repair-GitMirrorRemoteUrls` 的跨平台独立入口（给尚未更新模块的旧 clone 用）。默认只改本机 git remote 配置；加 `--update-scripts` 时另行把 `scripts` 仓库更新到远端最新（优先 `https://github.com:443/...` 绕过镜像改写，失败回退 gitee；默认只快进，`--force` 才重置），用于旧版 `Update-ReposesConfiged` 的统一修复升级。在线获取脚本、代理示例，以及 Windows 无 Python 时改用部署脚本 `-RepairRemotes` 批量修复 remote 的步骤，见 [Deploy-Guide.md](../docs/Deploy-Guide.md) 的「旧版本修复与升级」。它不探测镜像、不共享冷却，因此不改变上面两套探测实现的边界。

## 文件

| 文件 | 作用 |
| --- | --- |
| `~/.config/git/github-mirror.inc` | 当前前缀的 `insteadOf` + `pushInsteadOf`，由脚本生成，不要手工修改 |
| `~/.config/git/github-mirror.json` | 最近一次选择的来源、时间、候选耗时、失败标记与镜像冷却表 `cooldowns` |
| `~/.gitconfig` | `includeIf "gitdir/i:<RepoRoot>/"` 指向上面的 `.inc` |
| `$env:PSGITMIRROR_CONFIG_DIR` | 可选；覆盖镜像配置目录（测试或多环境隔离用） |

## 命令

| 命令 | 作用 |
| --- | --- |
| `Update-GitMirrorConfig` | 选前缀并写 `.inc`；支持 `-Prefix`、`-RepoRoot`（默认 Windows `C:/repos`、其他平台 `~/repos`）、`-Candidates`、`-MaxCandidates`、`-Force`、`-IgnoreCooldown`；探测失败的候选自动写入冷却 |
| `Get-GitMirrorStatus` | 只读查看前缀、缓存年龄、`includeIf`、候选耗时与仍在冷却期的镜像 |
| `Get-GitMirrorCandidates` | 返回归一化、去重、默认跳过冷却中镜像的候选列表 |
| `Get-GitMirrorFailureInfo` | 分类 git 错误文本：429 限流（含 `Retry-After`）、403、鉴权、404、5xx、网络/TLS/超时、冲突/本地错误 |
| `Register-GitMirrorFailure` | 记录一次镜像失败并计算指数退避冷却；仅镜像故障写入，鉴权/404/本地错误不拉黑 |
| `Clear-GitMirrorCooldown` | 清除指定前缀（或 `-All`）的冷却，用于镜像恢复后提前解除退避 |
| `gitm fetch/pull/clone` | 包装入口：执行前按 TTL 刷新镜像缓存；镜像失败时记录冷却并自动换下一候选或直连重试 |
| `Repair-GitMirrorRemoteUrls -Root C:/repos -WhatIf` | 移除旧 remote 的 origin 与 pushurl 中嵌套的镜像前缀；`-MirrorPrefix <前缀>` 可临时替换为新镜像前缀；`-Root` 可指向父目录或单个仓库 |

普通 `git fetch` 不探测，直接读 `.inc` 缓存；网络型命令失败后改用 `gitm`，它会在同一次调用内
根据冷却状态切换到下一候选或直连重试（默认最多 3 次，可用 `$env:PsGithubMirrorMaxAttempts` 调整；
冲突与本地错误不重试）。clone 失败会清理本次新建的半成品目录。

## 选择顺序

`Update-GitMirrorConfig` 按以下顺序取前缀：

- 显式 `-Prefix`（传空字符串强制直连；显式前缀不受冷却限制）；
- `$env:PsGithubMirror`（固定值；若该前缀处于冷却期且未指定 `-IgnoreCooldown` 则改直连）；
- 未过期的 `github-mirror.json` 缓存（缓存前缀处于冷却期时重新选择）；
- `-Candidates`、`$env:PsGithubMirrorCandidates` 或 `TestLinks` 内置列表，先过滤仍在冷却期的前缀，
  再用 `Get-FastestGithubMirror` 按 git 传输测速取最快者（`-MaxCandidates` 默认 4，0 表示全部）；
- 全部不可用或全部在冷却：空前缀，直连。

候选探测只跑 `git ls-remote --heads` 计时，不测 Release/raw；文件下载仍由各自的下载函数选路。
跨域重定向的候选按不可用处理，避免把仓库路径转给未核验域名；探测失败会写入冷却退避。

## 旧镜像失效时切换

适用于旧配置把镜像前缀写进 remote 的仓库，例如
`https://gh-proxy.org/https://github.com/<owner>/<repo>.git/`。这类 URL 不匹配 `.inc` 中的
`https://github.com/` 改写规则：只改 `.inc` 不会让它切走，旧镜像故障也不会触发该仓库的冷却记录。

1. 查看原始 remote 配置（不要只看会被 `insteadOf` 改写显示的 `git remote -v`）：
   ```powershell
   git -C C:/repos/<repo> config --get remote.origin.url
   git -C C:/repos/<repo> config --get-all remote.origin.pushurl
   ```
   输出形如 `https://<旧镜像>/https://github.com/<owner>/<repo>.git[/]` 时，先修 remote。
2. 检查 `$env:PsGithubMirror`（含持久化环境变量）：它的优先级高于 `.inc` 缓存和候选列表；若仍指向旧镜像，先清除或改为新前缀。只传 `-Candidates` 不会覆盖它，临时直连可用下一步的 `-Prefix ''`。
3. 清理或临时更新旧 remote（先预览，再执行；Linux/macOS 把示例路径换为 `~/repos` 或传实际 `-Root`）：
   ```powershell
   Repair-GitMirrorRemoteUrls -Root C:/repos -WhatIf
   Repair-GitMirrorRemoteUrls -Root C:/repos
   Repair-GitMirrorRemoteUrls -Root C:/repos/<repo> -WhatIf   # 只处理单个仓库
   Repair-GitMirrorRemoteUrls -Root C:/repos -MirrorPrefix 'https://ghproxy.net' -WhatIf   # 旧式 remote 临时换前缀
   ```
   默认把 origin 与 pushurl 中的嵌套镜像前缀移除并归一到 `https://github.com/<owner>/<repo>.git`；`-MirrorPrefix` 只替换已有镜像头，不把原本已是原站 URL 的地址加上前缀，仅作临时过渡。两者都保留 gitee 等其他推送地址。
4. 重新选镜像或回直连：
   ```powershell
   Update-GitMirrorConfig -Prefix 'https://gh-proxy.com'   # 本次显式指定，可绕过旧的环境变量
   Update-GitMirrorConfig -Force -Candidates 'https://gh-proxy.com','https://ghproxy.net'   # 清除固定前缀后按候选测速
   Update-GitMirrorConfig -Prefix ''        # 强制直连
   ```
   不传 `-Candidates` 时使用 `TestLinks` 内置候选并跳过冷却中的前缀；全部不可用会写入空前缀（直连）。
5. 验证：
   ```powershell
   Get-GitMirrorStatus
   git -C C:/repos/<repo> config --get remote.origin.url   # 应为 https://github.com/...
   git -C C:/repos/<repo> remote -v                        # 显示当前 .inc 生效后的地址
   git -C C:/repos/<repo> ls-remote origin refs/heads/main
   ```
   后续拉取可用 `gitm -C C:/repos/<repo> fetch origin`，在同一次调用内按失败类型切换下一候选或直连；429 不在原镜像重试。

`Update-ReposesConfiged` 处理范围内（`$CommonRepos` 或显式 `-RepoDirs`）的仓库会自动把指向本账号同名仓库的 http(s) origin 归一到原站地址；
不在名单内或只需单独修某个仓库时，使用 `Repair-GitMirrorRemoteUrls -Root <仓库目录>`。

### 给其他机器/旧 clone 的快速迁移命令

新版模块提供 `Repair-GitMirrorRemoteUrls`（Windows PowerShell 5.1 与 pwsh 7；Windows/Linux/macOS 可用）。
旧 clone 还没更新模块时，可用仓库随附的跨平台 Python 3 脚本（仅标准库，不依赖模块或网络，只改 git remote）：

```powershell
# 移除镜像头（推荐）：先预览，再写入
python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --dry-run
python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos

# 临时把已有镜像头换成新前缀（仅用于旧式 remote 过渡）
python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --mirror-prefix https://ghproxy.net --dry-run

# 只处理一个仓库；--root 省略时默认 Windows 为 C:/repos，Linux/macOS 为 ~/repos
python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos/<repo>
```

Linux/macOS 改用 `python3 -X utf8` 并省略 `--root`（默认 `~/repos`）。脚本会同时处理 `remote.origin.url` 与 `remote.origin.pushurl`，保留 gitee 等非 GitHub 推送地址。已更新模块的用户可直接用 PowerShell 等价入口：

```powershell
Repair-GitMirrorRemoteUrls -Root ~/repos -WhatIf
Repair-GitMirrorRemoteUrls -Root ~/repos
Repair-GitMirrorRemoteUrls -Root ~/repos -MirrorPrefix https://ghproxy.net -WhatIf
```

迁移后拉取一次，再按上面的步骤运行 `Update-GitMirrorConfig`、`Get-GitMirrorStatus` 验证；`-MirrorPrefix` 只作临时过渡，最终推荐原站 remote + `Update-GitMirrorConfig`。

旧版 `Update-ReposesConfiged` 还会把镜像前缀写回 remote，并在镜像 403 时给出“私有仓库”的误导提示；需要同时修复 remote 并把 `scripts` 仓库升级到新版时，按 [Deploy-Guide.md](../docs/Deploy-Guide.md) 的「旧版本修复与升级」使用 `repair_mirror_remotes.py --update-scripts`；旧设备尚无该脚本时，可按同节在线获取脚本，或下载新版部署脚本后用 `-RepairRemotes` 先批量修复 remote 再更新。

## 冷却与退避

镜像失败按原因写入 `github-mirror.json` 的 `cooldowns`：

- 429/限流：立即切换下一候选或直连，不在同一镜像上等待或重试；`Retry-After` 只并入后续冷却跳过时长（受上限约束）；其余基础冷却 60 秒起；403：300 秒起；5xx/网络/TLS/超时：30 秒起；
- 连续失败按 `base * 2^(failures-1)` 指数增长，默认上限 1800 秒，可用
  `$env:PsGithubMirrorCooldownSec`（基础秒数）与 `$env:PsGithubMirrorMaxCooldownSec`（上限）覆盖；
- 冷却中的前缀不会进入自动选择/候选回退；恢复后可显式 `-IgnoreCooldown` 复测，或用
  `Clear-GitMirrorCooldown -Prefix <前缀>` / `-All` 提前解除；
- `Test-MirrorAvailability` 收到 HTTP 429 时直接判本次不可用，不再对同一镜像补发 GET。

## 推送保护

`.inc` 里同时写入两条规则：

```gitconfig
[url "https://<当前前缀>/https://github.com/"]
    insteadOf = https://github.com/
[url "https://github.com:443/"]
    pushInsteadOf = https://github.com/
```

`pushInsteadOf` 的 base 必须是 `https://github.com:443/`，不能写成 `https://github.com/`：
同值时 Git 会把它当成无改写，push 仍回退到 `insteadOf` 指向的镜像。

已有仓库的 `origin` 应保存原站地址 `https://github.com/...`，不要把镜像前缀写进 remote；
`Repair-GitMirrorRemoteUrls` 可把旧 remote/pushurl 里的嵌套镜像前缀归一为原站地址。
`git remote -v` 与 `git remote get-url` 显示的是 `insteadOf` 改写后的地址；查看配置原值用
`git config --get remote.origin.url`。

## 已知限制

- 私有仓库在 `C:\repos` 下也会应用镜像前缀；镜像无法获取 GitHub 凭据，通常会认证失败，不会把凭据交给第三方。`Update-ReposesConfiged` 的私有仓库名单仍直接走源站。
- LFS 对象是否随 `.inc` 改写未验证；有 LFS 的仓库先单独测试。
- `Repair-GitMirrorRemoteUrls` 默认只扫描 `-Root`（默认 `C:\repos`）一层子目录；处理单个仓库或嵌套仓库时把 `-Root`（别名 `-RepoRoot`）指向该仓库目录。
- 镜像健康只描述当次网络/当次探测；跨平台 Python 探测可用 `network-access` skill 的 `scripts/check_github_mirrors.py`（独立实现，不共享本模块冷却，边界见「实现边界」）。

## 卸载

```powershell
git config --global --unset-all 'includeIf.gitdir/i:C:/repos/.path'
Remove-Item ~/.config/git/github-mirror.inc, ~/.config/git/github-mirror.json
```

改过 pushurl 的仓库按原样恢复；`git remote -v` 可核对。
