# 批量删除与快速删除大量文件方案调研

> 适用范围：Windows 本地磁盘、超长路径和网络共享上的整目录删除与批量清理；Linux/macOS 的删除命令不在本文范围。
> 实测数据受硬件、文件数量、文件大小、杀毒软件与后台进程影响，引用数字时须连同测试条件一起看。外部数据来自公开实测，仓库内数据来自既有文档，本机只做了功能冒烟，本轮未重新做性能测试。
> 关联实现：[FileSystem.psm1](../FileSystem/FileSystem.psm1) 的 `Remove-RobocopyMirEmpty`，以及 [wp_site_deploy 本地说明](../../wp/woocommerce/woo_df/pys/wp_site_deploy/local/README.md) 的「清理性能与工具取舍」。文档入口见 [文档入口地图](README.md)。

## 结论速览

- **本地磁盘删除整个目录，内置方案优先用 `cmd /c rd /s /q`。** 在 2026-10-09 的公开 NVMe SSD 实测中，它两轮约 4.6 s 且最稳定；`del /f/s/q` 后再 `rd` 与其耗时接近（约 4.6–4.8 s），优势主要体现在文件数量极大或旧式磁盘的场景。
- **需要覆盖隐藏、系统或只读文件时，先执行 `del /f/s/q /a`，再执行 `rd /s /q`。** 两步都不进入回收站。
- **不把 `robocopy` 空目录镜像当作本地磁盘的默认加速手段。** 公开实测和仓库内实测中，它的删除耗时均高于 `rd /s /q`、`shutil.rmtree` 或 `del` 后 `rd`；它的适用场景是超过 260 个字符的超长路径、网络共享，以及普通删除失败后的回退。
- **Python 脚本内清理优先使用 `shutil.rmtree`。** 仓库内 3 万个小文件实测约 1.9 s，快于 `cmd /c rd /s /q` 的约 2.4 s；删除失败会抛出异常，便于把错误写入清理结果。
- **允许引入第三方工具并要求进一步缩短耗时时，可评估 `rmbrr`；其公开成绩为上游自测，本仓库未实测。** 在 28,434 个文件的上游基准中，`rmbrr` 为 1.78 s，`rimraf` 为 3.18 s，PowerShell 为 6.82 s，`robocopy /MIR` 为 9.53 s。
- **PowerShell 中的 `rd`、`del`、`rmdir`、`erase` 都是 `Remove-Item` 的别名。** 必须写成 `cmd /c ...` 才会调用 cmd 的实现；`Remove-Item -Recurse` 逐项遍历且常配合 `-ErrorAction SilentlyContinue` 静默吞掉失败，不适合作为海量文件清理主路径。
- **以上命令行删除不进入回收站且不可恢复。** 执行前核对目标路径、确认备份与占用情况；风险清单见「风险与边界」。

## 实测数据

下表汇总本文引用的实测。不同来源的硬件、文件数量和文件大小不同，耗时不能直接横向排名，只看同一来源内部的相对关系与数量级。

