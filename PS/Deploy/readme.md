[toc]

## 说明

- 本目录提供 PowerShell 模块集的部署脚本，部署入口为 `Deploy-CxxuPsModules.ps1`；保存到本地后按参数运行。
- 模块面向 PowerShell 7 编写（`CxxuPredictor` 需 7.5+，7.6 可直接用），部署脚本同时支持 Windows PowerShell 5.1 与 PowerShell 7，允许先部署模块再安装 PowerShell 7。
- 默认不安装 PowerShell 7；需要时显式加 `-InstallPwsh7`。
- 默认下载前缀为 `https://gh-proxy.org`，用于 git 克隆、raw 脚本与离线包；可用 `-GithubMirror` 或 `$env:PsGithubMirror` 替换。克隆失败会自动回退离线包。
- 有可用 HTTP(S) 代理时用 `-Proxy <地址>`（如 `-Proxy http://127.0.0.1:7897`），未指定时读取 `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`（兼容小写），`-NoProxy` 忽略代理环境变量与 `-Proxy`。代理生效时优先经代理直连 GitHub 原站，镜像作为备用；代理只作用于本次执行，不写入 remote URL 或全局 git 配置。该参数覆盖仓库克隆/更新及本脚本的 raw/离线包下载；Git for Windows 或 PowerShell 7 安装包由对应独立脚本下载，安装阶段受限时仍需配置系统代理或代理环境变量。
- `remote.origin.url` 始终保存标准原站地址（如 `https://github.com/xuchaoxin1375/scripts.git`），镜像或代理只用于当前传输；更新已有仓库时会先归一旧版写入的镜像前缀 `origin`/`pushurl`，避免过期镜像 fetch 链接干扰拉取。后续拉取需要代理时继续设置代理环境变量，或给 `Update-ReposesConfiged` 传 `-Proxy`。
- 目标目录已存在时默认尝试更新：git 部署 `fetch` 后 `reset --hard` 对齐远端；离线包部署先备份旧目录再重新下载最新包。保留本地改动用 `-SafeUpdate`，重装用 `-Force`。
- 部署或更新完成后需重开终端并执行 `init`；若包含 dll 变更，按脚本提示运行 `Deploy-CompletionStack` 或 `Update-ReposesConfiged` 同步活件。Windows PowerShell 5.1 的可用功能与限制见 [Feature-Guide.md](../docs/Feature-Guide.md) 的 5.1 兼容章节。
- 查看功能依赖与安装状态：运行 `Get-CxxuDependencyReport`，只读、默认零网络；完整清单与安装建议见 [Feature-Dependencies.md](../docs/Feature-Dependencies.md)。
- 本文示例统一使用两个变量：`$mirror`（下载镜像）与 `$deployScript`（部署脚本副本），两者都在「准备部署脚本」中赋值；新开终端窗口后需重新执行该节。

## 前置：执行策略

