# 知微见著（FQMA）交接与运行说明

> 基于肠道微生物领域知识的多源异构数据联邦查询与管理多智能体

本分支用于复现独立盲测。[丰度观察候选启动与评分](deploy/ontop/丰度观察评测.md)

[服务器部署与维护](docs/operations/部署与维护.md) · [GMQA 抽样评测与复现](tools/gmqa-evaluation/README.md)

## 1. 目录与边界

| 目录/文件 | 用途 |
| --- | --- |
| `frontend/` | Vue 3 + Vite 用户端与管理端界面 |
| `backend/` | Flask API、多智能体查询、数据资产管理与映射生成 |
| `backend/data/GMQA/` | 肠道微生物领域本体、R2RML 映射、问答数据 |
| `backend/data/RODI/` | 学术会议联邦问答示例本体、映射、问答数据 |
| `backend/.env.example` | 不含秘密的配置模板 |
| `start.sh` / `start.bat` | macOS/Linux 与 Windows 一键启动脚本 |

本包不能在没有数据库的情况下还原完整联邦查询结果：Neo4j、MySQL、PostgreSQL（以及关系库 SPARQL 路由需要的 Ontop 服务）需要由接手者自行部署或接入。请只连接自己有权限的开发/测试数据库。

## 2. 环境要求

- Python **3.12**（推荐 Conda 环境名 `MAFQ4GM`）
- Node.js **20.19+** 或 **22.12+**
- npm
- 本机 Neo4j、MySQL、PostgreSQL；如需执行 GMQA 的关系库 SPARQL 联邦改写，还需要本机 Ontop 服务
- macOS/Linux：`curl`、`lsof`；Windows：PowerShell 或命令提示符

建议使用隔离环境，避免污染系统 Python。

```bash
# macOS / Linux
conda create -n MAFQ4GM python=3.12 -y
conda activate MAFQ4GM
pip install -r backend/requirements.txt

cd frontend
npm ci
cd ..
```

若没有 Conda，也可以使用 Python 3.12 虚拟环境；Windows 的 `start.bat` 会自动创建根目录下的 `.venv` 并安装后端依赖。

## 3. 配置 API 与数据库

### 3.1 创建本地配置文件

`backend/.env` 是本机/服务器私有配置，绝不能提交到 Git、压缩包或截图中。

```bash
cp backend/.env.example backend/.env
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

将第二条命令产生的随机字符串写入 `FQMA_SECRET_KEY`。随后编辑 `backend/.env`：

```dotenv
# 问答模型二选一：GLM 使用 ZHIPU_API_KEY，DeepSeek 使用 DEEPSEEK_API_KEY。
FQMA_MODEL=glm
ZHIPU_API_KEY=<你的智谱 API Key>
DEEPSEEK_API_KEY=<你的 DeepSeek API Key>

# 智能化映射（MA4ROM）默认可复用 DEEPSEEK_API_KEY；如需独立账号再单独填写。
MA4ROM_LLM_PROVIDER=deepseek
MA4ROM_LLM_MODEL=deepseek-chat
MA4ROM_LLM_API_KEY=

FQMA_SECRET_KEY=<刚生成的随机字符串>
FQMA_CURRENT_DATASET=GMQA

