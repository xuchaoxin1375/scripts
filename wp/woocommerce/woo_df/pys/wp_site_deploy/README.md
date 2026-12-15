# wp_site_deploy — Deploy-WpSitesOnline 的 Python 主实现

本包把原先由 PowerShell 编排的批量建站上线流程收敛为 Python 主实现：读取域名表与配置，
把域名加入指定 Cloudflare 账号，写 NS 结果表，更新 Spaceship 的 nameservers，在宝塔创建
空站并写入 WordPress 伪静态，维护反代 `routes.map` 与目标机 nginx，最后等待 Cloudflare
激活并输出结果 CSV。

当前仓库中的 PowerShell 命令 `Deploy-WpSitesOnline` 是调用本包的薄包装，保留原命令名与
部分参数；完整能力以 Python CLI 为准。原独立 PowerShell 实现不在当前仓库版本中；是否
长期保留包装入口或恢复新旧实现共存，需要在验收 Python 主实现后由用户明确确认。

## 快速开始

`$pys` 指仓库的 `wp/woocommerce/woo_df/pys` 目录，可在 shell 中配置该变量以简化绝对路径。
`deploy_wpsitesonline.py` 会把包目录加入 `sys.path`，因此使用 `python $pys/deploy_wpsitesonline.py`
可以从任意工作目录运行：

```powershell
python $pys/deploy_wpsitesonline.py --help
python $pys/deploy_wpsitesonline.py --server server2 --cf-account account2 `
  --table /path/to/table.conf

# 只解析本地配置并生成 routes.map，不联网、不写远端
python $pys/deploy_wpsitesonline.py --server server2 --cf-account account2 `
  --table /path/to/table.conf --local-debug
```

在 Bash 等环境中把续行符换成 `\`，其余参数相同。模块入口 `python -m wp_site_deploy` 要求
当前目录是 `$pys` 或已将 `$pys` 加入 `PYTHONPATH`：

```powershell
Set-Location $pys
python -m wp_site_deploy --server server2 --cf-account account2 `
  --table /path/to/table.conf
```

配置不在默认位置时，可直接显式传入全部路径：

```powershell
python $pys/deploy_wpsitesonline.py --server server2 --cf-account account2 `
  --table /path/to/table.conf `
  --server-config /path/to/server_config.json `
  --cf-config /path/to/cf_config.csv `
  --spaceship-config /path/to/spaceship_config.csv `
  --team-json /path/to/SpiderTeam.json