与 Scoop 安装前置相同，先允许当前用户运行本地脚本：

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
```

- 只改当前用户，不需要管理员；若报错，说明由 `MachinePolicy`/`UserPolicy` 组策略管控，需要管理员处理后再继续。
- 下载的脚本或 zip 带 Mark-of-the-Web 时，保存后执行 `Unblock-File`；`irm -OutFile` 保存的通常没有这个标记。

## 准备部署脚本

部署脚本本身是仓库中的 [Deploy-CxxuPsModules.ps1](Deploy-CxxuPsModules.ps1)。从网络部署时，先把脚本保存到本地，再运行；保存一次即可反复使用，也便于先查看内容、按需修改参数。

```powershell
# 后文用 $deployScript 指这份副本；目录和文件名都可以自定
$deployScript = "$HOME\Downloads\Deploy-CxxuPsModules.ps1"
# 镜像单独设置：换源只改这一行
$mirror = if ($env:PsGithubMirror) { ([string]$env:PsGithubMirror).TrimEnd('/') } else { 'https://gh-proxy.org' }
irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-CxxuPsModules.ps1" -OutFile $deployScript
```

- 保存下来的是仓库里同一个脚本，不是另一个版本。文件名只用于识别，改成其他名字也能运行。
- `$deployScript` 只在当前终端窗口有效；新开窗口后重新执行上面的赋值。
- 保存必须用 `-OutFile`：它写出原始字节。Windows PowerShell 5.1 用 `>` 会把脚本写成 UTF-16，叠加脚本自带的 BOM 后解析失败。
- 默认镜像不可用时，把 `$mirror` 换成可用镜像，或按「部署失败时」改用离线包。需要经镜像、gitee、GitHub 直连多线路回退下载，或让下载走代理时，使用 [Deploy-Guide.md](../docs/Deploy-Guide.md)「旧版本修复与升级」中的在线获取脚本块（同时覆盖修复脚本）。

## 选择部署方式

下表命令都以 `& $deployScript` 开头，表示运行上一步保存的脚本；执行前先完成「前置：执行策略」。

| 目标 | 命令 | 行为 |
|---|---|---|
| 新机器首次部署 | `& $deployScript` | 有 git 时镜像克隆；无 git 时可选安装 Git 或直接下载压缩包；克隆失败回退离线包 |
| 已部署更新（默认） | `& $deployScript` | git 部署 fetch 后 `reset --hard` 对齐远端，会丢弃已跟踪改动与本地提交；离线包部署备份旧目录后重新下载最新包 |
| 已部署更新（保留本地改动） | `& $deployScript -SafeUpdate` | git 部署只快进；有未提交改动且落后时跳过并保留改动，无法快进时报告原因 |
| 只有 Windows PowerShell 5.1，且不装 git | `& $deployScript -Light` | 无 git 不提示安装，改走离线包；不安装 PowerShell 7；重复执行会按默认更新 |
| 需要 PowerShell 7 | `& $deployScript -InstallPwsh7` | 部署或更新完成后安装便携版；已有 `pwsh` 时跳过 |
| 已下载仓库 zip 或网络不稳定 | `& $deployScript -Mode Default -PackagePath <zip>` | 首次部署优先使用本地 zip；已有 git 部署仍走 git 更新，需按包重装时加 `-Force` |
| 部署到其他目录 | `& $deployScript -RepoPath <目录>` | 仓库解压或克隆到指定目录，模块根默认为 `<目录>\PS` |
| 已部署，需要重新部署 | `& $deployScript -Force` | 旧目录重命名为 `<名称>.bak.<时间戳>` 后重新部署，不是增量更新 |
| 旧仓库批量修复镜像 remote（不部署） | `& $deployScript -RepairRemotes -RepairRoot C:/repos -RepairDryRun` | 预览旧镜像 `origin`/`pushurl` 归一；去掉 `-RepairDryRun` 才写入，不 fetch、不改工作区、不推送 |
| 批量更新且同步 dll 活件 | `Update-ReposesConfiged` | 拉取代码并按需同步 dll 活件，见 [Deploy-Guide.md](../docs/Deploy-Guide.md) 的更新章节 |
| 修改部署脚本本身 | `& $deployScript -Dev` | 使用仓库内的本地脚本，不拉远端；已有目录时跳过自动更新 |
| 验证部署流程 | `& $deployScript -Sandbox` | 在下载目录下建沙箱目录，不写环境变量与 profile |

## 按需修改参数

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
    # 已部署更新时保留本地改动（不 reset --hard）
    # SafeUpdate   = $true
    # 已部署时先备份旧目录再重新部署
    # Force        = $true
    # 替换下载镜像
    # GithubMirror = 'https://gh-proxy.org'
}
& $deployScript @deployParams
```

- 全部注释掉时等同于不带参数运行；只改一项也可以直接写 `& $deployScript -Light`。
- 参数取值和默认值见下一节。
- 不建议用 `irm ... | iex` 直接执行：这种方式不能传参数、不方便先检查内容，Windows PowerShell 5.1 下还要额外裁剪 BOM。优先保存到本地再运行。

## 部署参数

### 脚本参数