# GMQA：图数据库、关系数据库、Ontop（按实际部署填写）。
FQMA_GMQA_NEO4J_URI=bolt://127.0.0.1:7687
FQMA_GMQA_NEO4J_USER=<neo4j-user>
FQMA_GMQA_NEO4J_PASSWORD=<neo4j-password>
FQMA_GMQA_MYSQL_HOST=127.0.0.1
FQMA_GMQA_MYSQL_PORT=3306
FQMA_GMQA_MYSQL_USER=<mysql-user>
FQMA_GMQA_MYSQL_PASSWORD=<mysql-password>
FQMA_GMQA_POSTGRES_HOST=127.0.0.1
FQMA_GMQA_POSTGRES_PORT=5432
FQMA_GMQA_POSTGRES_USER=<postgres-user>
FQMA_GMQA_POSTGRES_PASSWORD=<postgres-password>
FQMA_GMQA_ONTOP_GUTMGENE_URL=http://127.0.0.1:8082/sparql
FQMA_GMQA_ONTOP_GUTMDISORDER_URL=http://127.0.0.1:8083/sparql
FQMA_GMQA_ONTOP_KEGG_URL=http://127.0.0.1:8084/sparql
FQMA_GMQA_ONTOP_KEGG_COMPLETE_URL=http://127.0.0.1:8081/sparql
```

模板已经按本机端口填写了 `127.0.0.1`，没有任何服务器地址。GMQA 与 RODI 分别读取自己的本机连接变量（`FQMA_GMQA_*`、`FQMA_RODI_*`）；仅使用 GMQA 时可先留空 RODI 的账号密码。

### 3.2 模型与安全开关

- GLM：设置 `FQMA_MODEL=glm` 并填写 `ZHIPU_API_KEY`。
- DeepSeek：设置 `FQMA_MODEL=ds` 并填写 `DEEPSEEK_API_KEY`。
- `MA4ROM_MAPPING_CACHE_ENABLED=1` 可复用已通过真实数据库验证的智能映射缓存，避免无谓模型调用。
- `FQMA_ALLOW_PUBLIC_REGISTRATION=0` 是公网默认值；只有确实需要注册演示时才改为 `1`。
- API 调用会产生费用。请使用个人/项目自己的 Key，设置额度和访问限制。

## 4. 启动前端与后端

### 方式 A：一键启动（推荐）

macOS/Linux：

```bash
chmod +x start.sh
./start.sh
# 输入 1，启动 Web 应用
```

Windows：双击 `start.bat`，输入 `1`。

正常情况下：

- 前端：<http://127.0.0.1:9097>
- 后端健康检查：<http://127.0.0.1:9098/api/health>

`start.sh` 默认以生产预览方式构建前端；需要修改 UI 时可使用：

```bash
FQMA_FRONTEND_SERVE_MODE=dev ./start.sh
```

若 Conda 环境不叫 `MAFQ4GM`，可明确指定 Python：

```bash
FQMA_PYTHON_BIN=/完整路径/bin/python ./start.sh
```

### 方式 B：开发时分别启动

开两个终端，均确认已加载 `backend/.env` 所在的项目目录。

```bash
# 终端 1：后端
conda activate MAFQ4GM
cd backend
python app.py
```

```bash
# 终端 2：前端
cd frontend
npm run dev
```

启动后先执行：

```bash
curl http://127.0.0.1:9098/api/health
```

看到 `"status": "healthy"` 再打开前端。后端没有就绪时，前端的 `/api/*` 请求会失败。

## 5. 导入数据、本体与映射

### 5.1 推荐操作顺序（管理端）

1. 启动系统，使用管理员账号登录。
2. 进入目标**应用领域**（GMQA 或 RODI）→ **数据导入**。
3. 先使用 CSV 预览，核对表头、字段类型、目标数据源、库名和表名；确认无误后再执行导入。
4. 在 **数据源** 中查看表、字段、行数和样例，确认真实数据已经入库。
5. 在 **本体** 中导入/启用 OWL、RDF/XML 或 TTL 文件；系统主本体位于 `backend/data/<数据集>/ontology/ontology.owl`。
6. 在 **智能化映射** 中创建或导入 R2RML/Turtle 映射，先做语法校验与真实行探测，再启用映射。
7. 切换到普通用户，执行自然语言联邦查询。

导入数据库会写入目标库。第一次操作请使用空的开发库，并在导入前完成备份；不要在不清楚字段含义时覆盖生产表。

### 5.2 数据资产的位置

```text
backend/data/GMQA/ontology/     # GMQA 领域本体
backend/data/GMQA/mapping/      # GMQA R2RML / Turtle 映射
backend/data/GMQA/QAsets/       # GMQA 问答对
backend/data/RODI/ontology/     # RODI 本体
backend/data/RODI/mapping/      # RODI 映射
backend/data/RODI/QAsets/       # RODI 问答对
```

如果替换了本体、表结构或映射文件，应该重新做映射语法校验、SPARQL→原生查询编译和真实行探测；旧缓存不应被当作新数据的正确性证明。

### 5.3 可选的命令行数据引导脚本

这部分只给了解数据源结构的维护者使用；默认优先管理端操作。执行前请先以 `--dry-run` 验证，并保证 `.env` 已配置。所有命令从 `backend/` 目录执行。

```bash
cd backend

# RODI：从固定版本的公开 dump 物化当前映射所需 MySQL 表。
# 先 dry-run；确认后去掉 --dry-run 才会写入 MySQL。
python scripts/bootstrap_mapping_mysql.py \
  --dataset RODI --target mysql_main --dry-run

# RODI：将 PostgreSQL 中的会议数据写入指定 Neo4j 图。
python scripts/import_rodi_to_neo4j.py \
  --source postgresql --graph-source neo4j
```

GMQA 的干预事实导入脚本要求提供 food、drug、disorder 三类观察 CSV 和关联 CSV；先按如下形式做校验：

```bash
python scripts/import_gmqa_interventions_to_neo4j.py \
  --food-observations <food-observations.csv> \
  --food-relationships <food-relationships.csv> \
  --drug-observations <drug-observations.csv> \
  --drug-relationships <drug-relationships.csv> \
  --disorder-observations <disorder-observations.csv> \
  --disorder-relationships <disorder-relationships.csv> \
  --dry-run
```

确认统计与字段匹配后，再移除 `--dry-run` 执行幂等写入。`import_rodi_to_neo4j.py --clear` 会清除已有 RODI 图数据，除非明确要重建且已备份，否则不要使用。

## 6. 日常开发与验证

```bash
# 前端构建（发布或改 UI 后必须执行）
cd frontend && npm run build

# 前端运行时边界测试
npm run test:runtime-guard

# 后端测试（按仓库中可用测试选择执行）
cd ../backend
python -m pytest
```

建议的最小验收顺序：

1. `GET /api/health` 返回 healthy；
2. 管理端能看到对应数据源及表样例；
3. 本体、映射文件可通过校验；
4. 分别验证 Neo4j、MySQL、PostgreSQL/Ontop 路由；
5. 最后再执行 GMQA 或 RODI 的复杂联邦问题。

## 7. 常见问题

| 现象 | 优先检查 |
| --- | --- |
| 后端提示 API Key 未设置 | `backend/.env` 是否存在、模型类型与对应 Key 是否匹配、是否重启后端 |
| 前端显示 500 / 代理失败 | 先访问 `/api/health`，再查看 `backend/backend.log` |
| MySQL/PostgreSQL 查询中断 | 检查网络/VPN、主机端口、账号权限、库名和连接池限制 |
| 查询返回 0 条 | 先查目标表是否有数据，再查本体术语、映射、路由数据源与筛选条件 |
| 映射生成长时间未完成 | 使用弹窗中的取消按钮；检查数据库可达性与 Schema 权限后再重试 |
| 前端模块无法解析 | 在 `frontend/` 执行 `npm ci`，随后 `npm run build` |

## 8. 安全与交接规则

- `backend/.env` 只保留在个人电脑或服务器，不传微信群、不上传仓库、不放进答辩材料。
- 每位使用者都应生成自己的 `FQMA_SECRET_KEY`，不要复制别人的会话密钥。
- 数据库最小权限原则：导入账号与查询账号建议分开；查询账号不应拥有删除权限。
- 公开部署前关闭注册、限制网络入口，并为 API Key 设置额度上限。
- 本包不含原始第三方数据 dump；请依据数据许可自行下载、清洗和导入，并保留来源与许可证记录。

---

### 最短启动路径

```bash
cp backend/.env.example backend/.env    # 填入自己的 Key 与数据库配置
conda create -n MAFQ4GM python=3.12 -y
conda activate MAFQ4GM
pip install -r backend/requirements.txt
(cd frontend && npm ci)
./start.sh                              # 选择 1
```