```

直接调用 Python 时不读取 PowerShell 会话变量（如 `$cf_config`、`$spaceship_config`），也
不使用 `PYS`、`PYTHON` 环境变量（这两个变量只供 PowerShell 包装定位包目录与解释器）；
配置路径按下方“配置发现顺序”解析，或通过命令行参数显式传入。

首次使用前请确认：

- 已安装 Python 3.11 或更高版本（`spaceship_api` 使用 `datetime.UTC` 与 `typing.Self`）；
- 已安装 Python 依赖 `requests`；
- Cloudflare 配置为 CSV 时需要 `pandas`；为 Excel 时还需要 pandas 对应的读取引擎（`.xlsx` 常用 `openpyxl`，`.xls` 常用 `xlrd`）；Spaceship 配置为 `.xlsx` 时需要 `openpyxl`；
- 本机 `ssh`、`scp` 命令可用，目标服务器与反代服务器已配置 SSH 公钥登录；
- `server_config.json`、Cloudflare 配置、Spaceship 配置可用；人员映射文件可选，缺失时保留域名表中的原始人员名并输出警告；
- 宝塔面板 API 已开启，并允许当前出口 IP 访问。

## 配置发现顺序

命令行显式路径优先；未指定时按下列位置解析。没有真实配置时会在开始写入前报错，不会带着
空配置进入部署阶段。上述环境变量是 Python CLI 的解析入口；直接调用 Python 时不会读取
PowerShell 的 `$cf_config`、`$spaceship_config` 等会话变量。`wp_site_deploy` 的 Cloudflare
阶段从配置文件读取账号，不读取 `CF_API_EMAIL`、`CF_API_KEY` 等环境变量。

| 配置 | 默认解析 |
| --- | --- |
| 服务器配置 | `DESKTOP/deploy_configs/server_config.json`；`DEPLOY_CONFIGS` 可覆盖目录 |
| Cloudflare 配置 | 同目录下的 `cf_config.csv`、`cf_config.json`、`cf_config.xlsx`、`cf_config.xls` |
| Spaceship 配置 | `SP_CONFIG_PATH`；否则使用 `spaceship_api` 的默认查找顺序（CSV 优先） |
| 人员映射 | `WP_TEAM_JSON`；否则 `C:/sites/wp_sites/SpiderTeam.json`、`~/sites/wp_sites/SpiderTeam.json` |
| 域名表 | 桌面 `table.conf`；`DESKTOP` 可覆盖桌面目录 |
| NS 结果表 | 桌面 `domains_nameservers.csv` |
| 本地 routes.map | 桌面 `routes.map.conf` |

人员映射把域名表第二列的人员名转换为服务器上的目录名；缺少映射时保留原值并输出警告。

## 常用参数

### 基础输入

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--server` | 必填 | `server_config.json` 中的服务器名称，例如 `server2` |
| `--cf-account` | `account1` | Cloudflare 账号名、邮箱或序号 |
| `--table` | 桌面 `table.conf` | 域名表；至少两列，最后一列可带 IP |
| `--ns-table` | 桌面 `domains_nameservers.csv` | Cloudflare 分配的 NS 结果表 |
| `--routes-map` | 桌面 `routes.map.conf` | 本地生成的 map 文件 |
| `--server-config` | 自动发现 | 服务器配置路径 |
| `--cf-config` | 自动发现 | Cloudflare 配置路径 |
| `--spaceship-config` | 自动发现 | Spaceship 配置路径 |
| `--ss-account` | 配置默认账号 | Spaceship 账号名 |
| `--team-json` | 自动发现 | 人员到目录名的映射 JSON |

域名表沿用 PowerShell 流程的格式：

```text
https://www.example.com	张三	7.es	4(192.0.2.10)
https://www.example.org	李四	2.us
```

第一列是域名或 URL，第二列是人员，第三列是模板代号（线上部署不使用），最后一列若包含 IP
则写入 `routes.map`，否则回退到反代 IP。域名会做与 `Get-MainDomain` 一致的处理：去掉协议、
路径、`www.`、`*.`，并取最后两段。该规则对 `example.co.uk` 会得到 `co.uk`，属于与原
PowerShell 流程一致的已知限制；使用多级公共后缀时请先确认域名表。

### 反代与 nginx

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--sites-home` | `/www/wwwroot` | 宝塔站点总目录 |
| `--remote-site-table` | `/www/site_table.conf` | 上传到目标机的站点表路径 |
| `--scheme` | `auto` | `routes.map` 的 `proxy_pass` 协议：`auto`、`http`、`https`、`none` |
| `--reverse-mode` | `tenants` | 反代路径模式：`base` 或 `tenants` |
| `--admin-id` | `SERVER_ADMIN_ID` | `tenants` 模式的管理员 ID |
| `--reverse-nginx-conf-dir` | 从 VPS 配置读取 | 反代服务器 nginx 配置前缀 |
| `--force-nginx` | 关闭 | reload 前先重启 nginx；仅在常规 reload 无效时使用 |

### Cloudflare 与激活

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--record-type` | `auto` | DNS 记录类型：`auto`、`A`、`AAAA` |
| `--no-proxied` | 关闭 | 记录不开启 Cloudflare 代理；默认开启 |
| `--ttl` | `1` | DNS TTL，`1` 表示 Auto |
| `--cf-rate-interval` | `0.5` | Cloudflare API 最小请求间隔（秒） |
| `--retry-gap` | `30` | 激活轮询间隔（秒） |
| `--max-retries` | `20` | 激活轮询最大轮数；首轮检查之外最多再等待 20 轮 |
| `--wait-basic` | `0` | 首轮检查前的基础等待（秒） |
| `--trigger-check` | 关闭 | 等待期间对 pending zone 触发一次激活检查 |