| 参数 | 默认值 | 作用 |
|---|---|---|
| `-RepoSource` | `github` | 仓库源；`gitee` 仅为兼容保留 |
| `-GithubMirror`（别名 `-Mirror`） | `$env:PsGithubMirror`；未设置时 `https://gh-proxy.org` | 克隆、raw 与离线包共用的加速前缀；传空字符串表示直连 |
| `-Proxy` | 空（读取代理环境变量） | 本次 git clone/fetch 与 raw/离线包下载使用的 HTTP(S) 代理；显式指定或环境变量生效时优先经代理直连原站，镜像作备用；仅作用于本次执行 |
| `-NoProxy` | 关 | 忽略 `-Proxy` 与代理环境变量，Git 操作显式清空通用及 GitHub/gitee 代理配置；PowerShell Web 下载仍可能使用系统代理 |
| `-Mode` | `Default` | `Default`：本地包 → git 克隆 → 离线包；`FromPackage`：重新下载离线包；`FromRemoteGit`：只走克隆 |
| `-PackagePath` | 空 | 本地 zip 文件路径；与 `-Mode Default` 配合时优先使用，配合 `-Sandbox` 可完全离线 |
| `-RepoPath` | `$env:SystemDrive\repos\scripts` | 仓库解压或克隆的目标目录 |
| `-NewPsPath` | `<RepoPath>\PS` | 写入 `PSModulePath` 的模块根目录 |
| `-Light` | 关 | 无 git 时不提示安装，改走离线包；不安装 PowerShell 7；写 5.1 专属 profile |
| `-InstallPwsh7` | 关 | 部署或更新完成后安装 PowerShell 7 便携版；已有 `pwsh` 时跳过 |
| `-SafeUpdate` | 关 | 已部署 git 仓库时只快进：不 `reset --hard`，保留本地改动与本地提交；有未提交改动且落后时跳过。与 `-Force` 互斥 |
| `-Force` | 关 | 目标目录已存在时，先重命名为 `<名称>.bak.<时间戳>` 再重新部署；不是增量更新 |
| `-RepairRemotes` | 关 | 只批量修复旧镜像 remote（`origin`/`pushurl`）后结束，不进入部署流程、不 fetch、不改工作区、不推送 |
| `-RepairRoot` | 空（`-RepoPath` 的上级目录；未指定 `-RepoPath` 时为 `$env:SystemDrive/repos`，通常即 `C:/repos`） | `-RepairRemotes` 扫描的父目录；指向单个 git 仓库时只处理该仓库；只能与 `-RepairRemotes` 一起使用 |
| `-RepairDryRun` | 关 | 仅配合 `-RepairRemotes`，只打印将修改的 remote 配置，不写入；只能与 `-RepairRemotes` 一起使用 |
| `-Dev` | 关 | 使用仓库内的本地脚本，不拉远端；`-DevRoot` 可指定仓库根 |
| `-Sandbox` | 关 | 沙箱部署：下载目录下独立目录；不写环境变量与 profile，不装 git 与 PowerShell 7 |
| `-KeepSandbox` | 关 | 保留沙箱目录；失败时总是保留 |

- 运行时脚本还会定义同名函数 `Deploy-CxxuPsModules`，部署参数与上表基本一致；日常部署用脚本参数即可，不需要先加载函数。`-RepairRemotes` 是脚本入口的独立模式，触发后直接修复并结束，不进入部署流程，与 `-RepoSource`、`-GithubMirror`、`-Proxy`、`-Force` 等部署参数互斥（`-RepoPath` 仅用于推导默认扫描目录）。
- 已有 git 部署时默认走 git 更新，`-Mode`/`-PackagePath` 不参与；要按包重装时用 `-Force`（可同时指定 `-PackagePath`）。
- 需要先加载再反复调整时，可用点源执行；注意脚本尾部会按默认参数真实执行一次，已有默认目录时现在会走更新（git 部署默认 `reset --hard`）。不想动真实仓库时改用 `-Sandbox` 或在独立目录测试：

```powershell
. $deployScript -SafeUpdate
Deploy-CxxuPsModules -RepoPath 'D:\repos\scripts' -SafeUpdate -Verbose
```

