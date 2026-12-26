# 新机部署指南（Deploy Guide）

> 目标：把模块集搬到另一台机器。先跑 `Test-PsEnvReadiness` 查缺口，再按需补；下面的极简版覆盖大多数新机器。
> 新机器还没有模块路径时，可直接导入脚本目录的清单：`Import-Module C:\repos\scripts\PS\Deploy\Deploy.psd1`。

## 极简版

### 前置：执行策略

与 Scoop 安装前置相同，先允许当前用户运行本地脚本：

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

- 只改当前用户，不需要管理员；若报错，说明由 `MachinePolicy`/`UserPolicy` 组策略管控，需要管理员处理后再继续。
- 下载的脚本或 zip 带 Mark-of-the-Web 时，保存后执行 `Unblock-File`；`irm -OutFile` 保存的通常没有这个标记。

### 保存部署脚本

部署脚本就是仓库里的 `PS/Deploy/Deploy-CxxuPsModules.ps1`。先保存到本地，再按参数运行；保存一次可反复使用，也便于查看内容和修改参数。

```powershell
# 后文用 $deployScript 指这份副本；目录和文件名可以自定
$deployScript = "$HOME\Downloads\Deploy-CxxuPsModules.ps1"
# 镜像单独设置：换源只改这一行
$mirror = if ($env:PsGithubMirror) { ([string]$env:PsGithubMirror).TrimEnd('/') } else { 'https://gh-proxy.org' }
irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-CxxuPsModules.ps1" -OutFile $deployScript
```

- 保存下来的是同一个部署脚本，不是另一个版本；改名不影响运行。
- `$deployScript` 只在当前窗口有效；新开窗口后重新执行上面的赋值。
- 必须用 `-OutFile` 保存原始字节；Windows PowerShell 5.1 用 `>` 会写成 UTF-16，脚本解析失败。

### 运行部署

```powershell
& $deployScript
# 关闭并重开终端，profile 自动执行 init
Deploy-CompletionStack
# 再次重开终端，补全缓存就绪
```

- 只使用 Windows PowerShell 5.1 时直接运行即可；若同时没有 git，改用 `& $deployScript -Light`（见下）。
- 已部署过时，同一命令默认尝试更新：git 部署 `fetch` 后 `reset --hard` 对齐远端，会丢弃已跟踪改动与本地提交；需要保留时加 `-SafeUpdate`。离线包部署先备份旧目录再重新下载最新包。
- 需要 PowerShell 7 时用 `& $deployScript -InstallPwsh7`；默认不安装。
- 默认下载前缀为 `https://gh-proxy.org`，用于 git 克隆、raw 脚本与离线包；可用 `-GithubMirror '<镜像>'` 或持久化 `$env:PsGithubMirror` 覆盖。
- 核心 `CxxuCommand` 的内联预测要求 PowerShell 7.5 及以上（7.5/7.6 均可，7.6 基于 .NET 10 可直接加载）；版本不足时只有警告，其余功能照常。仅用 Windows PowerShell 5.1 时另有 Tab 补全（`ps51` netstandard2.0 活件），没有内联预测。
- 参数的完整说明、离线安装、开发模式与沙箱调试见 [PS/Deploy/readme.md](../Deploy/readme.md)。
- 若 `& $deployScript` 仍报“禁止运行脚本”，回到“前置：执行策略”；重开后找不到 `Deploy-CompletionStack`，说明 profile 的 `init` 未执行，同样先处理策略。

### 按需修改参数

参数较多时，一长串命令既难读也难改。把参数写进哈希表，需要哪项就取消哪行的注释：

```powershell
$deployParams = @{
    # 只有 Windows PowerShell 5.1 且不装 git 时启用
    # Light        = $true
    # 部署完成后安装 PowerShell 7
    # InstallPwsh7 = $true
    # 部署到其他目录
    # RepoPath     = 'D:\repos\scripts'
    # 使用已下载的 zip，完全离线
    # Mode         = 'Default'
    # PackagePath  = 'D:\downloads\scripts-main.zip'
}
& $deployScript @deployParams
```

- 全部注释掉时等同于不带参数运行；只改一项也可以直接写 `& $deployScript -Light`。
- 不建议用 `irm ... | iex` 直接执行：不能传参数、不方便先检查内容，5.1 下还要额外裁剪 BOM。

### 典型参数组合

- 只有 Windows PowerShell 5.1、免 git：`& $deployScript -Light`
- 标准部署（有 git，镜像克隆）：`& $deployScript`（首次安装；已部署时默认更新）
- 已部署更新并保留本地改动：`& $deployScript -SafeUpdate`
- 同时安装 PowerShell 7：`& $deployScript -InstallPwsh7`
- 已下载 zip、完全离线：`& $deployScript -Mode Default -PackagePath D:\downloads\scripts-main.zip`
- 已部署、备份后重装：`& $deployScript -Force`
- 部署到其他目录：`& $deployScript -RepoPath D:\repos\scripts`

## 0. 先查缺口

```powershell
Test-PsEnvReadiness   # 必备/可选/首跑生成物三档表格，备注列直接给补法/对比结论
Get-CxxuDependencyReport -Missing   # 按功能看外部依赖与安装建议，只读、零网络
```

- `Test-PsEnvReadiness` 看整体安装态；`Get-CxxuDependencyReport` 按功能列出外部命令、PS 模块、argc 组件与活件，缺什么、怎么补见 [Feature-Dependencies.md](Feature-Dependencies.md)。

## 1. pwsh 7

```powershell
Update-PowerShell          # 自带升级；或 winget/scoop 重装
$PSVersionTable.PSVersion  # 完整功能需要 Major >= 7；5.1 的可用范围见 Feature-Guide 的 5.1 章节
```

## 2. git + 拉仓库

> 只有 Windows PowerShell 5.1 且不安装 git 时，跳过本节，直接运行 `& $deployScript -Light`，脚本会下载离线包并写 5.1 专属 profile。

```powershell
Confirm-GitCommand         # 查 git，没有就装
git clone https://github.com/xuchaoxin1375/scripts C:/repos/scripts
# 国内先定镜像：Get-SelectedMirror（gitee/github 按需）；hosts 拉胯用 Update-GithubHosts
```

目录建议固定 `C:/repos/scripts`（profile/conda 缓存里的路径写的是这个，换地方要同步修改）。

- Windows 手动克隆前先关闭 `core.autocrlf`（`git config --global core.autocrlf false`），否则 `.sh` 的换行会被改写为 CRLF，在 git-bash 中执行失败；已在开启状态下克隆的仓库，可用 `Convert-CRLF` 批量改回 LF。
- 克隆参数 `--recursive --depth 1 --shallow-submodules` 可减少体积；需要 `ble.sh` 等子模块时保留 `--recursive`。
- 直连不通时经代理克隆：`git -c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897 clone ...`（端口按本机代理替换）；gitee 克隆可能要求登录。
- `PSModulePath` 用下一节的 `Add-EnvVar` 追加，不要直接 `setx` 覆盖既有值。
- git 读取配置报错（`~/.gitconfig` 损坏）时，备份或移除后重试：`mv ~/.gitconfig ~/.gitconfig.bak`。

## 3. PSModulePath

```powershell
Add-EnvVar -EnvVar PSModulePath -NewValue 'C:\repos\scripts\PS'   # User 级，当前会话立即生效
Get-Module -ListAvailable Test   # 能列出来即成功
```

## 4. profile（只留 `init`）

```powershell
Add-CxxuPsModuleToProfile  # 往 $profile（CurrentUserCurrentHost）写推荐块；或手抄 Config/core_ps_profile.ps1
```

conda 用户：跑 `conda init powershell` 后**重贴缓存块**（它会覆盖，贴法见 `Feature-Guide.md §5`；本机 2026-12-10 已恢复缓存方案，复现记录见 `Startup-Optimization.md §41`）；
profile 里只保留 `init`；`argc` 由 Init 接管（部署见 [Argc-Completions-Deploy](Argc-Completions-Deploy.md)），`PSCompletions`/`fnm`/`scoop-search` 已迁到组件清单（默认关，装好后用 `Enable-CxxuComponent <Id> -Persist` 启用）。`git-completion` 不需要 profile 配置：装好模块后由 `init` 自动挂载（首次补全才导入）；`carapace` 由 `init` 按 `PsCarapace` 配置注册外部 CLI 参数位 Tab 懒加载桩，默认关闭，需要时按「可选：carapace」启用。

## 5. 补全栈与第三方 PS 模块

### 分层、来源与能力

`Deploy-CompletionStack` 按“默认层 + 可选层”组织。三个概念互不替代，不要混用：

- **部署层**：默认层不联网、不装仓库外组件；可选层用 `-Include*` 显式选择。
- **依赖级别**：必需、推荐、可选、生成物，由 `Get-CxxuDependencyReport` 判定，清单见 [Feature-Dependencies](Feature-Dependencies.md)。
- **交互层**：Tab 全量索引、ListView 预测、PSFzf、参数位，见 [Feature-Guide](Feature-Guide.md) 的「补全全景速查」。