### 并发

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--workers` | `5` | 各阶段默认并发数，范围 1–20 |
| `--cf-workers` | 跟随 `--workers` | Cloudflare zone/DNS 并发 |
| `--ss-workers` | 跟随 `--workers` | Spaceship NS 并发 |
| `--bt-workers` | 跟随 `--workers` | 宝塔建站并发 |
| `--activation-workers` | 跟随 `--workers` | 激活状态查询并发 |
| `--one-by-one` | 关闭 | 所有阶段串行，等价于各并发数为 1 |

Cloudflare API 出现 429 或大批量失败时，优先降低 `--cf-workers` 或拆分域名表；并发数不是越高
越好，实际吞吐还受 API 限速、SSH 连接与目标机负载影响。

### 跳过阶段

| 参数 | 说明 |
| --- | --- |
| `--skip-routes` | 不更新远端 `routes.map` |
| `--skip-cf` | 不创建 zone、不写 DNS；会连带跳过 NS、provision 与激活等待 |
| `--skip-ns` | 不更新 Spaceship nameservers |
| `--skip-provision` | 不执行 CF 的 SSL/邮箱/安全/加速配置 |
| `--skip-bt` | 不在宝塔建站 |
| `--skip-nginx` | 不上传站点表、不维护目标机 nginx |
| `--skip-activation` | 不等待 Cloudflare 激活 |
| `--no-wait` | 同上，保留给“完成即返回”的用法 |
| `--no-preflight` | 跳过 SSH 连通性检查；仍检查本机 `ssh`/`scp` 是否存在 |

所有阶段都被跳过时会直接报错，避免一次“什么都没做”的运行被误认为成功。

### 输出与调试

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--verbose` | 关闭 | 输出逐域名、逐记录的详细信息 |
| `--quiet` | 关闭 | 只输出警告与错误 |
| `--log-file` | 空 | 同时写 UTF-8 日志文件，包含线程名与级别 |
| `--result-csv` | 域名表同目录、带时间戳 | 逐域名结构化结果 |
| `--no-result-csv` | 关闭 | 不写结果 CSV |
| `--local-debug` | 关闭 | 只做本地解析与 `routes.map` 生成，不联网、不写远端 |

`--local-debug` 适合在接入新机器或修改域名表后先确认：服务器解析、人员映射、反代路径、
`routes.map` 内容与并发设置是否符合预期。

## 阶段顺序

各阶段按下列顺序执行；标为并行的阶段共享同一个进程，但使用独立线程池。

1. 读取服务器配置、域名表与人员映射，生成本地 `routes.map`。
2. 预检 `ssh`/`scp`、SSH 连通性、宝塔与 Spaceship 配置；预检失败不进入写入阶段。
3. 读取 Cloudflare 账号下的现有 zone，同时验证凭据；此时不创建任何资源。
4. 凭据通过后，后台上传并合并反代服务器的 `routes.map`。
5. 并发创建缺失 zone、补齐 `@`/`www`/`*` 的 DNS 记录。
6. 写 `domains_nameservers.csv`。
7. 并行执行 Spaceship NS 更新、Cloudflare provision、宝塔建站。
8. 等待 routes 后台任务结束，上传站点表并维护目标机 nginx。
9. 轮询未激活 zone，按 `--retry-gap` 与 `--max-retries` 等待。
10. 写结果 CSV，输出汇总与失败明细。

与旧 PowerShell 实现相比，Python 版修正了几处行为：`--wait-basic` 会真正等待；激活轮询只
查询未激活的 zone，不会反复拉取全账号列表；不再为每个域名启动一个 Python 子进程；SSH
默认使用 `BatchMode=yes`，密钥不可用时立即失败而不是停在密码提示。

## 日志与结果

控制台日志格式为：

```text
[09:15:30] [MAIN] 服务器=server2，部署 IP=192.0.2.20，反代 IP=198.51.100.30
[09:15:30] [CF] 现有 zone=10，待创建=2，目标域名=12
[09:15:31] [BT] 宝塔建站 5/12（42%）成功=5 失败=0 速率=1.2/s 预计剩余=6s
```

