# AGENTS.md — 仓库工作入口（全仓红线）

## 作用范围

- 本仓库工作面：`PS/`（PowerShell 模块集）、`wp/`（WooCommerce 建站与服务器运维脚本/配置）、仓库根文档。
- `PS/` 内工作细则见 `PS/AGENTS.md`（进入 `PS/` 工作前必读）；`PS/docs/` 为唯一真相源（代码注释与文档矛盾时以文档为准）。

## 红线（全仓适用）

- 提交：默认直接提交全部改动，无需先问；工作区有用户手动改动（非本次 agent 所改）时，可询问是否单独成一次提交，未区分时一并提交，分多次提交亦可；提交信息用 `fix:`/`feat:`/`chore:` + 中文简述；提交后必验 HEAD（`git show HEAD:<关键文件>` + 状态干净）。推送/PR：用户明确说才做。
- 换行：默认忽略 CRLF/LF 差异——不做提交前对照、不因 EOL 差异中断或询问、不整文件转换（`.md`/`.ps1`/`.psd1`/`.py`/`.json` 等一律不限）；仅 `.sh` 保持 LF（CRLF 在 Linux 报 `$'\r': command not found`）、`.cmd`/`.bat` 保持 CRLF（cmd.exe 解析更稳），改这两类文件时顺手确认即可。
- Shell 脚本（`.sh`）：新写或改动的脚本必须过 `shellcheck`（`shellcheck <file>`）与 `shfmt`（`shfmt -d <file>` 查差异、`shfmt -w <file>` 落格式）检查，本机与 `WSL` 均已安装；仅当两者都不可用且无法安装时方可豁免，并须在交付说明中注明；不为通过检查而整文件重排存量脚本格式。
- 用户可见文本遵循 `PS/docs/Module-Conventions.md §11` 用词与 `§12` 行文（正式、规范、严谨）。
- 工具与脚本文档：面向不读代码的读者写全工作模式、参数默认值与互斥、前置条件、写入与连接行为、失败表现；连接数、预检范围这类跨模式说明集中在一处，其他位置引用。依据见 skill `scripting-best-practices` 的“面向使用者的文档”，PS 模块帮助另按 `Module-Conventions.md §13`。
- 工具安装脚本（`wp/woocommerce/woo_df/sh/tool_installer/`）：新脚本默认按 [`README.installers-best-practices.md`](wp/woocommerce/woo_df/sh/tool_installer/README.installers-best-practices.md) 的「基础层」规格编写——主流 Linux（Ubuntu/Debian 为必测基线）、预编译优先、latest 检测与更新确认、镜像/代理下载；固定版本、卸载、SHA-256、附属资源与全架构矩阵只在明确需要时添加，不把完整层脚本当模板整体复制。
- 文档与注释的并列列举编号、占位路径等排版细则按全局偏好与 skill `markdown-style`，本文件不重复。
- 文档不写死仓库自身的清单数量与章节编号（如模块数、脚本数、`§2`、第 3 节），改用名单、链接或主题描述；具体值以对应真相源为准。
- 优化与重构先查已有实验和取舍记录；收益不足时按全局规则说明代价并询问是否放弃或收敛，保留未采用方案的结论与重试条件。PowerShell 启动相关结论统一记录在 [启动优化记录](PS/docs/Startup-Optimization.md)。
- 仓库内可导航的本地文件优先用 Markdown 链接 `[标题](相对路径)`，不要只写成内联代码；代码块、命令参数与占位示例除外。
- 批量覆盖/下发类脚本的写入前检查与 `--force` 一类强制覆盖入口按 skill `scripting-best-practices` 的「覆盖写入与写入前检查」执行，本文件不重复细则。
- 记住指令入库：用户以“记住”下达的长期约束，须同步落盘到对应治理文档（全仓事项进根 `AGENTS.md`，分区事项进对应分区 `AGENTS.md`），不只记在会话内。

## 提交前检查（每次必做，无需用户提醒）

- 暂存审查：提交前复核 `git diff --cached --stat`；数据转储、个人临时输出与密钥类内容不得入库。
- 隐私扫描：对暂存内容检查口令、密钥、Token、私钥块、真实服务器 IP 与域名映射、客户数据等不宜公开的内容；命中即停止并报告用户，不得提交。参考：`git diff --cached | grep -nEi 'password|passwd|secret|token|api[_-]?key|BEGIN [A-Z ]*PRIVATE KEY'`；数据类文件超 100KB 须有正当理由。
- 提交信息编码：含中文的提交信息禁止以 `git commit -m` 经 `powershell` 5.1 传递；一律先写 UTF-8 信息文件，再由 `pwsh` 7 执行 `git commit -F <信息文件>`（`--amend` 同理）；提交后必须复验 `git log` 中文可读，乱码即停并报告，不得推送。

## 隐私与真实数据

- 示例统一使用 `example.com`、`example.org`、`*.invalid` 或文档保留地址（`192.0.2.0/24`、`198.51.100.0/24`、`203.0.113.0/24`）；真实站点域名、客户域名、源站 IP、账号和邮箱不写入代码、文档、测试数据与 README。
- 部署配置只提交模板；真实 `cf_config.json`、`server_config.json`、`spaceship_config.json`、`google_account.json`、`bt_config.json` 放本地未跟踪目录或密码管理器，`.gitignore` 已按文件名兜底。
- 抓取快照、渲染后 HTML、商品/订单导出、客户数据按 `repo-gov` 的证据外置原则放仓库外，仓库只保留合成 fixture。
- 提交前扫描暂存内容：`git diff --cached | rg -nEi 'BEGIN [A-Z ]*PRIVATE KEY|password|passwd|secret|token|api[_-]?key|ghp_|sk-|AKIA'`；再用 `git diff --cached --name-only` 复核含 `domain`、`site`、`route`、`host` 的数据文件。
- 发现真实凭据先轮换或确认失效，再清理工作树与历史；历史清理用 `git filter-repo` 并强推，操作前做 bundle 备份，且先与用户确认。