| 部署层 | 组件 | 级别 | 下载来源 | pwsh 7.5+ | Windows PowerShell 5.1 |
|---|---|---|---|---|---|
| 默认层 | `CxxuPredictor` net9 活件、`CxxuTab`、配置模板 | 生成物/必需 | 仓库内文件同步到 `~/.cxxu/bin`，零网络 | ListView 命令名预测 + Tab 模糊增补 | 仅 Tab 模糊增补（`ps51` 活件） |
| 可选层 `-IncludeArgc` | argc-completions 仓库、`argc.exe`、`yq.exe` | 推荐 | `scripts-deps` 固定版本 → 上游 GitHub（同样套镜像前缀） | Tab 参数补全 + 首参数位静态 flag | Tab 参数补全，无自动 flag 提示 |
| 可选层 `-IncludeFuzzy` | `PSFzf`、`fzf`、`zoxide` | 推荐/可选 | `PSFzf` 走 PSGallery；`fzf`/`zoxide` 走 scoop → winget/brew → `scripts-deps` → 上游 | `Ctrl+T`/`Ctrl+R`、`z`；检测到代理时不走包管理器 | 同左 |
| 可选层 `-IncludePredictor` | `CompletionPredictor` | 推荐 | PSGallery | 参数/路径内联预测 | 以模块自身要求为准 |
| 可选层 `-IncludePSCompletions` | `PSCompletions` | 可选 | PSGallery | Tab 参数补全（装后 `Enable-CxxuComponent PSCompletions -Persist`） | 同左 |
| 可选层 `-IncludeGitCompletion` | `git-completion` | 推荐 | PSGallery | `git`/`gitk` 的 Tab 补全（分支、提交、按状态过滤的文件；首次补全才导入模块） | 可用；模块须在 5.1 可见的目录中（默认安装位置与 7 不同），选项补全受 5.1 引擎限制，见 [Feature-Guide](Feature-Guide.md) 的「Windows PowerShell 5.1 兼容」 |
| 可选层 `-IncludePSReadLine51` | `PSReadLine`（仅 5.1） | 推荐 | 默认 PSGallery 最新稳定版；本机已有同版本则复制；`-PSReadLineVersion51` 可固定 | 不需要（pwsh 随附） | 2.0.0 → 最新（当前 2.4.5），启用历史预测、历史去重与 `inlineprediction` 配色；`-PSReadLine51FollowPwsh` 可跟随 pwsh 升级；重开 5.1 生效 |