### 典型参数组合

在仓库内调试时，也可把 `$deployScript` 换成 `C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1`。

- 5.1 最小部署：`& $deployScript -Light`
- 标准部署（有 git）：`& $deployScript`（首次安装；已部署时默认更新）
- 已部署更新并保留本地改动：`& $deployScript -SafeUpdate`
- 标准部署并安装 PowerShell 7：`& $deployScript -InstallPwsh7`
- 重新部署默认目录：`& $deployScript -Force`
- 完全离线（已下载 zip）：`& $deployScript -Mode Default -PackagePath D:\downloads\scripts-main.zip`
- 指定镜像：`& $deployScript -GithubMirror 'https://gh-proxy.org'`
- 使用本机代理：`& $deployScript -Proxy 'http://127.0.0.1:7897'`
- 使用代理且不回退镜像：`& $deployScript -Proxy 'http://127.0.0.1:7897' -GithubMirror ''`
- 部署到其他目录：`& $deployScript -RepoPath D:\repos\scripts`
- 修复全部旧镜像 remote（先预览）：`& $deployScript -RepairRemotes -RepairRoot C:/repos -RepairDryRun`
- 沙箱回归：`& $deployScript -Sandbox -Mode FromPackage -KeepSandbox`

## 轻量部署（仅 Windows PowerShell 5.1，免 git）

适用条件：目标机只有 Windows PowerShell 5.1，且不安装 git 与 PowerShell 7。先按「前置：执行策略」与「准备部署脚本」完成设置，再运行：

```powershell
& $deployScript -Light
```

- 无 git 时不提示安装，改为下载离线包；包源按镜像、codeload、gitcode 顺序静默重试，不弹窗选源。
- 再次执行时检测到旧目录没有 `.git`，会先备份为 `.bak.<时间戳>`，再重新下载最新离线包。
- 不安装 PowerShell 7；需要时另加 `-InstallPwsh7`。
- 追加用户级 `PSModulePath`，不覆盖原有取值。
- 写入 Windows PowerShell 5.1 专属 profile；重开 `powershell.exe` 后自动执行 `init`。
- 5.1 的可用范围与编码禁区见 [Feature-Guide.md](../docs/Feature-Guide.md) 的 5.1 兼容章节。

不加 `-Light` 时同样不要求 PowerShell 7：有 git 则镜像克隆，克隆失败回退离线包；只有 `-InstallPwsh7` 才下载 PowerShell 7。

## 开发模式（用本地最新代码，不拉远端）

前置条件：在仓库内运行，且脚本所在目录结构完整。

- 加 `-Dev` 后，一键脚本使用仓库内的本地文件，不下载远端版本；仓库根默认从脚本位置推导，可用 `-DevRoot` 指定。
- 同类一键脚本通用：`Deploy-CxxuPsModules`、`Deploy-GitForWindows`、`Deploy-Pwsh7Portable`、`Register-GithubHostsAutoUpdater`。
- 脚本尾部有真实部署调用；`-Dev` 在已有默认目录时会跳过自动更新（不拉远端），需要验证完整更新流程改用 `-Sandbox`，或加 `-Force` 备份后重装。

```powershell
C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Dev -Verbose # 可叠 -Light；注意脚本尾部有真实调用
```

## 本地调试（沙箱，不碰真实环境）

不想为每次改动找一台干净 Windows 时，用 `-Sandbox`。沙箱部署到独立目录，不写用户环境变量与 profile，不安装 git 与 PowerShell 7：

- 位置：用户下载目录下的 `CxxuPsModules-Sandbox-<时间戳>-<随机后缀>`；下载目录取资源管理器登记的实际路径，兼容 OneDrive 与自定义重定向，取不到时回退 `%TEMP%`。
- 内容：`PS/` 为部署出的模块集，`packages/` 为下载的 zip；不混入常规包目录 `~/Downloads/CxxuPsModules`。
- 副作用：不生成 `~/dgw.ps1` 与 `~/dp7.ps1`；`-InstallPwsh7` 在沙箱中被忽略。
- 结果：列出 `RepoPath`、`NewPsPath` 与 `DeployManifest`、`InitManifest`、`GitAttributes` 校验；失败时保留目录并给出路径。
- 清理：成功后默认删除整个目录；`-KeepSandbox` 或失败时保留。
- 代码来源：脚本使用当前本地文件，无需先推送；目标仓库仍按 `-Mode` 走镜像克隆或离线包。

