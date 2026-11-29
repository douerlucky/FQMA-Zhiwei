# 在执行面板显示 Ontop 改写的 SQL

本目录包含知微用于 Ontop 5.5.0 的查询日志接收器。Python 后端为每次本机请求在私有目录创建一次性子目录，附上随机请求标识。Ontop 完成查询后将对应的改写事件原子写回该子目录，Python 校验请求标识和行数后提取原生 SQL 并清理临时文件。界面可据此区分规划阶段的 SPARQL 和关系库执行阶段的 SQL。

## 编译

在 Linux 的本文件所在目录执行以下命令。使用与 Ontop 进程匹配的 JDK；本版在 JDK 17 和 Ontop CLI 5.5.0 上验证。先设置指向 JDK、Ontop 安装目录、部署数据目录的 `JAVA_HOME`、`ONTOP_HOME`、`APP_DATA_DIR`。

```bash
set -eu
umask 077
: "${JAVA_HOME:?}" "${ONTOP_HOME:?}" "${APP_DATA_DIR:?}"
build_dir=$(mktemp -d)
mkdir "$build_dir/classes"
"$JAVA_HOME/bin/javac" -encoding UTF-8 -cp "$ONTOP_HOME/lib/*" \
  -d "$build_dir/classes" RequestQueryLogSink.java
"$JAVA_HOME/bin/jar" --create --file "$build_dir/zhiwei-request-log.jar" \
  -C "$build_dir/classes" .
"$JAVA_HOME/bin/jar" --list --file "$build_dir/zhiwei-request-log.jar"
```

清单中应包含 `zhiwei/ontop/RequestQueryLogSink.class`。

## 接入部署

1. 将生成的 JAR 安装到该用户维护的 `$ONTOP_HOME/jdbc/`。本部署的 Ontop 启动器会将 `lib/*` 和 `jdbc/*` 同时加入类路径。
2. 创建权限为 `0700` 的临时目录，例如 `install -d -m 700 "$APP_DATA_DIR/run/ontop-query-traces"`。在应用后端与每一个本机 Ontop 进程的启动环境中均设置 `FQMA_ONTOP_TRACE_DIR="$APP_DATA_DIR/run/ontop-query-traces"`。本部署的这些进程使用同一个 Linux 账号。
3. 将本目录 `capture.properties` 中的配置项合入各端点已有的运行时 properties，保留其 JDBC、映射、数据库元数据等设置。通过 `ontop endpoint -p "$properties" ...` 加载合并文件。SQL 与凭据应保留在服务端的受限目录中。
4. 逐一重载端点。在每个端点对一个真实映射属性执行只读 SELECT，确认返回记录后再处理下一个端点。最后重新加载 Python 后端，使它获得同一临时目录配置。
5. 在普通查询页提交一次涉及 MySQL 或 PostgreSQL 的问题，展开对应子查询的路由阶段及分步结果。检查两处 SQL 一致，并通过正常的表名、行数和数据源查验这次查询。旧会话中未保存原生 SQL 时，界面会提示未记录。

原部署的端点启动参数、私有数据库连接和恢复步骤保存在维护方持有的本机运行手册中。