- 二进制优先取 [`scripts-deps`](https://github.com/xuchaoxin1375/scripts-deps) 的固定版本，地址失效自动回退上游；`-NoMirror` 跳过转存仓库，`$env:PsDepsMirror` 可整体换前缀。版本钉子维护见 [PS/Deploy/readme.md](../Deploy/readme.md) 的转存章节。
- `-IncludePSReadLine51` 只处理 Windows PowerShell 5.1：默认从 PSGallery 取最新稳定版（与 `Install-Ps51PSReadLine` 一致），本机已有同版本时直接复制；`-PSReadLineVersion51` 可固定版本（如 2.3.6）。`-All` 会包含它（可能联网）；只需要升级时可直接运行 `Install-Ps51PSReadLine`（`-WhatIf`/`-Force`/`-Version`/`-NoGallery`/`-SourcePath`）。pwsh 升级后要跟随时用 `Sync-Ps51PSReadLine`，或给部署层加 `-PSReadLine51FollowPwsh`（与 `-PSReadLineVersion51` 互斥）；没有 pwsh 7 时同样走 PSGallery，离线用 `-SourcePath`。
- 表内组件装好后是否默认加载由组件清单决定；默认关闭的（如 `PSCompletions`、`carapace`）或曾手动停用的，再用 `Enable-CxxuComponent <Id> -Persist` 启用。`Get-CxxuComponent -Id <Id>` 会同时给出 `Install` 与 `Enable`，`Test-CxxuComponent` 的依赖警告也会带安装与启用命令。
- PSGallery 三件套由 PowerShellGet 安装，代理继承规则与 GitHub 直链不同；5.1 下环境变量可能不生效，网络受限时优先在 pwsh 7 执行，或先配系统代理。
- `git-completion` 的用户模块目录按宿主版本区分：`Install-Module git-completion -Scope CurrentUser` 在 pwsh 7 写入 `~\Documents\PowerShell\Modules`，在 5.1 写入 `~\Documents\WindowsPowerShell\Modules`。5.1 的 `PSModulePath` 默认不含 7 的用户目录，只在 7 上装过时，5.1 的 `init` 会判定模块缺失并跳过，`git`/`gitk` 回落到 argc 或原生补全；从 pwsh 7 启动的子进程继承 7 的 `PSModulePath` 时例外，但那条路径同时带模块顺序问题，不宜依赖。需要 5.1 也启用时，在 5.1 中执行 `Install-Module git-completion -Scope CurrentUser -Force`，或装入两个版本都扫描的 `Program Files\WindowsPowerShell\Modules`（需管理员权限）。5.1 下 `Deploy` 模块可导入，但完整部署流程仍建议在 pwsh 7 执行；`Deploy-CompletionStack -IncludePSReadLine51` 与 `Install-Ps51PSReadLine` 也可直接在 5.1 运行，`-IncludeGitCompletion` 在 5.1 执行时会把模块装到 5.1 的目录。装好后重开终端，再用 `Get-GitCompletionSource` 确认当前归属。
- `carapace-bin` 不纳入上述部署层；需要跨 shell 的外部 CLI 补全时，用下面的 `Deploy-Carapace` 安装，再按「可选：carapace」启用。

### 只启用补全（仓库、`PSModulePath`、profile 已就绪）

```powershell
Deploy-CompletionStack -WhatIf   # 空跑：看会同步什么
Deploy-CompletionStack           # 默认层：仅仓库内 CxxuCommand + CxxuTab，无网络、无仓库外依赖
# 重开终端；profile 的 init 按默认开关加载
```

- 默认层只同步 net9 predictor 与 5.1 Tab 两套活件，并补建用户配置模板；Tab 补全默认开启（`$env:PsTab` 未显式关闭时首个 Tab 自动加载）。
- 可选层按需追加（默认不装，避免新机拉一堆仓库外依赖）：

```powershell
Deploy-CompletionStack -IncludeArgc            # argc-completions 仓库 + argc.exe/yq.exe（并发下载）
Deploy-CompletionStack -IncludeFuzzy           # PSFzf 模块 + fzf/zoxide 二进制
Deploy-CompletionStack -IncludePredictor       # CompletionPredictor 模块
Deploy-CompletionStack -IncludePSCompletions   # PSCompletions 模块
Deploy-CompletionStack -IncludeGitCompletion   # git-completion 模块（git/gitk Tab 补全，init 自动挂载）
Deploy-CompletionStack -IncludePSReadLine51    # 仅升级 5.1 的 PSReadLine（默认最新稳定版，已有同版本则离线复制）
Deploy-CompletionStack -All                    # 以上全部（含 5.1 PSReadLine 升级）
Deploy-CompletionStack -All -SkipBinaries      # 全部但跳过 fzf/zoxide 二进制
```

- 内联预测要 pwsh 7.5+；Windows PowerShell 5.1 默认只有 Tab 菜单，命令会自动发布 `ps51` 活件（新机也会顺带准备 net9 活件）。5.1 升级 PSReadLine 2.2.6+ 后可用历史内联预测和 ListView，但插件预测仍要求 pwsh 7.2+。
- 开关默认全开（组件未安装时对应开关不产生实际效果；`PsCarapace` 默认关闭）；单关用 `Disable-PsPlugin Predictor|Tab|Fzf|Zoxide|Argc|GitCompletion|Carapace -Persist`，完整开关与优先级见 `Feature-Guide.md §7`。停用 `GitCompletion`/`Carapace` 后，当前会话已注册的 `git`/`gitk` completer 不会撤销，需重开终端才由剩余来源接管。
- 可选层需要网络。国内下载不稳定时，先 `Set-Proxy On`（或设置 `HTTPS_PROXY`/`HTTP_PROXY`）再执行；下载会自动识别代理，也可用 `-Proxy <地址>` / `-NoProxy` 单次覆盖。`Set-Proxy` 只影响当前会话（默认端口 7897，`-Port` 可改），新终端需重设或持久化 `HTTPS_PROXY`。缺少可选组件只提示，不影响默认层。
- `-IncludeArgc` 的仓库、`argc.exe` 与 `yq.exe` 会并发下载（`-NoParallel` 可串行），且不查 release API；只想单独重装 argc 或指定目录用 `Deploy-ArgcCompletions [-Root <目录>]`。
- 验收：ListView 输 `get-child` 应见 `[CxxuCommand]`；Tab 输 `get-chi` 应含 `Get-ChildItem`。不达预期按 `Feature-Guide.md §9` 的「Tab 补全自查」定位。
- 仓库、模块路径或 profile 还没配好时，先走上面的极简版或 §0~§4。

```powershell
Deploy-CompletionStack -All                       # 核心 + argc + PSFzf/zoxide + CompletionPredictor + PSCompletions + 5.1 PSReadLine
# 手动挡（等价）：
Sync-CxxuPredictor                                  # 默认层：生成/对齐 net9 predictor 与 5.1 Tab 两套活件
Deploy-ArgcCompletions                              # 可选：只装/重装 argc-completions（默认 ~/argc-completions）
Confirm-ModuleInstalled -ModuleName PSFzf -Install  # 可选：Ctrl+T/Ctrl+R
Confirm-ModuleInstalled -ModuleName CompletionPredictor -Install  # 可选：参数/路径预测
Install-Ps51PSReadLine                              # 可选：5.1 的 PSReadLine 升级（默认最新稳定版）
# 按需：Terminal-Icons（`$env:PsExtension=True` 才用得上）、PSCompletions（装后 `Enable-CxxuComponent PSCompletions -Persist`）
# 自研 CxxuPredictor 随仓库自带（PS/CxxuPredictor/，零模块安装，随 init 延迟加载）；
# 内联预测要求 pwsh 7.5+（7.6 可直接用；dll 按 net9.0 编译，加载失败再进 PS/CxxuPredictor/src 重编）；
# 5.1 Tab 版在 PS/CxxuPredictor/ps51/（netstandard2.0），由 Sync-CxxuPredictor 一并发布
```

> `argc-completions`（800+ 命令参数补全）不再默认随 `Deploy-CompletionStack` 部署；需要时加 `-IncludeArgc`，或单独运行 `Deploy-ArgcCompletions [-Root <目录>]`。首次部署、更新、开关与 5.1 注意事项见 [Argc-Completions-Deploy](Argc-Completions-Deploy.md)。

### 可选：Windows PowerShell 5.1 的 PSReadLine

5.1 自带 PSReadLine 2.0.0，缺少历史去重、历史预测、`inlineprediction` 配色与 ListView。补全栈把这个升级做成独立可选层，不影响默认层的“零网络”约定：

```powershell
Deploy-CompletionStack -IncludePSReadLine51 -WhatIf   # 先看会复制/安装什么
Deploy-CompletionStack -IncludePSReadLine51           # 默认取 PSGallery 最新稳定版（离线回退本机版本）
Deploy-CompletionStack -IncludePSReadLine51 -PSReadLineVersion51 2.3.6  # 固定版本
Deploy-CompletionStack -IncludePSReadLine51 -PSReadLine51FollowPwsh  # 跟随 pwsh 当前版本
Install-Ps51PSReadLine                                # 等价入口：默认最新稳定版
Install-Ps51PSReadLine -Version 2.3.6 -Force          # 固定/重装指定版本
Install-Ps51PSReadLine -NoGallery                     # 不联网：用本机可用的最高版本
Install-Ps51PSReadLine -NoPersistModulePath           # 只装模块，不改 User PSModulePath
Install-Ps51PSReadLine -SourcePath D:\offline\PSReadLine\2.3.6 -Force  # 完全离线，不查 pwsh
Sync-Ps51PSReadLine -CheckOnly                        # 只看两边版本，不写入
Sync-Ps51PSReadLine                                   # 跟随 pwsh 升级到新版本
```

最简单的等价手工做法是在 5.1 里直接执行（默认装 PSGallery 最新版）：

```powershell
Install-Module -Name PSReadLine -Scope CurrentUser -AllowClobber -Force
```

`Install-Ps51PSReadLine` 在这条命令外面多做三件事：记录目标版本并在 5.1 子进程里实际导入验证、持久化 User `PSModulePath`、提供同一套回退（删除版本目录）与同步入口。手工安装后仍需完全重开 5.1。

- 目标目录是 5.1 的 CurrentUser 模块目录 `~\Documents\WindowsPowerShell\Modules\PSReadLine\<版本>`；安装后会启动 5.1 子进程实际导入一次，确认版本与可加载资产可用。
- 默认目标取 PSGallery 最新稳定版（当前 2.4.5，已在 5.1.26100 验证），本机已有同版本时直接复制、不联网；`-NoGallery` 或查询失败时回退到本机可用的最高版本（通常是 pwsh 附带的 2.3.6），并打印原因。`-Version` 用于固定版本。
- 查询最新版需要联网，PowerShellGet 首次加载通常要十几秒（会先打印“正在查询…”，超过 45 秒按超时回退）。不想等或离线时用 `-NoGallery`，直接用 `-Version`/`-SourcePath` 也不会触发查询。
- 2.3.x 的模块资产目录是 `net462`，2.4.x 起改为 `netstd`（netstandard2.0），两者都能被 5.1 加载。
- **5.1 的安装不依赖 pwsh 7**：源顺序是「`-SourcePath` 指定目录 → 本机已有同版本模块（含 pwsh 7 随附的）→ PSGallery」。没有安装 pwsh 7 的机器用 `-Version <版本>` 走 PSGallery；完全离线或想固定产物时用 `-SourcePath` 指向含 `PSReadLine.psd1` 与 `net462`/`netstd` 的目录，版本以该目录 manifest 为准，同时给 `-Version` 时必须一致。`-NoGallery` 用于确保任何情况下都不联网。
- **pwsh 升级不会传导到 5.1**：5.1 这份是安装时的一次性副本，与 pwsh 模块目录没有链接或订阅关系；不使用同步入口时，pwsh 升级不会改变 5.1 的版本。想跟随时执行 `Sync-Ps51PSReadLine`（或加 `-PSReadLine51FollowPwsh` 重跑部署层），只重跑不带跟随开关的安装会按目标版本重新判断（已满足就跳过）。`Sync-Ps51PSReadLine -CheckOnly` 可先看两边版本与是否需要同步；它只跟随 pwsh 当前附带的版本，不追 PSGallery 最新，默认安装才会取最新。
- 跟随的前提是新版本仍带可加载资产（`net462`/`netstd`）；pwsh 侧只有 net6/net9 的版本会报告并跳过，5.1 保持现有版本，不降级。
- **版本共存与覆盖**：不同版本按 `PSReadLine\<版本>` 目录并存，5.1 启动时加载最高版本；升级不删除旧目录（保留回退入口），清理需先关闭所有 5.1 窗口，已加载的 DLL 会锁住文件。同一版本重装走 staging 目录 + 时间戳备份，失败自动回滚；目标版本被打开的 5.1 窗口占用时会报错并提示关闭窗口。AllUsers（`Program Files\WindowsPowerShell\Modules`）已有同版本时默认跳过，不再装第二份用户副本；要建立用户目录副本加 `-Force`。
- 默认会把 `~\Documents\WindowsPowerShell\Modules` 前插到 User 级 `PSModulePath`（已存在则跳过）。这一步是用户级验收的关键：PSReadLine 可能在 `init` 之前加载，只改运行期路径换不掉已加载的 2.0.0。加 `-NoPersistModulePath` 可跳过并只打印手动命令。
- 升级后 `init` 会在 5.1 下启用 `HistoryNoDuplicates`、`inlineprediction` 配色与历史预测；`Set-PSReadLinesAdvanced` 在 5.1 使用 `PredictionSource History` 和 ListView/InlineView，插件预测（`CxxuCommand`）仍要求 pwsh 7.2+。
- 验证：**完全重开** 5.1 窗口（不是只开新标签页），执行 `(Get-Module PSReadLine).Version` 与 `Get-PSReadLineOption | Select-Object PredictionSource, PredictionViewStyle`；前者应为目标版本，后者在支持 VT 的终端里为 `History` 与 `ListView`/`InlineView`。也应在真实交互窗口里验收，而不是只看子进程 `Import-Module`。
- 回退：关闭所有 5.1 窗口，删除 `~\Documents\WindowsPowerShell\Modules\PSReadLine\<版本>`，重开 5.1 即回到自带的 2.0.0。
- 从 pwsh 7 启动 `powershell.exe` 时，子进程可能继承 7 的 `PSModulePath` 而不含 5.1 用户模块目录；安装命令会持久化 User 级路径，`init` 也会在 5.1 下前置该目录（`Update-CxxuModulePathOrder`）。若 5.1 不跑 `init`，仍需手动把该目录加入 5.1 的 `PSModulePath`。

### 可选：carapace（由 init 注册懒加载桩）

carapace 是跨 shell 的命令行补全二进制，补外部 CLI 的参数值，不补 PowerShell cmdlet。它和 `argc-completions` 是并列关系，不是替代关系；git 仍建议由 `git-completion` 负责。效果、候选数量与三方对比见 [Feature-Guide](Feature-Guide.md) 的「carapace（可选，非默认）」。

前置条件：已按「只启用补全」完成 `init` 与补全栈；Windows PowerShell 5.1 或 pwsh 7（5.1 的 `-` 开头词、环境变量上限、空参数与编码差异由 `init` 加载时处理，见 [Feature-Guide](Feature-Guide.md) 的「carapace（可选，非默认）」）；`carapace` 位于 PATH。安装渠道三选一：`Deploy-Carapace`（推荐，Windows/macOS/Linux）、官方 GitHub Release 手工下载、包管理器（Windows `scoop`/`spc` bucket，macOS `brew`，Linux 发行版仓库或官方 `.deb`/`.rpm`/`.apk`）。

**推荐：`Deploy-Carapace`**

```powershell
Deploy-Carapace -Enable
# 只安装不启用：
Deploy-Carapace
# 同时接入 bash（Git Bash / Linux / macOS），装完后调用仓库内 bash/carapace/setup.sh：
Deploy-Carapace -Bash
Deploy-Carapace -Bash -BashLogin          # 登录 shell：改写 --login 的目标 rc
# 网络受限或需要可复现版本时，跳过 GitHub API：
Deploy-Carapace -Version 1.8.2 -Proxy http://127.0.0.1:7897
# 关闭 GitHub 加速镜像，直接连官方源：
Deploy-Carapace -NoGithubMirror
# 临时指定镜像，或强制不用 aria2c：
Deploy-Carapace -GithubMirror 'https://gh-proxy.org'
Deploy-Carapace -NoAria2
```

命令会按当前平台与架构下载官方产物（Windows 为 zip，macOS/Linux 为 tar.gz），用同版本 `checksums.txt` 校验 SHA-256，解压 `carapace` 到目标目录并加入 PATH。下载默认优先使用 `aria2c`（`--split` 与 `--max-connection-per-server` 由 `-Aria2Connections` 控制，默认 16，并启用 1M 分片），未找到 `aria2c` 或加 `-NoAria2` 时回退 `Invoke-WebRequest`。每次下载都会打印原始链接、实际使用的链接、来源（原始地址或 GitHub 加速镜像）以及实际执行命令；代理只显示“已启用”，不回显地址。GitHub 加速镜像默认读取 `$env:PsGithubMirror`（未设置时用 `https://gh-proxy.org`），`-NoGithubMirror`（别名 `-NoMirror`）或 `-GithubMirror ''` 直连，`-GithubMirror`（别名 `-Mirror`）`'<前缀>'` 本次指定。默认目录：Windows 为 `~/.cxxu/bin`，其他平台为 `~/.local/bin`；非 Windows 只把目录加入当前会话，新终端需按提示写进 shell 配置。加 `-Enable` 会同时把 `PsCarapace` 写入用户配置并在当前会话加载；不加则只安装并打印启用方式。加 `-Bash` 会在安装后调用 [bash/carapace/setup.sh](../../bash/carapace/setup.sh) 写入 bash 的 rc 标记块：默认写非登录 shell 的 `~/.bashrc`，`-BashLogin` 改写登录 shell 读取的 rc；未找到 `bash` 或 `setup.sh` 时只告警，不中断安装。`-Force` 覆盖重装，`-Version` 固定版本（本地版本更高时默认拒绝降级，确需降级加 `-AllowDowngrade`），`-Destination` 与 `-SkipPath` 用于自定义目录或测试。它不修改 profile，加载由 init 注册懒加载桩完成，首次在外部 CLI 参数位按 Tab 时实际注册。macOS 的官方产物未签名；若系统提示无法验证开发者，优先改用 `brew install carapace`，或在确认来源后按系统设置放行。

**手工渠道一：官方 GitHub Release**

1. 打开 `https://github.com/carapace-sh/carapace-bin/releases`，按平台下载：Windows 用 `carapace-bin_<版本>_windows_<架构>.zip`，macOS 用 `carapace-bin_<版本>_darwin_<架构>.tar.gz`，Linux 用 `carapace-bin_<版本>_linux_<架构>.tar.gz`（`<架构>` 为 `amd64` 或 `arm64`），并下载同版本的 `carapace-bin_<版本>_checksums.txt`。
2. 校验：Windows 用 `(Get-FileHash <文件> -Algorithm SHA256).Hash`，macOS/Linux 用 `shasum -a 256 <文件>`；与 `checksums.txt` 中对应文件名行比对，不一致时停止并重新下载。
3. 解压出 `carapace`（Windows 为 `carapace.exe`），放到 PATH 中的固定目录（例如 Windows `$env:LOCALAPPDATA\Programs\carapace`，Unix `~/.local/bin`）；macOS/Linux 需要 `chmod +x carapace`。
4. 确认 `Get-Command carapace` 与 `carapace --version`。

手工安装的升级与卸载也需手工完成：替换二进制后重开终端，PowerShell 侧由 `init` 重新生成脚本，bash 侧重新打开对应终端或 `source` 已接入的 rc；不再使用时删除该目录并从 PATH 移除。

**手工渠道二：包管理器（可选）**

```powershell
scoop install carapace-bin        # Windows，需先添加 spc bucket
```

```bash
brew install carapace             # macOS
```

Linux 优先用发行版仓库；没有时从官方 Release 安装 `.deb`、`.rpm` 或 `.apk`。包管理器版本可能滞后于上游，需要固定或最新版本时改用 `Deploy-Carapace -Version`。

**Git Bash / MSYS 与 Linux/macOS bash（可选，与 PowerShell 独立）**

Git Bash 使用同一个 `carapace.exe`，Linux/macOS 使用各自平台的二进制；接入由 bash 自己完成，不经过 `init` 或 `PsCarapace`。启用 PowerShell 组件不会自动改变 bash，反之亦然。仓库提供一键写入/卸载 rc 标记块的脚本；把 `/path/to/scripts` 换成实际克隆目录：

```sh
# 非登录 shell：写 ~/.bashrc
bash /path/to/scripts/bash/carapace/setup.sh --dry-run
bash /path/to/scripts/bash/carapace/setup.sh

# 登录 shell（macOS Terminal、Git Bash 常见）：写 ~/.bash_profile、~/.bash_login 或 ~/.profile
bash /path/to/scripts/bash/carapace/setup.sh --dry-run --login
bash /path/to/scripts/bash/carapace/setup.sh --login
```

如果二进制也还没装，可在 PowerShell 里用一条命令覆盖两边：`Deploy-Carapace -Bash`（登录 shell 用 `Deploy-Carapace -Bash -BashLogin`）。它内部调用同一个 `setup.sh`，写入内容与上面手工执行一致；重复执行只刷新同一个标记块。在 Git Bash 内也可以直接 `bash setup.sh --install`（官方 Release + SHA-256，Windows 下载 windows zip），再按需用 `--install-deps` 补齐依赖。bash 侧修改 rc 前仍建议先 `bash setup.sh --dry-run` 确认目标文件。

macOS 自带 bash 3.2 会被 carapace 拒绝，需要 `brew install bash` 并切换登录 shell；macOS 默认 zsh 不在该接入范围。平台差异、手工片段、PATH 修正原因、与 argc-completions 的共存、验收与未验证项见 [bash/carapace/README.md](../../bash/carapace/README.md)。多个候选时按两次 `<Tab>` 显示列表；`gh` 等外部命令未安装时，静态子命令仍可补全，需要仓库或登录上下文的动态候选才依赖命令本身。先在 bash 中确认 `command -v carapace` 有输出；没有则把安装目录（Git Bash 常见为 `~/.cxxu/bin` 或 `/c/scoop/shims`，Linux/macOS 常见为 `~/.local/bin`）加入 PATH。

**启用（不修改 profile）**

```powershell
Enable-CxxuComponent Carapace -Persist        # 启用；下次启动注册懒加载桩，首次外部 CLI 参数补全时加载
Enable-CxxuComponent Carapace -Persist -Now   # 或立即加载（当前会话）
Set-GitCompletionSource Carapace -Persist     # 让 carapace 接管 git/gitk
```

- `PsCarapace=True` 时 init 只计算排除项并注册外部 CLI 参数位 Tab 懒加载桩，启动阶段不执行 carapace 的注册脚本；默认关闭，未启用时没有这项开销。pwsh 7 首次外部 CLI 参数补全时一次性多花约 0.2–0.3 秒；5.1 约 0.4–0.6 秒（名称列表缓存命中，冷缓存约 1 秒；生成并执行注册脚本），之后约 0.1–0.4 秒。
- `PsGitCompletionSource` 决定 git/gitk 归属：`Auto`、`GitCompletion`、`Argc` 时 init 把 `git,gitk` 并入 `CARAPACE_EXCLUDES`；`Carapace` 时不排除，并让 argc 让路。`Argc` 不推荐用于 git：argc 上游生成的 git 补全缺 `--cached`、`--staged` 等选项；`Auto` 的顺序为 `GitCompletion` → `Carapace` → `Argc`，`Argc` 仅作兜底。切换到前三种来源不会关闭 carapace 本身，需要停止加载时另执行 `Disable-PsPlugin Carapace`（加 `-Persist` 长期生效）；已加载的 completer 按 `PsCarapace` 门控立即返回空，`git`/`gitk` 当场回落：`Carapace` 来源优先交给 `git-completion`（模块已安装且组件未关闭），否则用 `Argc`；`GitCompletion` 来源直接重新注册模块。
- 与 argc 同时启用时要注意注册顺序：两者都在首次外部 CLI 参数补全时注册，Tab 桩先加载 carapace、再注册 argc，同名 Native completer 后注册者 argc 生效，因此非 git/gitk 的重叠命令会由 argc 接管。需要 carapace 负责这些外部 CLI 时，关闭 argc（`Disable-PsPlugin Argc`，加 `-Persist` 长期生效）；关闭会立即重新注册 carapace，当前会话即接管，不必重开终端。bash 侧的顺序相反（argc 前、carapace 后），见 [bash/carapace README](../../bash/carapace/README.md)。
- 慢命令排除项写配置键 `PsCarapaceExcludes`（逗号分隔，如 `winget,uv`）；init 会把它与 git/gitk 的规则合并。未设置该键时沿用已有的 `CARAPACE_EXCLUDES`，避免覆盖旧配置。
- 旧版 profile 中的手动 carapace 片段需要删除，否则会与懒加载桩重复注册。也不要执行 carapace 文档中的 `Set-PSReadlineKeyHandler -Key Tab -Function MenuComplete`，避免覆盖本仓库的 Tab 桩。
- 版本可以不追新，但生成脚本随版本变化：懒加载或手动加载时，pwsh 7.6 及更早版本按原文匹配空结果补丁，5.1 另匹配环境变量截断、空参数、编码与 ANSI 四处补丁；匹配不到时只告警，不中断启动。
- 验收：重开终端后先按一次真实 `Tab` 触发懒加载（或 `Enable-CxxuComponent Carapace -Now`），再检查 `Get-Command carapace`、`carapace --version`、`carapace --list`（数量随版本变化，不写死）、`TabExpansion2 'scoop install ' 14` 能返回包名候选，`TabExpansion2 'gh pr ' 6` 能返回子命令。直接调用 `TabExpansion2` 不会触发 Tab 懒加载。5.1 下按真实 `Tab` 复验 `git checkout <Tab>`、`git status --sh<Tab>`，并确认菜单中文描述与输入行无零宽字符残留。
- 不需要时执行 `Disable-PsPlugin Carapace`（加 `-Persist` 长期生效）：当前会话立即停止返回候选，argc 已启用时重叠命令当场交回 argc；包管理器渠道按对应命令卸载（`scoop uninstall carapace-bin`、`brew uninstall carapace`），`Deploy-Carapace` 与手工渠道删除二进制（默认 Windows 为 `~/.cxxu/bin/carapace.exe`，其他平台为 `~/.local/bin/carapace`）并从 PATH 移除。bash 侧用 `bash /path/to/scripts/bash/carapace/setup.sh --disable`（登录 shell 加 `--login`）移除 rc 片段，与 PowerShell 侧互不影响；重复执行 `Deploy-Carapace -Bash` 只刷新同一个标记块。慢命令（`winget install`、`uv add`）会阻塞 Tab，按需写入 `PsCarapaceExcludes`。
- `Deploy-CompletionStack -All` 不包含 carapace，也没有 `-IncludeCarapace` 开关；需要时用 `Deploy-Carapace -Enable` 一步安装并启用，或先 `Deploy-Carapace` 再 `Enable-CxxuComponent Carapace -Persist -Now`。

#### 状态检查

carapace 的状态分四层；只看 `Get-Command` 只能确认二进制存在，不能确认组件启用或懒加载桩是否已注册。

| 层 | 正常表现 |
| --- | --- |
| 二进制 | `Get-Command carapace` 返回路径，`carapace --version` 返回版本 |
| 安装与启用 | 依赖报告显示 `已安装`，组件 `Enabled=True`，配置 `PsCarapace=True` |
| 运行态 | `$env:PsCarapace=True`；`CARAPACE_EXCLUDES` 与 git 来源一致；`PsCarapaceGit` 只在 carapace 接管 git 时为 `True`；`$global:PsCarapacePending=True` 表示等待首次外部 CLI 参数补全，`$global:PsCarapaceLoaded=True` 表示已加载 |
| 上下文缓存（5.1） | `Get-CxxuComponent -Id Carapace` 的 `CacheState` 为 `有效（n 小时 / 24 小时）`；显示未建立、已过期、宿主已变化或文件不完整时，下次外部 CLI 参数补全会重建 |
| 实际补全 | 首次外部 CLI 参数补全后，`TabExpansion2` 对 `gh`、`docker` 等命令返回子命令或参数候选 |

```powershell
# 二进制
Get-Command carapace
carapace --version

# 安装与启用
Get-CxxuDependencyReport -Feature '补全：外部 CLI 参数（carapace）' -Full
Get-CxxuComponent -Id Carapace | Format-List Id, Enabled, Source, Default, Lazy, Runtime, RegisteredCommands, CacheState, CachePath
Get-CxxuConfig | Where-Object Key -eq 'PsCarapace' | Format-List Key, Value, Source
doctor -Feature Carapace

# 运行态
$env:PsCarapace
$env:CARAPACE_EXCLUDES
$global:PsCarapaceGit
$global:PsCarapacePending
$global:PsCarapaceLoaded
$global:PsCarapaceScripts.Count

# 缓存清理（5.1）
Reset-PsCommandCache -WhatIf
Reset-PsCommandCache

# git/gitk 补全归属（配置值、解析值、已注册来源与回落原因）
Get-GitCompletionSource | Format-List

# 候选清单（安装、版本、启用、当前生效与安装命令）
Get-GitCompletionSource -List | Format-Table -AutoSize

# 实际补全（先按一次真实 Tab；或先执行 Enable-CxxuComponent Carapace -Now）
(TabExpansion2 'gh pr ' 6).CompletionMatches | Select-Object -First 5 -ExpandProperty CompletionText
(TabExpansion2 'docker --con' 12).CompletionMatches | Select-Object -First 5 -ExpandProperty CompletionText
```

- `PsCarapace=True` 且 `Get-Command carapace` 有输出，才说明 `init` 注册了参数位 Tab 懒加载桩；只有二进制没有开关时，`init` 不会注册 completer。`Pending=True` 是正常状态，在外部 CLI 参数位按一次 Tab 后变为 `Loaded=True`。
- `PsCarapaceGit` 为 `False`（旧会话可能为空）不是错误：`Auto` 且装有 `git-completion` 时 git/gitk 归 git-completion，carapace 只负责其他命令。把 `PsGitCompletionSource` 设为 `Carapace` 后它才变为 `True`，同时 `CARAPACE_EXCLUDES` 不再包含 `git,gitk`。
- 因此 `git diff --st<Tab>` 默认不会出现 carapace 菜单：`CARAPACE_EXCLUDES` 含 `git,gitk`，候选来自 `git-completion`。需要 carapace 接管 git 时执行 `Set-GitCompletionSource Carapace -Persist`，当前会话即会加载并注册 carapace；之后 `git diff --st<Tab>` 出现 carapace 的 `--staged`、`--stat` 等候选。
- `doctor -Feature Carapace` 是较短的汇总入口，显示 `开关 PsCarapace`、依赖与就绪结论；需要核对 git 补全归属时用 `Get-GitCompletionSource`（配置值、解析值、已注册来源与回落原因），其余开关值仍看 `Get-CxxuConfig`。它不执行交互式 Tab；先用真实 Tab 或 `Enable-CxxuComponent Carapace -Now` 触发加载，再用 `TabExpansion2` 检查候选。
- `TabExpansion2` 没有候选时，先看 `$env:PsCarapace`、`Get-Command carapace` 与 `$global:PsCarapaceLoaded`；两者都开启时，Tab 桩先加载 carapace、再注册 argc，argc 的同名 completer 后注册生效。

## 6. scoop 二进制

```powershell
Deploy-ScoopByGithubMirrors   # 国内先换源；或 Deploy-ScoopByGitee
Install-BasicSoftwares        # 基础包
Deploy-ScoopApps              # 应用包（fzf/zoxide/fnm/oh-my-posh 按需在里面）
```

> `fzf`/`zoxide` 也可由 `Deploy-CompletionStack -IncludeFuzzy` 安装：优先 scoop，其次 winget（Windows）或 brew（macOS），最后回退直接下载到 `~/.cxxu/bin`（自动加入用户 PATH）。直接下载优先取 `scripts-deps` 转存仓库的固定版本，失败再回上游 release；scoop 下载不稳定时可走这条。

## 7. python/conda

```powershell
Deploy-Python
Deploy-MiniforgeConfig
Deploy-PipConfig
Deploy-UvConfig
```

## 8. 首次 `init`（缓存自建）

```powershell
init                 # Data.json/OS 版本 env/conf 预编译自动生成
init -Timing         # 分步耗时，定位慢项（`Register-PsUxLazyLoad` 18ms 左右正常）
init -Tier Fast -Timing  # 指定启动档位看分步表；档位见 Feature-Guide 的「启动档位」
Test-PromptDelay     # prompt 延迟
```

conda 缓存（`~/.conda_hook_cache.ps1`，仅启用 conda 集成时；原始 hook 每次约 530ms）与
zoxide 缓存（`~/.zoxide_init_cache.ps1`）都是“二进制更新才重建”，平时零开销；本机 2026-12-10
起恢复 conda 缓存方案（2026-11-22 曾停用）。新开终端等一拍，`Ctrl+R` / `z` 应可用
（`Register-PsUxLazyLoad -Now` 可强制立即装；开关 `$env:PsFzf`/`$env:PsZoxide`）。

补全验收：新开终端后，ListView 输入 `get-child` 应出现 `[CxxuCommand]` 的 `Get-ChildItem`；输入 `get-chi` 后按 Tab 应包含 `Get-ChildItem`。`CxxuTab` 默认启用，首次裸命令名 Tab 才加载模块和命令表；首次与后续耗时见 [Startup-Optimization](Startup-Optimization.md) 的当前实测。函数附加摘要默认关闭，原生参数语法仍显示；需要验收摘要时，先设置 `$env:PsTabSynopsis='True'`，再补全带注释帮助的已加载函数（如 `Get-EnvVar`），菜单下方应显示 `.SYNOPSIS` 首段与参数语法，验收后设置 `$env:PsTabSynopsis='False'` 恢复默认。5.1 同样按 `get-chi<Tab>` 验收。不达预期按 [Feature-Guide](Feature-Guide.md) 的「Tab 补全自查」定位。

## 9. WT 与开机任务（按需）

- 终端配置参考 `Config/wtConf.json`（线上值可能更新过，仅供参考）。
- `Deploy-WtSettings` 把 WT 的 `settings.json` 建成指向 `Config/wtConf.json` 的符号链接；
  运行中的 WT 不保证感知目标文件更新，改完配置要完全退出并重启 WT，否则新 tab 仍按旧
  profile 与旧命令启动（典型表现：配置已改成 `pwsh`，新 tab 却还带 `-c p`，`init` 跑两次）。
- `Deploy-WtSettings` / `Deploy-VsCodeSettings_depends` 写配置；`Deploy-GitConfig` 写 gitconfig。
- 开机任务按需：`Start-StartupTasks`（拉仓库/起软件/报时+IP 双守护进程，见 `Feature-Guide.md §4`）。

## 10. 多设备差异点（每台都要看一眼）

- `PwshVar/confs/VarSet1.conf` 的 `$PC*` 主机名：新机器加自己的，不认识的别删。
- 功能开关：`~/.cxxu/config.psd1`（仓库外，本机生效；`New-CxxuConfigTemplate` 生成 SchemaVersion=2 模板，`Deploy-CompletionStack` 收尾自动补建；`Enable/Disable-CxxuComponent -Persist` 或 `Enable/Disable-PsPlugin -Persist` 管理；`Get-CxxuComponent` 看分组状态，`Get-CxxuConfig` 看平坦键；优先级环境变量 > 配置文件 > 默认值）。组件默认值与选项在仓库 `PS/Init/components.psd1`，Settings 默认值在 `PS/Init/config.defaults.psd1`；`Reset-CxxuConfig` 按两者重写用户配置，各设备拉同一仓库后执行一次即可统一到同一默认偏好（被用户级/机器级环境变量覆盖的项会列出，需先清除对应环境变量）。`-Persist` 写入前会备份旧文件，并按 v2 规范文本重写，手工注释可能被规范化。
- conda 路径：profile 缓存块里的 `$condaExe`（scoop 版在 `C:\scoop\apps\miniforge\...`，改安装位置要同步）。
- 镜像/代理：`Get-SelectedMirror`、`Update-GithubHosts`、`Deploy-ScoopApps` 按当地网络选。
- `Test-PsEnvReadiness` 收尾再跑一遍，必备全绿。默认只做本地对比（零网络）；
  想看远端有没有更新加 `-CheckRemote`（`ls-remote` 只读问远端，不动本地），表尾“建议”行给下一步：
  有更新 → `Update-ReposesConfiged`（见 §13）；已是最新 + 活件一致 → 无事可做。

## 11. 回滚

- profile 改前先备份（`Copy-Item $profile "$profile.bak"`）；`$env:PsShowProgress='False'` 可关进度条。
- 环境变量改错：注册表 `HKCU\Environment` 手工改，或对应 `Remove-EnvVar`/`Set-EnvVar`。

## 12. GitHub 加速与中央变量（国内网络决策）

- **决策**：gitee 对远程脚本执行（`irm|iex`）误报拦截、一键部署常被拦，不再作为默认源；
  改走 github + 加速前缀；部署链与远程脚本不以 gitee 为默认源。仓库更新按名单分流：
  `$CommonRepos` 走 GitHub，其余仓库走 gitee（见 §13）。
- **中央变量 `$env:PsGithubMirror`**：全仓库统一从它拿前缀。喜欢哪个镜像就持久化哪个：
  `Add-EnvVar -EnvVar PsGithubMirror -NewValue 'https://gh-proxy.org'`（以你实测最快的为准，
  `Get-AvailableGithubMirrors` 可测可用性；需要按速度选时用 `Get-FastestGithubMirror`，
  5.1 下同样并发探测，不再退化为串行）；不设则走默认 `gh-proxy.org`，
  需要自动挑选时由 `Get-GithubMirrorPrefix`（部署链）调用 `Get-SelectedMirror -Silent`，
  后者优先用 `Get-FastestGithubMirror` 的 git 传输测速并缓存一次会话；
  `Update-ReposesConfiged` 为保证更新可复现，固定使用默认值或 `-GithubMirror`，不做测速。
- **候选列表 `$env:PsGithubMirrorCandidates`**（可选）：逗号分隔，按顺序探测最快；为空时用
  `TestLinks` 内置列表。固定使用某个前缀时设置 `PsGithubMirror`，它在探测前短路。
- **两套探测实现**：PowerShell 侧 `Get-FastestGithubMirror` 只用 `git ls-remote --heads`，不调用 Python；
  `network-access` skill 的 `scripts/check_github_mirrors.py` 是独立的 raw/archive/Release/git 四类体检工具，
  不共享冷却或写入 git 配置。候选列表不是自动新鲜抓取，分别维护在 `TestLinks.psm1` 与脚本 `SEED_PREFIXES`，
  按 skill 的带日期观测同步（当前记录与实测结果见 `network-access` skill 的 `local-observations.md`）。
- **git 仓库单点**：`Update-GitMirrorConfig` 把当前前缀写进 `~/.config/git/github-mirror.inc`，
  并在全局 gitconfig 加 `includeIf "gitdir/i:C:/repos/"`；fetch 走 `insteadOf`，push 用
  `pushInsteadOf` 指回 `https://github.com:443/`（不能写成同值 no-op，否则 push 会回退到镜像）。
  选择顺序：显式 `-Prefix` > `$env:PsGithubMirror` > 未过期缓存 > `-Candidates`/`$env:PsGithubMirrorCandidates`/内置候选测速 > 直连；
  `-MaxCandidates` 控制探测数量，全部在冷却或不可用时直连。
  `gitm fetch|pull|clone` 在缓存超过 10 分钟或上次失败时先刷新；执行失败按 429/403/5xx/网络/超时写入
  `github-mirror.json` 的 `cooldowns`，按指数退避跳过并自动切换下一候选或直连重试；429 立即切走，不等待
  `Retry-After` 也不在原镜像重试（默认最多 3 次尝试，`$env:PsGithubMirrorMaxAttempts` 可调；冲突/本地错误不重试；
  clone 清理本次半成品目录）。
  `Get-GitMirrorStatus` 展示冷却；`Clear-GitMirrorCooldown` 提前解除；`Repair-GitMirrorRemoteUrls` 清理旧 remote 的嵌套镜像前缀（origin 与 pushurl）。
- **老镜像失效/旧 remote 带前缀**：先看 `git -C C:/repos/<repo> config --get remote.origin.url` 原值；若为 `https://<旧镜像>/https://github.com/...`，只改 `.inc` 不会生效。先跑 `Repair-GitMirrorRemoteUrls -Root C:/repos -WhatIf` 核对，再去掉 `-WhatIf` 执行（`-Root` 可直接指向单个仓库）；检查 `$env:PsGithubMirror` 是否仍固定旧前缀（优先于候选列表），再按需 `Update-GitMirrorConfig -Force -Candidates ...` 或 `-Prefix ''` 直连，并用 `Get-GitMirrorStatus`、`git ls-remote origin` 验证。完整步骤见 [Git/readme.md](../Git/readme.md) 的「旧镜像失效时切换」；旧 clone 未更新模块时，可用跨平台 Python 3 脚本 [PS/Git/scripts/repair_mirror_remotes.py](../Git/scripts/repair_mirror_remotes.py)（Windows/Linux/macOS，默认根目录 Windows `C:/repos`、其他平台 `~/repos`），需要同时升级旧版 `scripts` 仓库时加 `--update-scripts`（见下方「旧版本修复与升级」）。
- **一键部署的镜像与代理**：`Deploy-CxxuPsModules -GithubMirror 'https://gh-proxy.org'` 显式指定，
  同一前缀用于 git clone、raw 脚本与离线包下载；克隆失败会自动回退离线包，直连失败不再让部署中断。有可用 HTTP(S) 代理时用 `-Proxy <地址>`（未指定时读 `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`），`-NoProxy` 忽略代理参数与环境变量；代理生效时优先经代理直连 GitHub 原站（`github.com:443` 绕过 `includeIf` 改写），镜像作为备用。git clone 完成后 `remote.origin.url` 统一写回标准原站地址，更新已有仓库前会归一旧版写入的镜像 `origin`/`pushurl`，避免过期镜像 fetch 链接干扰拉取；代理只作用于本次执行，不写入 remote 或全局 git 配置，后续拉取继续用代理环境变量或 `Update-ReposesConfiged -Proxy`。参数细节见 [Deploy/readme.md](../Deploy/readme.md)。
- **统一出口**：模块内拼 raw 地址一律 `Get-RepoRawUrl -Path 'PS/...'`（自动套前缀），
  别手拼；独立脚本（`Deploy-*.ps1`，模块还没加载）内联同策略三行（见 `Deploy-GitForWindows.ps1`）。

## 13. 更新到新版本

> 设计原理见 `Live-Versions.md`（并排版本 + 指针）。前提：`git pull` 只写仓库目录，纯文本**永远不锁**随便拉；dll 活件在仓库外（`~/.cxxu/bin`），仓库版从不被加载——所以 pull 也永不撞锁。剩下唯一规矩： dll 代码随进程，重开终端才换新。

```powershell
Update-ReposesConfiged        # 批量更新：拉取后若 scripts 含 dll 变更，自动同步活件并提示重开
Sync-CxxuPredictor            # 单点操作（首次安装生成/手动修复/本地重编后分发；同时发布 net9 predictor 与 5.1 Tab；日常更新不需要执行）
```

- 直接重跑部署脚本也会更新已有部署：git 部署默认 `fetch` + `reset --hard`，保留本地改动用 `-SafeUpdate`；离线包部署先备份旧目录再重新下载。部署脚本只提示 dll 变更，不自动同步活件；需要同步时用 `Update-ReposesConfiged` 或重开终端后运行 `Deploy-CompletionStack`。
- 入口 loader 只静默装载（旧版照常使用，无警告）：版本检查使用 `Test-PsEnvReadiness` 备注列。活件并排版本存放（只新增版本目录，从不覆盖），同步不受锁限制，任何会话都可执行。
- 源域名与镜像：`Update-ReposesConfiged` 默认按名单选源——`$CommonRepos` 内的仓库走 GitHub，其余仓库（含 `$CxxuRepos`）走 gitee；`-RepoSource github|gitee` 本次强制统一源，`$PrivateRepos` 名单内仓库始终按 gitee 处理。GitHub 镜像候选顺序：显式 `-GithubMirror` > `$env:PsGithubMirror` > `-GithubMirrorCandidates` > `$env:PsGithubMirrorCandidates` > 内置候选列表（gh-proxy.org 起始）；镜像失败按 429/403/5xx/网络错误写入共享冷却并自动切换下一候选或直连，冲突与本地错误不重试。`-NoMirror` 或 `-GithubMirror ''` 直连。代理默认依次读 `HTTPS_PROXY`、`HTTP_PROXY`、`ALL_PROXY`（兼容小写形式），也可用 `-Proxy <地址>` 指定、用 `-NoProxy` 忽略环境变量。命令会把指向 `xuchaoxin1375/<仓库>` 的 http(s) `origin` 归一为 canonical 原站地址（不再把镜像前缀写进 remote），并清理旧 pushurl 中的镜像前缀、保留 gitee 等其他推送地址；SSH 与自定义远端不改写。gitee 源在凭据缺失时快速失败，不会停在交互式输入。
- 更新范围：默认处理 `$CommonRepos`，本机在 `CxxuComputers` 名单内时追加 `$CxxuRepos`；`-RepoDirs 'blogs','scripts'` 只处理列出的仓库。`-Force` 先执行 `fetch`，再执行 `reset --hard origin/<当前分支>`，会丢弃该仓库已跟踪文件的本地未提交改动；未跟踪文件不受影响。`reset` 前会核对本次 `fetch` 写入的 `FETCH_HEAD` 与 `origin/<当前分支>` 一致，不一致时取消对齐并报告失败；成功输出会说明本次实际线路（经镜像或经直连）以及 HEAD 是否变化（“已是远端最新”或旧、新提交与更新/丢弃的提交数），常规拉取同样显示是否更新及提交数。部署脚本的更新路径同样支持 `-Proxy`/`-NoProxy`，会先归一旧镜像 `origin`/`pushurl` 并用显式获取地址拉取，避免旧镜像 remote 与代理直连冲突；代理仅作用于本次调用，不写入 remote。
- 未提交改动：常规拉取前检查已跟踪文件的未提交改动，因为 `pull --rebase` 遇到这类改动会直接失败。命令改为先 `fetch` 核对远端：远端无新提交时报告“已是远端最新”并保留改动；有新提交时跳过该仓库并提示先提交或执行 `git stash`。需要丢弃这些改动时改用 `-Force`。拉取失败后按原因分别给出处理建议（本地 rebase 未完成、gitee 凭据、网络或镜像）。
- 拉取期间的 pack 维护：`fetch`/`pull` 带 `gc.auto=0` 与 `maintenance.auto=false`，不触发自动 gc/repack。原因是 repack 要删除被替换的旧 pack，Windows 上该文件被其他进程（并发 git、编辑器集成、杀毒扫描）占用时，git 会停在 `Unlink of file ... failed. Should I try again?` 的交互询问，阻塞批量更新；`-Force` 走同一条 `fetch`，不能规避。需要压缩时，在没有其他 git 操作的情况下进仓库目录执行 `git gc`。
- 拉取含 dll 变更：活件已同步完成，**重新打开终端** → 执行 `init` 即可；只有 psm1 变更：执行 `ipmox` 即可，会话变量不丢失。
- 自编译活件（`local-build.txt` 标记为 local）：`Update-ReposesConfiged` 保持活件不动并提示，不会换回仓库源；若同时有 5.1 Tab 活件更新，更新流程会用 `Sync-CxxuPredictor -Ps51Only` 只同步那一套。想跟进仓库源时，重编后重新 `Sync-CxxuPredictor -DllPath`（net9）或 `-Ps51DllPath`（5.1 Tab），或裸 `Sync-CxxuPredictor` 切回（流程见 `Live-Versions.md §10`）。
- 守护进程（报时/IP）用不上 predictor：`$env:PsPredictor='False'` 门已置（`Start-StartupBgProcesses` 继承 + 两个守护函数按 `-Command` 自断），它们永不加载/锁定 dll， `-Force` 关它们无压力（无状态，重起即回）；交互会话手动调守护函数不受影响。
- 顺序：更新函数（活件已同步）→（dll 变更时重开终端/`-Force`）→ `init` → `Test-PsEnvReadiness` 收尾。

### 旧版本修复与升级

**现象与原因**：2026-12-24 之前版本的 `Update-ReposesConfiged` 在镜像失败时只提示“改为直连重试”，并把公开仓库误提示为私有仓库；同时会把镜像前缀写进 `remote.origin.url`（如 `https://<旧镜像>/https://github.com/<owner>/<repo>.git`），有的设备还启用了旧的 `includeIf`/`insteadOf` 镜像改写，使旧版“直连”使用的 `https://github.com/...` 再次被改写到失效镜像。遇到这类旧设备不要只调整 `$PrivateRepos`，按本节统一修复。

**在线获取脚本**：旧设备本机还没有新版部署脚本或修复脚本时，先按下面的 PowerShell 块下载；依次尝试镜像、gitee、GitHub 直连，需要代理时设置 `$proxy`，同一个地址也用于后续部署或获取。只需其中一个脚本时，从 `$files` 中删去另一项。

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
$mirror = if ($env:PsGithubMirror) { ([string]$env:PsGithubMirror).TrimEnd('/') } else { 'https://gh-proxy.org' }
$rawBase = 'https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main'
$proxy = ''   # 需要代理时改为 'http://127.0.0.1:7897'
$files = @(
    'PS/Deploy/Deploy-CxxuPsModules.ps1'
    'PS/Git/scripts/repair_mirror_remotes.py'
)
foreach ($relativePath in $files) {
    $outFile = Join-Path "$HOME/Downloads" (Split-Path -Leaf $relativePath)
    $urls = @(
        "$mirror/$rawBase/$relativePath"
        "https://gitee.com/xuchaoxin1375/scripts/raw/main/$relativePath"
        "$rawBase/$relativePath"
    )
    $downloaded = $false
    foreach ($url in $urls) {
        try {
            $downloadArgs = @{ Uri = $url; OutFile = $outFile; UseBasicParsing = $true; ErrorAction = 'Stop' }
            if ($proxy) { $downloadArgs.Proxy = $proxy }
            Invoke-WebRequest @downloadArgs
            Write-Host "已下载：$outFile（$url）"
            $downloaded = $true
            break
        }
        catch {
            Write-Warning "下载失败：$url（$($_.Exception.Message)）"
        }
    }
    if (-not $downloaded) { Write-Warning "未下载：$relativePath" }
}
$deployScript = "$HOME/Downloads/Deploy-CxxuPsModules.ps1"
$repairScript = "$HOME/Downloads/repair_mirror_remotes.py"
```

**部署脚本批量修复（Windows，无需 Python）**：下载新版部署脚本后，先用 `-RepairRemotes` 扫描旧镜像 remote；它只改本机 git 配置，不 fetch、不改工作区、不推送，预览确认后再写入：

```powershell
& $deployScript -RepairRemotes -RepairRoot C:/repos -RepairDryRun
& $deployScript -RepairRemotes -RepairRoot C:/repos
```

若本机存在 `scripts` git 仓库，再运行部署脚本（有代理时传 `-Proxy $proxy`）：默认更新会把 `scripts` 对齐远端最新并再次归一其 remote，需要保留本地改动时加 `-SafeUpdate`，需要备份旧目录后重装时加 `-Force`。更新后重新打开终端执行 `init`，其余仓库的代码更新用 `Update-ReposesConfiged -NoMirror`（新版会自动归一 remote）；也可先跑 `Repair-GitMirrorRemoteUrls -Root C:/repos` 复查 remote。`-RepairRemotes` 只修旧镜像 remote，不更新其他仓库代码，也不改自定义/SSH 远端。

**跨平台修复脚本（Python 3）**：使用 [PS/Git/scripts/repair_mirror_remotes.py](../Git/scripts/repair_mirror_remotes.py)（Python 3 标准库，Windows/Linux/macOS 通用）。它先修复 `--root` 下所有仓库的旧镜像 remote（`origin` 与 `pushurl` 归一到原站地址，保留 gitee 推送地址），再按 `--update-scripts` 要求把 `scripts` 仓库更新到远端最新：

```powershell
# 预览：只打印 remote 修复与 scripts 更新计划，不写入、不执行 fetch
python -X utf8 $repairScript --root C:/repos --update-scripts --dry-run

# 执行：修复 remote 并更新 scripts 仓库
python -X utf8 $repairScript --root C:/repos --update-scripts

# 需要代理时追加 --proxy http://127.0.0.1:7897；忽略代理参数与环境变量用 --no-proxy
```

- Linux/macOS 用 `python3 -X utf8`，`--root` 省略时默认 `~/repos`。
- `scripts` 仓库默认按 `https://github.com:443/xuchaoxin1375/scripts.git`（绕过 `includeIf`/`insteadOf` 改写）获取，失败回退 gitee；`--branch` 可改目标分支，`--fetch-url` 可重复指定自定义获取地址，`--proxy <地址>` 可让 git 获取走 HTTP(S) 代理（未指定时读代理环境变量），`--no-proxy` 忽略代理参数与环境变量。
- 默认只快进：有已跟踪文件未提交、本地领先或分叉于远端时拒绝更新并给出提示；确认丢弃 `scripts` 的已跟踪改动与本地提交时加 `--force`（未跟踪文件保留）。
- 脚本不修改全局 `.inc`、`github-mirror.json` 或环境变量；`--mirror-prefix` 仅用于临时替换旧前缀，旧设备优先使用默认的移除前缀模式。

**最小 Git 引导（没有下载到新脚本时）**：先用下面的 PowerShell 命令更新 `scripts` 仓库（不依赖旧模块；`git fetch` 显式使用 `github.com:443` 绕过旧镜像改写，失败回退 gitee；`reset --hard` 会丢弃已跟踪改动，需要保留时先提交或执行 `git stash`）：

```powershell
# 直连 GitHub 需要代理时先设置（端口按本机代理替换；直连不需要时跳过）
$env:HTTPS_PROXY = 'http://127.0.0.1:7897'
$repo = 'C:/repos/scripts'
git -C $repo fetch https://github.com:443/xuchaoxin1375/scripts.git refs/heads/main:refs/remotes/origin/main
if ($LASTEXITCODE -ne 0) {
    git -C $repo fetch https://gitee.com/xuchaoxin1375/scripts.git refs/heads/main:refs/remotes/origin/main
}
if ($LASTEXITCODE -eq 0) { git -C $repo reset --hard origin/main }
```

引导更新完成后，重新打开终端并执行 `init` 加载新版模块，再运行 `Update-ReposesConfiged -NoMirror` 更新其余仓库：新版会自动把旧的嵌套镜像 remote 归一到原站地址，并正确处理镜像 403/429 等失败回退；网络正常时也可直接使用默认命令。若普通 `git fetch`/`git pull` 仍走失效镜像，执行 `Update-GitMirrorConfig -Prefix ''` 强制直连，或按 [Git/readme.md](../Git/readme.md) 的「旧镜像失效时切换」重新选择镜像。

## 14. 时效性资源清单（会过期的东西都在这里）

> 这些资源控制权在外部（镜像站/第三方仓库/上游发版），或需要人工跟进版本，会随时间失效；
> 检查列是只读命令，更新列是人工动作。自动检查不是必需，先保证只读命令可用。

| 资源 | 位置 | 现状快照 | 检查（只读） | 更新动作 | 频率 |
|---|---|---|---|---|---|
| GitHub 镜像站（内置候选） | `TestLinks.psm1` 头部 + `network-access` skill 的 `check_github_mirrors.py` 种子 | 2026-12-24 当次四类实测见 skill 的 `local-observations.md`（gh-proxy.com / ghproxy.net 四类可用） | `Get-FastestGithubMirror -Detailed`；`python -X utf8 <skill>/scripts/check_github_mirrors.py --timeout 5` | 按当次结果手工同步两处候选并更新 skill 带日期记录 | 季度 / 镜像失效时 |
| 默认镜像 `gh-proxy.org` | 各独立脚本内联 + `$env:PsGithubMirror` | OK（约 500ms） | `Test-MirrorAvailability -Url <镜像>` | 挑最快的 `Add-EnvVar PsGithubMirror` 持久化 | 同上 |
| Git for Windows 默认版 | `Deploy-GitForWindows.ps1` 的 `$url` 回退值（`-url`/`-PackagePath` 可覆盖） | `v2.55.0.windows.5`（api 实测 latest） | 查 `api.github.com/repos/git-for-windows/git/releases/latest` 的 tag | 改默认值（api 失败自动回退，不急） | 有新版时 |
| pwsh Ubuntu deb 版 | `Install-PwshUbuntu.ps1` 头部 `$pwsh_version`（一处，环境变量可覆盖） | `v7.6.6`（LTS 现行） | 查 PowerShell releases | 改头变量即可 | LTS 更新时 |
| pwsh 最新版查询（两份） | `Deploy-Pwsh7Portable.ps1` 的 `Get-LatestPowerShellDownloadUrl` / `PsEnv.psm1` 对应逻辑（均带超时；独立脚本须自包含故保留两份，改逻辑两边同步） | `v7.6.6` | 同上 | 勿两头各改各的 | 按需 |
| WT 安装包查询 | `TerminalTools.psm1:16` | 超时已加；旧死代码/自递归已修（2026-09-24） | 手动跑 `Get-LatestWindowsTerminalLink` | — | 按需 |
| `scoop.201704.xyz`（第三方域） | `Scoop.psm1:166,173` / `Deploy-GitForWindows.ps1:117` | 存活未变，但说死就死 | `Invoke-WebRequest -Method Head` 探活 | 切官方 `get.scoop.sh` | 失败时 |
| gitee `scoop-installer` forks | `Scoop.psm1`（buckets/gitee 方案） | 第三方控制，同步可能滞后 | `scoop bucket list` 看 Updated 列 | 切回官方源 + 镜像前缀 | 失败时 |
| `duzyn/scoop-cn` raw 路径 | `DevEnv.psm1:16-30` | 第三方仓库，改名/删文件即坏 | 跑一次相关 Deploy 命令 | 跟随上游改路径 | 失败时 |
| 自有 `spc` fork 同步 | `Scoop.psm1:202`（`gitee.com/xuchaoxin1375/spc`） | 自有可控 | 看 gitee 仓库同步时间 | 重跑同步 action | 半年 |
| gitcode 归档包 | `Get-CxxuPsModulePackage` 的候选源列表 | `HEAD 200` 存活（2026-09-24） | `HEAD` 探活 | 删/换 | 失败时 |
| hosts 数据（天然过期） | `Update-GithubHosts`（`raw.hellogithub.com` + GitHub520 回退） | IP 常变 | 看 hosts 尾 `# Update time` 距今 | `Update-GithubHosts`；已装定时任务则自动 | 自动（每小时+开机） |
| pip/conda 高校源 | `DevEnv.psm1` / `ConstantString.conf` / `Tools.psm1:381` | 稳定，偶改路径 | 安装失败时对照 `help.mirrorz.org` | 改 URL | 失败时 |
| `Get-SpeedUpUri` 未定义 | `PsEnv.psm1:238` / `TerminalTools.psm1:9,42` | 已修 | 跑 `Update-PowerShell` 即验 | — | — |
| net9.0 / pwsh 版本门 | `CxxuPredictor.csproj` | 7.6 可直接用；pwsh 8 发布后再复核 | — | 加载失败时重编 dll（见 `Live-Versions.md §10`） | 慢变量 |
| netstandard2.0 / 5.1 Tab | `CxxuPredictor.csproj` / `ps51` 活件 | 仅 Windows；5.1 固定在 .NET Framework 4.8 | 5.1 按 Tab 有模糊候选 | `Sync-CxxuPredictor` 重新发布 | 慢变量 |
| 文档外链（博客/商店/聚合页） | `readme.md` / `Deploy-Guide.md` | 腐烂风险，低优 | 抽查 | 换链 | 年 |
| PSGallery 第三方模块 | `Deploy-CompletionStack -Include*` | 浮动最新，不钉版 | `Test-PsEnvReadiness` | `Deploy-CompletionStack -IncludeFuzzy/-IncludePredictor/-IncludePSCompletions/-IncludeGitCompletion` | 按需 |
| 转存仓库 `scripts-deps` | `PS/Deploy/Sync-GithubDepsMirror.ps1` 的资产表 + `DevEnv.psm1` 里的 `Get-CxxuDepsMirrorAsset` | 已转存 argc、yq、fzf、zoxide 与 argc-completions 快照（2026-11-08） | `Sync-GithubDepsMirror.ps1 -WhatIf` | 跑同步脚本，把打印的钉子回填模块 | 上游发版时 |

> 更新流程见 §13（`Update-ReposesConfiged` 批量更新 + 活件同步 + 重开终端）。