```powershell
# 测镜像克隆（真实下载，但不落真实目录）
C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Sandbox -Mode FromRemoteGit -KeepSandbox

# 测离线包路径（镜像下载 codeload zip）
C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Sandbox -Mode FromPackage

# 完全离线：用本机已有的 zip，不联网
C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Sandbox -Mode Default -PackagePath /path/to/scripts-main.zip -KeepSandbox

# 默认自动模式：有本地包用包，否则 git 克隆，克隆失败回退离线包
C:/repos/scripts/PS/Deploy/Deploy-CxxuPsModules.ps1 -Sandbox
```

- 已有 git 时，一键部署会跳过 `Deploy-GitForWindows` 的下载与安装。
- 已有 `pwsh` 时，`-InstallPwsh7` 不会重装。
- 单独运行 `Deploy-Pwsh7Portable.ps1` 时，检测到 `pwsh` 也会跳过；需要重装或覆盖时加 `-Force`。

### 离线回归测试

改动部署脚本后，可用以下离线测试检查代理参数、remote 归一、更新/安全更新与 `-Force` 备份重装；测试只使用临时目录和本地仓库，不访问网络、不修改环境变量与 profile：

```powershell
pwsh -NoProfile -File C:/repos/scripts/PS/Deploy/tests/Deploy-CxxuPsModules.Tests.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File C:/repos/scripts/PS/Deploy/tests/Deploy-CxxuPsModules.Tests.ps1

# 修复脚本离线测试
python -X utf8 C:/repos/scripts/PS/Git/tests/test_repair_mirror_remotes.py
```



## 部署失败时

部署耗时取决于网络：镜像克隆通常几十秒完成，离线包为数十 MB 的下载时间。

### 常见失败与处理

| 现象 | 原因 | 处理 |
|---|---|---|
| 提示 Git 不可用 | 未安装 git | 按提示选择安装 Git 后重开终端重试，或选 2 直接下载压缩包；也可改用 `-Light` |
| 目标目录已存在 | 之前部署残留 | 默认执行会尝试更新；需要重装时加 `-Force` 重命名旧目录，或用 `-RepoPath` 指定新目录 |
| 镜像超时或返回错误页 | 镜像不可用或网络受限 | 换 `-GithubMirror`；有代理时改用 `-Proxy http://127.0.0.1:7897` 直连原站；或手动下载 zip 后用 `-PackagePath` |
| 旧 remote 含过期镜像前缀（403/429） | 旧版部署或旧版 `Update-ReposesConfiged` 把镜像写进 `origin` | 更新时脚本会自动把 `origin`/`pushurl` 归一为标准原站地址；也可在线获取新版部署脚本后用 `-RepairRemotes -RepairDryRun` 预览、`-RepairRemotes` 批量修复全部仓库，或跑 `PS/Git/scripts/repair_mirror_remotes.py --root C:/repos`（见 [Deploy-Guide.md](../docs/Deploy-Guide.md) 的「旧版本修复与升级」） |
| 执行策略拒绝运行 | 用户级策略为 Restricted/AllSigned | 先执行 `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser`；临时一次性也可用 `powershell -ExecutionPolicy Bypass -File $deployScript`（只影响本次进程） |
| 解压后提示模块未签名 | 下载的 zip 带 Mark-of-the-Web | 对解压目录执行 `Get-ChildItem -Recurse` 再接 `Unblock-File` |
| 5.1 下部分功能不可用 | 模块要求 PowerShell 7 | 见 [Feature-Guide.md](../docs/Feature-Guide.md) 的 5.1 兼容章节 |

### 提高成功率的方式

