[toc]

## 概述

本文用于排查 zsh 交互会话偶发卡住几十秒到数分钟后恢复的问题，并记录 2026-12-23 的一次实际排查。卡顿可能来自服务器端的 zsh 插件或配置，也可能只是 SSH(Secure Shell，安全外壳协议)/网络链路或终端显示层冻结；先收集运行中的现象和服务端证据，再决定是否调整插件配置。

zsh 环境与插件部署见 [Readme@deploy_omz.md](Readme@deploy_omz.md)。

## 快速分流

卡顿发生时先不要急着关闭终端，按现象缩小范围：

- **按键无回显，另一个 SSH 会话也同时卡住**：优先怀疑客户端网络、SSH 连接或终端本身；服务器侧通常没有对应日志。
- **只有当前会话卡，另一个会话执行 `echo` 或 `date` 正常**：问题在当前 SSH 连接或该会话的 tty/前台进程，继续观察按键是否有回显以及 `Ctrl-C` 的反应。
- **按一次 `Ctrl-Q` 立即恢复**：高度可能是终端输出流控(XOFF，Transmitter Off，停止发送信号)暂停，见下文 **终端输出流控**。
- **不按键也会自行恢复**：更符合 SSH/TCP(Transmission Control Protocol，传输控制协议)重传退避或客户端网络抖动；XOFF 不会自行超时恢复。
- **字符有回显，但回车后不返回提示符**：卡在命令执行、`precmd` 或 ZLE(Zsh Line Editor，zsh 行编辑器)/插件阶段，重点看进程状态和插件日志。
- **字符完全打不出来**：先验证终端和 SSH 是否冻结，不要直接归因到 zsh 插件。

## 收集服务端证据

### 时间线与 zsh 历史

zsh 扩展历史把命令时间记录为 `: <epoch>:<elapsed>;<command>`，其中 `<epoch>` 是秒级时间戳，`<elapsed>` 是耗时。查看最近命令并转换为本地时间：

```bash
python3 - <<'EOF'
import datetime, os, re

path = os.path.expanduser('~/.zsh_history')
for line in open(path, errors='replace').read().splitlines()[-20:]:
    m = re.match(r':\s*(\d+):\d+;(.*)', line)
    if m:
        ts = datetime.datetime.fromtimestamp(int(m.group(1)))
        print(ts.strftime('%F %T'), m.group(2))
EOF
```

同时查看插件数据文件、锁文件和历史文件的修改时间：

```bash
stat -c '%y %s %n' ~/.z ~/.z.lock ~/.zsh_history
```

`~/.z` 由 `z` 插件的 `precmd` 更新，而空行回车也会触发一次 `precmd`。因此 `.z` 的时间戳只表示“发生过一次 prompt/precmd”，不能单独证明命令何时结束或 shell 是否被阻塞。

### 系统资源与内核日志

先排除服务器整体被 CPU(Central Processing Unit，中央处理器)、磁盘或内存拖慢：

```bash
uptime
free -h
dmesg -T | grep -v 'UFW BLOCK' | tail -n 50
sar -u -q -d -f "/var/log/sysstat/sa$(date +%d)" | tail -n 40
```

`dmesg` 通常需要 root 权限。`sar` 默认的采样间隔较粗，可能漏掉很短的高峰；如果事件时段没有对应采样，不要仅因平均值正常就断言没有瞬时抖动。

### zsh 进程与插件日志

查看是否有异常子进程或卡住的 shell：

```bash
ps -eo pid,ppid,tty,stat,etime,time,wchan:24,cmd | grep -E '[z]sh|opencode'
```

结合插件实现与日志判断：

- **`z` 插件**：`_zshz_precmd` 通过 `&!` 在后台更新 `~/.z`，`flock` 等待超时默认 1 秒；锁竞争失败会静默跳过写入，一般不会让主 shell 等上数分钟。可以检查 `~/.z.lock` 是否长期没有变化以及 `~/.z` 内容是否正常。
- **`zsh-autocomplete` 与 `zasync`**：补全在独立 `zpty` 子进程中异步执行，默认超时 1 秒、超时后冷却 10 秒；递归补全的提示会写到日志中，但不等同于主 shell 卡死。日志位置：

  ```bash
  tail -n 20 ~/.local/state/zsh-autocomplete/log/"$(date +%F)".log
  ```

- **`ls *md` 后再按上下箭头卡住**：这是另一类已知补全问题，处理方式见 [Readme@deploy_omz.md](Readme@deploy_omz.md) 的故障排查部分，不要和整会话冻结混为一类。
- **主题与 git prompt**：确认卡顿时的当前目录是否是 git 仓库，以及主题是否调用较慢的 VCS(Version Control System，版本控制系统)命令；非仓库目录通常很快返回。

### SSH 连接与网络状态

服务器侧可以查看当前 SSH 连接的 TCP 状态：

```bash
ss -tinp | grep -A1 sshd
```

关注 `rtt`(RTT，Round-Trip Time，往返时延)、`rto`(RTO，Retransmission Timeout，重传超时)、`retrans`、`bytes_retrans`、`rcv_ooopack` 和 `Send-Q`：