| 来源 | 测试条件 | 结果 |
| --- | --- | --- |
| [pcglance（2026-10-09）](https://pcglance.com/deleting-many-files-slow-windows) | Windows 11 Home 25H2、Intel NVMe SSD、Defender 实时保护开启；20,000 个 20 KB 文件，两轮 | `rd /s /q` 4.56 s / 4.65 s；`del /f/s/q` 后 `rd` 4.64 s / 4.77 s；PowerShell `Remove-Item` 6.36 s / 3.99 s；Windows shell 永久删除 8.27 s / 6.56 s；`robocopy` 空目录 `/MIR` 8.21 s / 7.85 s |
| [rmbrr README](https://github.com/mtopolski/rmbrr)（上游自测） | 16 核 CPU、SSD；`node_modules` 共 28,434 个文件、5,122 个目录、350 MB | `rmbrr` 1.78 s；`rimraf` 3.18 s；`cmd rmdir` 6.42 s；`cmd del` 后 `rmdir` 7.18 s；PowerShell 6.82 s；`robocopy /MIR` 9.53 s |
| [tinyapps.org（2022-10-08）](https://tinyapps.org/blog/202210080730_fastest_way_to_delete.html) | 约 10 TB 目录、数十万文件；SATA 接口的 32 TB Storage Spaces SSD 阵列；USB 3.1 RAID 0 机械盘阵列 | `del /f/s/q 目录 > nul && rmdir /s/q 目录` 在 SSD 阵列约 10 s，机械盘阵列 1 分多钟；文中实测的 `robocopy` 方案更慢 |
| [Matt Pilz（2015-09-17）](https://mattpilz.com/fastest-way-to-delete-large-folders-windows/) | 约 46,000 个文件，普通机械硬盘 | 资源管理器 Shift+Del 约 11 分钟；`DEL` 关闭控制台输出约 29 s，开启输出约 38 s |
| [SuperUser 回答 289399](https://superuser.com/questions/19762/mass-deleting-files-in-windows/289399#289399) | Windows XP 加密盘；28.3 GB、1,159,211 个文件、146,918 个目录；较旧数据 | 单独 `rmdir /s/q` 两轮分别 2 小时 15 分、2 小时 34 分；`del /f/s/q > nul` 后 `rmdir /s/q` 分别 49 分、57 分，平均约 53 分钟 |
| [仓库内 wp_site_deploy 本地实测](../../wp/woocommerce/woo_df/pys/wp_site_deploy/local/README.md) | 本机临时目录，约 30,000 个 256 字节小文件 | Python `shutil.rmtree` 约 1.9 s；`cmd /c rd /s /q` 约 2.4 s；`robocopy` 空目录 `/MIR` 约 6.9 s，加 `/MT:16` 约 7.0 s，`/PURGE` 约 7.1 s；Robocopy 删除文件后保留目标根目录 |

pcglance 的测试显示 `rd /s /q` 两轮最稳定，PowerShell `Remove-Item` 波动最大（6.36 s 到 3.99 s）；测试中的 Windows shell 永久删除不带窗口与回收站，真实资源管理器还会叠加计数与进度窗口；该文未测机械硬盘与回收站路径。rmbrr 一行为项目作者自测，非独立复现，`rmbrr` 默认线程数为 CPU 核数。SuperUser 回答中的早期小样本（960 个文件）两种方式差异不大，文件数达到百万级后 `del` 后 `rmdir` 明显快于单独 `rmdir`；该回答同时提醒：目录中存在指向其他目录的符号链接时，`del /s` 可能删除链接指向的实际目录而非链接本身。

仓库内同一约 3 万文件负载上还测了 Robocopy 日志：不启用日志约 6.7–7.6 s，启用 `/LOG:` 约 3.0–3.4 s，加 `/MT:16` 仍约 3.4 s，日志约 4 MB。现有说明认为顺序写日志不是删除瓶颈，推测与未启用日志时的控制台输出处理路径有关，内部原因尚未进一步验证。

### 本机功能验证

2026-12-22 在本机 `%TEMP%` 下新建两个文件与一个子目录做功能冒烟（下文用 `D:/path/to/target` 表示该临时目录），未计时：

- `cmd /c rd /s /q "D:/path/to/target"` 删除文件与目标目录，退出码为 0；带引号的正斜杠路径可用。
- 单独 `cmd /c del /f/s/q "D:/path/to/target"` 删除目录内全部文件但保留目录本身，随后 `rd /s /q` 删除目录。
- 该验证只证明命令行为，不代表性能结论。

## 方案与命令

以下命令都会直接删除文件，不进入回收站。按目标位置和属性要求选择方案，执行前确认路径与备份。

### 本地磁盘：rd 与 del+rd

用于删除整个目录树且不需要回收站恢复。执行前须确认目标路径正确、目标不在当前目录的上级链上、没有进程占用文件；操作完成后用 `Test-Path -LiteralPath "D:/path/to/target"` 验证目录已不存在。

```powershell
cmd /c rd /s /q "D:/path/to/target"
```

目录含隐藏、系统或只读文件时，社区做法是先强制删除文件再删除空目录：

```powershell
cmd /c "del /f/s/q /a `"D:/path/to/target`" > nul"
cmd /c rd /s /q "D:/path/to/target"
```

- 前置条件：确认不需要保留任何文件；目标路径没有拼写错误，变量展开后不为空。
- 行为：`/s` 删除指定目录及其全部子目录，`/q` 不询问确认；官方文档提示 `/q` 下整棵目录树会在无确认的情况下删除。命令不进入回收站。
- 善后：`rd` 不能删除当前所在目录，失败时先退出目标目录；出现占用或权限错误时先关闭占用进程或提升权限，再重新执行。
- 在 PowerShell 中封装时检查退出码与残留：

```powershell
cmd /c rd /s /q "D:/path/to/target"
if ($LASTEXITCODE -ne 0) { throw "删除失败，退出码 $LASTEXITCODE" }
if (Test-Path -LiteralPath "D:/path/to/target") { throw "目标目录仍然存在，请检查占用或权限" }
```

### 超长路径与网络共享：Robocopy 空目录镜像

当路径超过 260 个字符、普通删除失败或目标位于网络共享时，可用空目录镜像删除。需要先创建一个空目录作为源，源必须确实为空，目标必须精确指向待删除目录。

```powershell
robocopy "C:/path/to/empty" "D:/path/to/target" /MIR /XJ /R:0 /W:0 /MT:16 /NFL /NDL /NJH /NJS /NP /LOG:"C:/path/to/logs/robocopy.log"
```

- `/MIR` 在官方文档中等价于 `/E` 加 `/PURGE`，会删除目标端所有源端不存在的文件与目录；源为空时即删除目标内容。**目标路径写错会直接删除错误位置的内容。**
- `/XJ` 排除目录联接，避免跟随目录链接；仓库内说明要求在回退方案中使用该参数。
- `/MT:16` 设置多线程数，默认 8，范围 1–128；仓库内实测中 `/MT` 对删除几乎没有收益，主要作用于复制阶段。
- `/R:0 /W:0` 不重试；网络共享上如需要重试可调整这两个参数。
- `/NFL`、`/NDL`、`/NJH`、`/NJS`、`/NP` 减少控制台输出；`/LOG:` 写入日志文件，本地实测启用日志后耗时由约 6.7–7.6 s 降到约 3.0–3.4 s，日志约 4 MB，需控制日志目录大小。
- 退出码 0–7 都属于成功区间，删除额外文件时常见返回 2；大于等于 8 才表示存在失败项，不能按普通命令的非零退出码直接判失败。
- 仓库内实测中 Robocopy 删除文件后仍保留目标根目录，需要再执行一次 `rd /s /q`（或 `Remove-Item`）删除根目录。

### Python 清理

Python 脚本中直接使用 `shutil.rmtree(path)`；它调用系统删除接口移除目录树，失败时会抛出异常。仓库内的本地站点清理 `clean --execute` 采用该方式：删除站点目录并确认目录不存在后再执行 `DROP DATABASE`，单个站点删除失败会记录错误并保留对应数据库。`ignore_errors=True` 会吞掉失败，仅在删除失败不影响后续判断时使用。

当遇到超过 260 个字符的路径或 `shutil.rmtree` 无法删除时，可考虑引入 Robocopy 回退；仓库内该回退尚未实现，接入时要求空目录源、精确校验目标路径、加 `/XJ`，并按 0–7 的成功区间判断退出码，详见 [wp_site_deploy 本地说明](../../wp/woocommerce/woo_df/pys/wp_site_deploy/local/README.md) 的「清理性能与工具取舍」。

### 第三方并行删除工具

- `rmbrr`：Rust 编写的并行目录删除工具，MIT/Apache-2.0 许可，要求 Windows 10 1607 及以上与 NTFS；Windows 下通过 `SetFileInformationByHandle` 使用 POSIX 删除语义（文件从目录命名空间立即移除，被占用的文件也可删除），支持长路径，并内置系统目录、盘符根目录和用户主目录保护。上游说明提供 cargo、npm 等安装方式。其 28,434 文件基准为上游自测（1.78 s，快于 `rimraf` 3.18 s、cmd 6.42–7.18 s、PowerShell 6.82 s、`robocopy` 9.53 s），本仓库未安装也未实测，采用前应在目标机器和文件系统上做小规模验证。
- `rimraf`：Node 生态的递归删除库，在 `rmbrr` 自测中为 3.18 s；Node 脚本可优先使用，非 Node 环境不必为此引入依赖。

### 整分区清空

如果待删除内容独占整个分区或虚拟磁盘，快速格式化通常只需数秒，明显快于逐文件删除；该方式会清空整个分区且无法只删除某个子目录，执行前须核对盘符并确认分区中没有其他需要保留的数据。该方案来自 SuperUser 社区回答，本机未实测。

## 原因与影响条件

- 资源管理器先统计文件数量与大小并显示逐项进度，默认先移入回收站，文件多时准备阶段和删除阶段都会变慢。
- 删除大量小文件时，开销按每个文件一次元数据操作累积；文件数达到数万至百万级时，逐项遍历、控制台逐行输出、杀毒软件实时扫描和图标覆盖工具（例如 TortoiseGit）都会放大耗时。
- PowerShell `Remove-Item` 经文件系统提供程序逐项处理，`-ErrorAction SilentlyContinue` 还会隐藏删除失败；适合交互式小规模删除，不适合作为海量文件清理主路径。
- Robocopy 的 `/MIR` 走复制与镜像引擎并扫描源与目标；控制台输出处理是其耗时来源之一，`/LOG:` 可减轻这部分开销，但不会让它在本地 SSD 上快于 `rd /s /q` 或 `shutil.rmtree`。
- 机械硬盘、USB 盘、网络共享与 NVMe SSD 的耗时差异很大；仓库内实测和公开实测均以 SSD 或临时目录为主，机械盘与网络环境需要单独测量。
- 杀毒软件的实时保护会扫描待删除文件；pcglance 在 Defender 开启状态下测得上述数据，不建议为了删除文件长期关闭实时保护。

## 风险与边界

- **删除不可恢复**：`rd`、`del`、`robocopy` 和 `shutil.rmtree` 都不把文件放入回收站。执行前确认目标路径、备份必要数据，脚本中避免路径变量为空导致删错位置。
- 当前目录限制：`rd` 不能删除当前所在目录，先切换到其他目录或其父目录。
- 占用与权限：文件被 PHP、nginx 等进程占用时删除失败，应先停止相关进程；权限不足时再按需提升权限或修复访问控制列表。`takeown` 与 `icacls` 会改变权限与所有者，对硬链接和链接目标可能产生影响，使用前确认影响范围。
- 隐藏、系统、只读属性：可能使单独 `rd` 留下文件，按前文使用 `del /f/s/q /a` 后再执行 `rd`。
- 目录联接与符号链接：社区实测提醒 `del /s` 遇到目录符号链接时可能删除链接指向的实际内容；包含链接的目录先检查链接指向，Robocopy 回退必须加 `/XJ`。`Remove-RobocopyMirEmpty` 与第三方工具的保护规则不能替代人工核对路径。
- 日志与结果文件：Robocopy 删除数万文件会产生 MB 级日志；日志应放在专门目录（例如 `deploy_results/logs/`）并按批次归档，不写入仓库工作区。

## 仓库现状与后续

仓库已有两处与批量删除相关的实现和实测，结论不一致的地方以本节记录为准。

| 位置 | 当前实现 | 与调研结论的差异与建议 |
| --- | --- | --- |
| [FileSystem.psm1](../FileSystem/FileSystem.psm1) 的 `Remove-RobocopyMirEmpty` | 创建临时空目录，执行 `robocopy <空目录> <目标> /mir /mt:<ThreadCount> /E /log:<logFile>`，随后用 `Remove-Item -Force` 删除根目录；参数 `ThreadCount` 默认 32；支持 `ShouldProcess` 确认 | 帮助文本称“比传统的 Remove-Item 或 cmd 的 rd/del 命令在处理大量文件时更高效”，公开与仓库内实测不支持该结论。建议把定位改为超长路径、网络共享或需要日志与重试的回退方案，本地默认使用 `rd /s /q`。另发现 `$process` 未赋值导致 `$process.ExitCode` 检查不生效，且使用 `Invoke-Expression` 拼接命令，建议后续改为直接调用可执行文件并检查退出码大于等于 8（本次未改代码） |
| [wp_site_deploy 本地说明](../../wp/woocommerce/woo_df/pys/wp_site_deploy/local/README.md) 的 `clean --execute` | 按主表逐个域名串行执行：`shutil.rmtree` 删除站点目录，确认目录不存在后执行 `DROP DATABASE`，最后统一写回 hosts 与 nginx vhost；未接入 Robocopy 回退 | 与仓库内实测一致，保留 `shutil.rmtree` 作为常规清理路径；超长路径或删除失败时的 Robocopy 回退尚未实现；多站点目录并发删除与合并数据库删除属于后续优化项，尚未实现 |

可选的后续工作（尚未执行，需要先确认）：

- 修正 `Remove-RobocopyMirEmpty` 的帮助文本，并评估是否增加基于 `cmd /c rd /s /q` 的本地快速路径或明确适用场景的参数。
- 修复 `Remove-RobocopyMirEmpty` 的退出码检查与命令调用方式。
- 在 `wp_site_deploy/local` 中按需为超长路径与删除失败接入 Robocopy 回退，并验证 `/XJ`、成功退出码区间与日志目录。
- 在真实目标机器上对代表性目录（文件数量、大小、磁盘、杀毒软件）测基线后再决定是否调整默认方案。

## 未验证项

- 本轮没有重新测量任何性能数据，只做了功能冒烟。
- `rmbrr` 与 `rimraf` 未安装、未实测；`rmbrr` 数据来自上游自测。
- 超过 260 个字符路径、UNC 网络共享、机械硬盘、USB、ReFS 未在本轮测试。
- 隐藏、系统、只读属性组合下的 `rd /s /q` 失败表现，以及目录联接或符号链接下的 `del /s` 行为，未在本轮复现。
- 快速格式化方案未在本轮测试。

## 参考来源

- [Microsoft Learn：rmdir](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/rmdir)
- [Microsoft Learn：robocopy](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/robocopy)
- [pcglance：Deleting Many Files Slow on Windows? Use rd /s /q Instead](https://pcglance.com/deleting-many-files-slow-windows)
- [rmbrr：Fast parallel directory deletion for Windows](https://github.com/mtopolski/rmbrr)
- [tinyapps.org：Fastest method for deleting massive directories in Windows](https://tinyapps.org/blog/202210080730_fastest_way_to_delete.html)
- [Matt Pilz：Fastest Way to Delete Large Folders in Windows](https://mattpilz.com/fastest-way-to-delete-large-folders-windows/)
- [SuperUser：Mass deleting files in Windows](https://superuser.com/questions/19762/mass-deleting-files-in-windows)
- [Stack Overflow：What's the fastest way to delete a large folder in Windows?](https://stackoverflow.com/questions/186737/whats-the-fastest-way-to-delete-a-large-folder-in-windows)
- 仓库内来源：[wp_site_deploy 本地说明](../../wp/woocommerce/woo_df/pys/wp_site_deploy/local/README.md)、[FileSystem.psm1](../FileSystem/FileSystem.psm1)

以上外部链接访问日期为 2026-12-22。