- 安装 Git for Windows：最简单，部署命令与参数都不改。安装后关闭所有 PowerShell 终端，重新打开再执行部署命令。
- 使用代理：有可用 HTTP(S) 代理时执行 `& $deployScript -Proxy 'http://127.0.0.1:7897'`；代理覆盖本次仓库克隆/更新与 raw/离线包下载，不改写 remote URL。
- 使用离线包：不依赖 git。到仓库的 gitee 或 github 页面下载 zip，记下文件路径，执行 `& $deployScript -Mode Default -PackagePath D:\downloads\scripts-main.zip`。

> gitee 下载仓库压缩包可能需要登录；github 免登录，但直连不一定通，不通时用上文的 `$mirror` 拼出镜像地址，例如 `"$mirror/https://github.com/xuchaoxin1375/scripts/archive/refs/heads/main.zip"`。

### 备用入口：手动选择下载源

镜像与直连都不稳定时，可交互选择脚本下载源。方案码依次对应镜像、gitee、github 直连；选好后保存到本地再运行：

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser  # 与 Scoop 安装前置相同；不需要管理员
$mirror = if ($env:PsGithubMirror) { ([string]$env:PsGithubMirror).TrimEnd('/') } else { 'https://gh-proxy.org' }
$urls = @(
    "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-CxxuPsModules.ps1"
    'https://gitee.com/xuchaoxin1375/scripts/raw/main/PS/Deploy/Deploy-CxxuPsModules.ps1'
    'https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-CxxuPsModules.ps1'
)
for ($i = 0; $i -lt $urls.Count; $i++) { Write-Host "  ${i}: $($urls[$i])" }
$code = Read-Host "请输入编号 [0..$($urls.Count - 1)],直接回车使用 0"
if ([string]::IsNullOrWhiteSpace($code)) { $code = 0 }
$code = $code -as [int]
if ($null -eq $code -or $code -lt 0 -or $code -ge $urls.Count) { $code = 0 }
$deployScript = "$HOME\Downloads\Deploy-CxxuPsModules.ps1"
irm $urls[$code] -OutFile $deployScript
& $deployScript
```

## 操作演示（用本地 zip 离线安装）

下面的演示假设已下载仓库 zip，并按「准备部署脚本」保存了脚本；参数集中写在哈希表里，便于逐项修改：

```powershell
$deployParams = @{
    Mode        = 'Default'
    PackagePath = 'D:\downloads\scripts-main.zip'
    RepoPath    = 'D:\repos\scripts'
}
& $deployScript @deployParams
```

- `-PackagePath` 指向 zip 文件本身，不是所在目录。
- `-RepoPath` 是解压目标；目标已存在时默认会尝试更新（非 git 目录先备份再重新下载），需要重装时加 `-Force` 或换目录。
- 成功后输出模块路径的写入结果；重开终端执行 `init` 后生效。

## 查看参数与帮助

```powershell
Get-Help $deployScript -Full
```

- 也可直接打开脚本查看开头的 `param` 段，参数含义见上一节表格。
- 需要排查时加 `-Verbose`：脚本会额外打印参数取值与关键步骤；默认只显示进度与结果。

## 部署临时使用 CxxuPsModule Deploy 模块

以下命令沿用「准备部署脚本」中的 `$mirror`；在新窗口执行时先重新运行该节的赋值。

- `Deploy` 模块集中了大部分 `Deploy-*` 函数，单独的 `Deploy-*.ps1` 中能找到的功能通常也能在模块中找到。
- 模块内容较多，可能被杀毒软件误判；建议使用 PowerShell 7 执行，Windows PowerShell 5.1 仅部分函数可用。

```powershell
iex ((irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy.psm1").TrimStart([char]0xFEFF))

```

然后可以执行Deploy中存在的命令,例如Deploy-SmbSharing

```powershell
Deploy-SmbSharing

```

### 部署SmbSharing共享文件夹

部署smbsharing

```powershell
iex ((irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy.psm1").TrimStart([char]0xFEFF))
gcm Deploy-SmbSharing -syntax
# help Deploy-SmbSharing #执行这一行查看使用帮助,默认不执行直接部署配置
Deploy-SmbSharing -DisableSmbUserLogonLocally -Verbose -confirm:$false #使用$true会逐步向你询问确认

```

重置smbsharing:清理默认smb专用用户名和共享名称

```powershell
Remove-LocalUser smb
Remove-SmbShare share

```

### 部署ScoopForCnUser

```powershell
iex ((irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy.psm1").TrimStart([char]0xFEFF))
gcm Deploy-ScoopForCnUser -syntax
Deploy-ScoopForCNUser -UseGiteeForkAndBucket -InstallBasicSoftwares # -InstallForAdmin
Add-ScoopBuckets -Silent

```

### 查看可用的github_mirror加速镜像站

```powershell
iex ((irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy.psm1").TrimStart([char]0xFEFF))
# get functions or commands about mirror operations!
gcm *mirror* 
#check commands usage (syntax)
gcm Get-AvailableGithubMirrors -Syntax #use this is enough in general cases
gcm Get-SelectedMirror -Syntax
#choose a mirror which is available

$github_mirror = Get-SelectedMirror #choose default mirror
Write-Verbose $github_mirror -Verbose #check what mirror is chosen

```



## 部署 PowerShell 7

以下命令沿用「准备部署脚本」中的 `$mirror`。

- 安装 PowerShell 7 的方式较多，下面给出一键安装便携版的脚本；该方式不保证每次成功。
- 安装过程会复用 `%temp%` 下已下载的 zip；若已存在会询问是否重新下载，安装完成后自动清理压缩包。
- 若失败，可重试，或检查输出中的下载地址是否可用；能在浏览器中手动下载说明重试有意义，否则把便携版安装包放到 `%temp%` 后重跑脚本。
- 脚本会把 PowerShell 7 所在目录加入用户级 `Path`，之后可在任意位置用 `pwsh` 启动。

```powershell
iex ((irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-Pwsh7Portable.ps1").TrimStart([char]0xFEFF))
```

## 部署 Git for Windows

以下命令沿用「准备部署脚本」中的 `$mirror`。

```powershell
iex ((irm "$mirror/https://raw.githubusercontent.com/xuchaoxin1375/scripts/refs/heads/main/PS/Deploy/Deploy-GitForWindows.ps1").TrimStart([char]0xFEFF))
Deploy-GitForWindows -IgnoreCache

```

## 转存依赖到 GitHub（可选）

补全栈的 `argc`、`yq`、`fzf`、`zoxide` 与 `argc-completions` 快照默认优先从
[`xuchaoxin1375/scripts-deps`](https://github.com/xuchaoxin1375/scripts-deps) 的固定版本下载，
失败才回上游 GitHub。需要发布新版本时用本目录的 `Sync-GithubDepsMirror.ps1`：

```powershell
# 看计划，不下载
.\PS\Deploy\Sync-GithubDepsMirror.ps1 -WhatIf

# 转存全部工具（默认取各上游最新 release）
.\PS\Deploy\Sync-GithubDepsMirror.ps1

# 只处理部分工具，或指定版本
.\PS\Deploy\Sync-GithubDepsMirror.ps1 -Tool argc,yq
.\PS\Deploy\Sync-GithubDepsMirror.ps1 -Version @{ argc = 'v1.24.1' } -Proxy http://127.0.0.1:7897
```

- 需要 `GITHUB_TOKEN`（`repo`／`public_repo` 或 fine-grained 的 `Administration: write`）；`-WhatIf` 不需要。
- 每个 Release 附 `LICENSE` 与 `SHA256SUMS`，并更新仓库根目录的 `SOURCES.md`；带 `-Tool` 时不动 `SOURCES.md`。
- 脚本结束会打印版本钉子，需要手工同步到 `PS/DevEnv/DevEnv.psm1` 的 `Get-CxxuDepsMirrorAsset`，否则部署仍拉旧版本。
- 部署时跳过转存仓库用 `-NoMirror`；整体换下载前缀用 `$env:PsDepsMirror`，置 `off` 等于不用转存仓库。