- `rtt` 很高或 `rto` 较大时，交互响应会明显变慢。
- `retrans` 和 `bytes_retrans` 持续增加，说明链路上有丢包与重传。
- `rcv_ooopack` 非零表示收到过乱序包，通常伴随链路质量波动。
- 这些指标是连接建立以来的累计值，不是历史时间序列；排查时只能证明链路存在重传/乱序风险，不能精确证明某次卡顿发生在哪一秒。

SSH 登录日志通常不会记录已建立会话的短暂冻结，`/var/log/auth.log` 中没有断线记录不能排除网络卡顿。

### 终端输出流控

Linux pty(Pseudo Terminal，伪终端)的输出缓冲约为 4096 字节。如果终端输出被暂停，前台命令写满缓冲区后会阻塞在输出上，直到输出恢复，之后 shell 才会继续执行 `precmd` 并显示新提示符。

排查方式：

- 在卡住时按一次 `Ctrl-Q`。如果立即恢复，基本可以确认此前处于 XOFF 流控暂停状态(常见触发方式是 `Ctrl-S`)。
- XOFF 不会自行超时解除；没有按 `Ctrl-Q` 却自己缓回来时，流控不是主要原因。
- 输出较大的命令更容易触发该现象。例如 111 行、3894 字节的 `wp-config.php` 经 `nl` 输出为 4671 字节，超过 4096 字节的 pty 缓冲；在输出暂停的情况下会阻塞写入。

## 2026-12-23 事件记录

**现象**：用户反馈 zsh 会话卡住数分钟后恢复。会话历史时间线：

| 本地时间 | 观察 |
| --- | --- |
| 13:59:33 | 执行 `cls` |
| 13:59:38 | 执行 `nl` 查看一个 `wp-config.php`(111 行，文件 3894 字节，输出 4671 字节) |
| 14:01:22 | `~/.z` 更新到该时间戳，说明期间出现过一次 prompt/precmd |
| 14:03:46 | 输入并启动 `opencode` |

从 `nl` 到下一次 prompt 记录约 1 分 44 秒，到下一条命令约 4 分 08 秒。

**排查结果**：

- 系统资源正常：48 个 CPU 上 load 约 2，CPU idle 高于 95%，`iowait` 约 0.01%，磁盘延迟约 10ms，内存充足；未发现 OOM(Out Of Memory，内存耗尽)、hung task 或相关内核错误。
- `z` 插件没有锁死迹象：`~/.z.lock` 保持旧时间戳，`.z` 条目正常；背景更新加 1 秒锁超时也不支持主 shell 被阻塞数分钟。
- `zsh-autocomplete` 日志只有递归补全提示，没有与该时间窗对应的阻塞报错；补全超时 1 秒、冷却 10 秒，工作进程与主 shell 隔离。当前目录不是 git 仓库，主题的 git 提示不经过慢路径。
- zsh 进程在约 3 小时内累计 CPU 时间约 5 秒，没有 CPU 忙等。
- 排查时(约 14:16，事后采样)这条 SSH 连接的 TCP 统计为：RTT 约 215–246ms、RTO 约 430ms、累计重传 123 个报文段、`bytes_retrans` 约 139,620 字节(约占已发送 27MB 的 0.5%)、`rcv_ooopack` 26。链路本身存在丢包和乱序，具备偶发 TCP 重传退避造成终端冻结的条件。

**判断**：现有证据不支持“zsh 插件、配置和输入发生了冲突导致卡死”的结论；没有发现插件锁、超时或 CPU 异常。更可能是客户端到服务器之间的 SSH/终端链路短暂冻结(高延迟、丢包和重传)，服务器侧 zsh 可能已经返回，只是界面没有刷新。由于没有事件发生时的历史 TCP 计数，这一归因属于高度怀疑而非完全证实。

另外，`nl` 输出 4671 字节大于 pty 的 4096 字节缓冲；如果当时曾按 `Ctrl-Q` 才恢复，则可以按终端输出流控解释。若没有按任何键就自行恢复，则流控基本可以排除。

## 再次发生时如何记录

- 先记录准确时间和恢复方式：自行恢复、按 `Ctrl-Q` 恢复、按 `Ctrl-C` 恢复，还是重连后恢复。
- 观察卡住时输入字符是否有回显，以及另一个 SSH 会话能否正常执行 `date` 和 `echo`。
- 恢复后保存 `~/.zsh_history` 最近命令、`stat ~/.z ~/.z.lock ~/.zsh_history`、`zsh-autocomplete` 当日日志、`sar` 同时段数据和 `ss -tinp | grep -A1 sshd` 的 TCP 统计。
- 如果反复出现在同一台服务器、某些命令或某些目录，再考虑临时记录 `preexec`/`precmd` 时间戳来区分命令执行、`precmd` 和 ZLE 阶段，验证后及时移除临时记录。

## 相关文件

- [Readme@deploy_omz.md](Readme@deploy_omz.md)：zsh/Oh My Zsh 环境、插件清单与常规故障排查。
- [README.md](README.md)：本目录脚本与文档总入口。