长任务按时间节流输出完成数、失败数、速率与预计剩余时间；并发阶段用 `[CF]`、`[NS]`、
`[BT]`、`[ACTIVATE]` 等前缀区分来源。`--log-file` 写出的文件额外包含时间戳、级别与线程名，
便于排查并发问题。

结果 CSV 默认写在域名表同目录，字段包括域名、人员、zone 状态、NS、DNS、provision、宝塔、
激活与错误列表。失败汇总在控制台只预览前若干条，完整信息以 CSV 为准。

## 退出码

| 退出码 | 含义 |
| --- | --- |
| `0` | 所有阶段完成，且没有记录的失败项 |
| `1` | 存在失败项，或配置/预检/阶段执行失败 |
| `2` | 命令行参数错误（argparse 约定） |
| `3` | 部署完成，但激活等待达到上限 |
| `130` | 用户中断 |

PowerShell 包装对退出码 `3` 输出警告并返回 `$false`；对其它非零退出码输出错误并返回
`$false`。需要精确退出码时直接调用 Python 入口。

## PowerShell 包装

`PS/WpOnline/WpOnline.psm1` 中的 `Deploy-WpSitesOnline` 保留原参数名与常用默认值：

```powershell
Deploy-WpSitesOnline -HostName server2 -CfAccount account2
Deploy-WpSitesOnline -HostName server2 -CfAccount account2 -LocalDebug
```

包装通过环境变量 `PYS`（PowerShell 中为 `$env:PYS`）定位本包目录，未设置时按模块位置回退到仓库路径；Python 解释器默认
使用 `python`，可用 `PYTHON` 环境变量覆盖。这里的 `PYS` 与命令行示例中用于简化路径的 shell 变量 `$pys` 不是同一个机制。
包装只暴露原命令参数，完整选项请直接使用 Python 入口。

## 目录结构

```text
pys/
├── deploy_wpsitesonline.py          # 跨平台入口
└── wp_site_deploy/
    ├── __main__.py                  # python -m wp_site_deploy
    ├── cli.py                       # 参数解析与退出码
    ├── options.py                   # DeployOptions
    ├── pipeline.py                  # 阶段编排
    ├── config.py                    # 服务器/VPS/人员映射
    ├── tables.py                    # 域名表、routes.map、结果 CSV
    ├── paths.py                     # 默认路径与环境变量
    ├── remote.py                    # SSH/SCP 封装
    ├── logging_utils.py             # 日志、进度、等待
    ├── report.py                    # 结果 CSV 与汇总
    ├── deps.py                      # 复用现有工具库
    └── stages/
        ├── routes.py                # routes.map 上传/合并
        ├── cloudflare.py            # zone/DNS/provision/激活刷新
        ├── spaceship.py             # NS 检查与更新
        ├── bt.py                    # 宝塔建站与伪静态
        ├── nginx.py                 # 目标机 nginx 维护
        └── activation.py            # 激活等待
```

各阶段只依赖 `models`、`errors`、`logging_utils` 与对应工具库；需要调整某一阶段时不必改
动 CLI 或主流程。

## 验证

```bash
cd wp/woocommerce/woo_df/pys
python -m pytest wp_site_deploy/tests -q
ruff check wp_site_deploy deploy_wpsitesonline.py
pyright wp_site_deploy deploy_wpsitesonline.py
python deploy_wpsitesonline.py --help
python deploy_wpsitesonline.py --server server2 --cf-account account2 \
  --table /path/to/table.conf --local-debug
```

测试覆盖域名表解析、配置解析、CLI 默认值、routes.map、NS/结果 CSV，以及 Cloudflare、
Spaceship、宝塔与激活阶段的并发逻辑；不访问真实 API。

## 相关文档

- [建站命令行说明](../Readme@建站命令行说明.md)
- [Cloudflare 账号添加域名、获取 NS 与激活](../ReadMe@CF账号添加域名@获取NS与激活.md)
- [Cloudflare DNS 工具](../../cf_api/cloudflare_dns_tool.py)
- [Spaceship API](../../spaceship_api/spaceship_api.py)
- [宝塔 API](../../bt_api/btapi.py)
