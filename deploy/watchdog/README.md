# 知微 9097 用户级保活

适用部署位于 Linux 主机的独立数据目录。复用现有 `bin/start-app`、`bin/start-ontop`、`bin/start-neo4j` 和原配置启动同一实例。需要已导入的数据库、可用的 user systemd 管理器及 linger。运行账号为文件与服务所有者。

## 安装

在服务器的本目录中，用部署账号填写实际数据目录并执行以下命令。

```bash
export APP_DATA_DIR=/path/to/your/deployment
bash install-watchdog.sh
```

安装脚本会通过 logind 为本用户启用 linger。若系统策略要求管理员授权，由管理员执行 `loginctl enable-linger <部署账号>` 后继续。用户的 systemd 配置目录只保存启动链接；实际脚本、单元、状态、日志与更新前备份位于数据目录。

## 日常检查

```bash
loginctl show-user "$(id -un)" -p Linger
systemctl --user is-enabled zhiwei-watchdog.timer zhiwei-logrotate.timer
systemctl --user list-timers --all 'zhiwei-*'
cat "$APP_DATA_DIR"/run/watchdog-status.json
tail -n 50 "$APP_DATA_DIR"/logs/watchdog.log
"$APP_DATA_DIR"/bin/zhiwei status
```

定时器每分钟检查一次，支持无人登录启动。MySQL、PostgreSQL 和 Neo4j 用只读查询；五个 Ontop 端点按各自映射取一个值；9098 检查健康 JSON，9097 验证登录页、当前构建的 JavaScript 和经过前端代理的后端健康响应。执行锁避免定时任务与人工 `bin/zhiwei start` 同时拉起进程。进程退出时，发现端口空闲即尝试拉起。拉起失败后按 1、2、4、8、15 分钟退避，恢复后清零。

同一 PID 的 Web 或 Ontop 服务连续三轮不健康时，先复查并核对 PID、用户和预期命令。服务正在处理数据库或模型请求时推迟恢复；前端仍有已建立客户端连接时也推迟重启。满足条件时用 pidfd 向目标发送 TERM，再调用原启动器。仍存活的数据库若查询失败，以及身份或端口冲突，应检查状态字段、数据库日志及网络。对于这些情形保活脚本保留现场。状态里的 `checked_at` 为 Unix 秒。检查新鲜度，例如：

```bash
date -d "@$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["checked_at"])' "$APP_DATA_DIR/run/watchdog-status.json")"
```

另一个用户定时器每小时检查诊断日志。Web、Ontop 和保活日志超过 25 MiB 后保留五代并逐步压缩。状态记录数据目录所在文件系统的可用空间，低于 5 GiB 时记入保活日志。查询审计与数据库业务文件各自独立保存。

## 人工维护与暂缓

```bash
touch "$APP_DATA_DIR"/run/watchdog.pause
# 完成维护并确认原配置安全后
rm "$APP_DATA_DIR"/run/watchdog.pause
systemctl --user start zhiwei-watchdog.service
```

需长期停用自动恢复和日志轮转时执行 `systemctl --user disable --now zhiwei-watchdog.timer zhiwei-logrotate.timer`。这不会直接停止业务进程。

## 隔离测试

从服务器 Bash 会话运行：

```bash
"$APP_DATA_DIR/envs/Zhiwei-Agent/bin/python" verify-recovery.py
```

测试使用临时回环端口和独立进程，验证进程退出后拉起、连续三次实际 HTTP 失败后恢复、PID/端口冲突保护、失败退避。生产主机供电、挂载、内核、交换网络和校外 VPN 的可用性需单独保障。
