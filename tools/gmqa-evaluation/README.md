# GMQA 四组问答评测

这三个脚本分别抽题、发起普通用户请求、核对三步查询表。从仓库根目录运行。评分器使用 `backend/requirements.txt` 指定的 RDFLib 版本和仓库内的 `backend/fqma_engine/sparql_lexical.py` 解析 SPARQL 字段来源。

下面的 Bash 示例使用已部署服务器的普通用户账号。`QA` 指向授权使用的 GMQA 中文题库，`ZHIWEI_URL` 为实际应用的协议、主机和端口。`OUT` 为本次评测新建的私有输出目录，包含问答、来源查询和返回数据。

```bash
export QA=/path/to/GMQA.json
export ZHIWEI_URL=http://127.0.0.1:9097
read -rp '网页用户名 ' ZHIWEI_USERNAME
read -rsp '网页密码 ' ZHIWEI_PASSWORD && printf '\n'
export ZHIWEI_USERNAME ZHIWEI_PASSWORD
umask 077
OUT=$(mktemp -d)
TOOLS=tools/gmqa-evaluation

python -X utf8 "$TOOLS/gmqa_sample.py" --qa "$QA" --seed 20261129 --count 10 --output "$OUT/manifest.json"
python -X utf8 "$TOOLS/gmqa_run_http.py" --url "$ZHIWEI_URL" --manifest "$OUT/manifest.json" --runs "$OUT/runs"
unset ZHIWEI_USERNAME ZHIWEI_PASSWORD
python -X utf8 "$TOOLS/gmqa_score.py" --qa "$QA" --manifest "$OUT/manifest.json" --runs "$OUT/runs" \
    --dataset backend/data/GMQA/dataset.json --backend backend --output "$OUT/report.json"
```

- 抽样清单固定题库 SHA-256、随机种子、题号和中文原文。测试留出样本时提供新种子与 `--exclude-manifest <既有清单>`，四种开关组合共用这一份新清单。
- HTTP 工具默认依次测试本体和修复的 `11`、`10`、`01`、`00` 四组。已有普通用户令牌可通过环境变量 `ZHIWEI_TOKEN` 提供。程序将原题干和两项开关发送到 `/api/query`，逐次将请求、HTTP 状态、业务响应及耗时写入 `runs/<组合>/q<题号>.json`。运行中断后可直接检查已落盘的响应。
- 评分器检查每次请求的题干和开关，核对实际数据源、字段含义、带类型的值、空值及重复行。每组的 `data_correct` 表示三步数据正确数，`correct` 还要求应用确认答案完整且没有执行失败、降级或聚合告警。`unverified` 表示现场响应或字段来源不足以判定。请求数未达到该组应测数量时，正确率为 `null`。
- 服务器侧基线使用相同的应用查询路由、真实模型和数据库，通过每组独立的 Flask 应用实例执行。上面的 HTTP 复现方式通过一个实际部署入口访问。对照见[四组合基线](../../docs/evaluation/GMQA-10题四组合实测.md)和[原生查询核查](../../docs/evaluation/GMQA-10题基线逐库核查.md)。
