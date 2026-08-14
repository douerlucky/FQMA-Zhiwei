#!/bin/bash

# ========================================
# 🚀 FQMA 一键启动脚本 (macOS / Linux)
# 放在 FQMA/ 根目录运行；后端源码位于 backend/。
# ========================================

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FRONTEND_DIR="$SCRIPT_DIR/frontend"
BACKEND_DIR="$SCRIPT_DIR/backend"
BACKEND_LOG="$BACKEND_DIR/backend.log"
REQUIREMENTS="$BACKEND_DIR/requirements.txt"

# 开发机和正式服务器的 Conda 安装位置不同。允许显式覆盖，并按用户目录
# 与常见系统目录依次探测，避免服务器为了改路径而长期保持 start.sh 脏状态。
PYTHON_BIN="${FQMA_PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
    for CANDIDATE in \
        "$HOME/miniconda3/envs/MAFQ4GM/bin/python" \
        "$HOME/anaconda3/envs/MAFQ4GM/bin/python" \
        "/opt/anaconda3/envs/MAFQ4GM/bin/python" \
        "/opt/miniconda3/envs/MAFQ4GM/bin/python"; do
        if [ -x "$CANDIDATE" ]; then
            PYTHON_BIN="$CANDIDATE"
            break
        fi
    done
fi

echo ""
echo -e "${BLUE}════════════════════════════════════════${NC}"
echo -e "${BLUE}         🧬 FQMA 一键启动               ${NC}"
echo -e "${BLUE}════════════════════════════════════════${NC}"
echo ""
echo -e "  请选择启动模式:"
echo -e "    ${GREEN}[1]${NC} 启动 Web 应用（前端 + 后端）"
echo -e "    ${GREEN}[2]${NC} 交互式命令行查询（直接运行 main.py）"
echo ""
read -rp "  请输入选项 (1/2，默认 1): " MODE_CHOICE
MODE_CHOICE="${MODE_CHOICE:-1}"

if [[ "$MODE_CHOICE" != "1" && "$MODE_CHOICE" != "2" ]]; then
    echo -e "${RED}❌ 无效选项，请输入 1 或 2${NC}"
    exit 1
fi

# ── 检查 Conda Python ────────────────────
echo ""
echo -e "${YELLOW}[1/5] 检查 Conda 环境...${NC}"

if [ ! -x "$PYTHON_BIN" ]; then
    echo -e "${RED}❌ 未找到 MAFQ4GM 环境 Python${NC}"
    echo -e "${YELLOW}💡 可设置 FQMA_PYTHON_BIN=/完整路径/bin/python 后重试${NC}"
    echo -e "${YELLOW}💡 请确认 MAFQ4GM 环境存在：conda env list${NC}"
    exit 1
fi
echo -e "${GREEN}✅ Conda Python: $($PYTHON_BIN --version) ($PYTHON_BIN)${NC}"

# ── 使用现有 Conda 环境依赖 ──────────────
echo -e "${YELLOW}[2/5] 检查 Python 依赖...${NC}"
if [ -f "$REQUIREMENTS" ]; then
    echo -e "${GREEN}✅ 使用现有 Conda 环境 MAFQ4GM，跳过自动 pip install${NC}"
    echo -e "${YELLOW}   如需补依赖，请手动运行：conda activate MAFQ4GM && pip install -r requirements.txt${NC}"
else
    echo -e "${YELLOW}⚠️  未找到 requirements.txt，跳过${NC}"
fi

# ══════════════════════════════════════════
#  模式 2: 交互式命令行查询
# ══════════════════════════════════════════
if [ "$MODE_CHOICE" = "2" ]; then
    echo ""
    echo -e "${BLUE}════════════════════════════════════════${NC}"
    echo -e "${BLUE}   🔬 交互式查询模式                    ${NC}"
    echo -e "${BLUE}════════════════════════════════════════${NC}"
    echo ""
    echo -e "  直接运行 main.py，可手动输入自然语言问题进行查询。"
    echo -e "  输入 ${YELLOW}exit${NC} 或直接回车退出。"
    echo ""
    cd "$BACKEND_DIR"
    "$PYTHON_BIN" main.py --interactive
    echo ""
    echo -e "${GREEN}✅ 查询会话已结束。${NC}"
    exit 0
fi

# ══════════════════════════════════════════
#  模式 1: 启动 Web 应用
# ══════════════════════════════════════════
echo -e "${YELLOW}[3/5] 检查 Node.js...${NC}"

if ! command -v node &>/dev/null; then
    echo -e "${RED}❌ 未找到 Node.js，请从 https://nodejs.org 安装${NC}"
    exit 1
fi
echo -e "${GREEN}✅ Node.js: $(node -v)${NC}"

echo -e "${YELLOW}[4/5] 检查前端依赖...${NC}"

if [ ! -d "$FRONTEND_DIR" ]; then
    echo -e "${RED}❌ 未找到 frontend 目录: $FRONTEND_DIR${NC}"
    exit 1
fi

if [ ! -f "$BACKEND_DIR/app.py" ]; then
    echo -e "${RED}❌ 未找到后端入口: $BACKEND_DIR/app.py${NC}"
    exit 1
fi

if [ ! -d "$FRONTEND_DIR/node_modules" ]; then
    echo "  首次运行，正在安装前端依赖（约 2-5 分钟）..."
    cd "$FRONTEND_DIR" && npm install
    if [ $? -ne 0 ]; then
        echo -e "${RED}❌ 前端依赖安装失败${NC}"
        exit 1
    fi
    echo -e "${GREEN}✅ 前端依赖安装完成${NC}"
else
    echo -e "${GREEN}✅ 前端依赖已就绪${NC}"
fi

# 默认使用构建后的静态包进行演示，避免公网加载 /src、HMR 和数百个开发
# 模块造成 VPN 下白屏抖动。开发者仍可显式设置 FQMA_FRONTEND_SERVE_MODE=dev。
FRONTEND_SERVE_MODE="${FQMA_FRONTEND_SERVE_MODE:-preview}"
if [[ "$FRONTEND_SERVE_MODE" != "preview" && "$FRONTEND_SERVE_MODE" != "dev" ]]; then
    echo -e "${RED}❌ FQMA_FRONTEND_SERVE_MODE 只能是 preview 或 dev${NC}"
    exit 1
fi
if [ "$FRONTEND_SERVE_MODE" = "preview" ]; then
    echo "  构建生产前端..."
    cd "$FRONTEND_DIR"
    if ! npm run build; then
        echo -e "${RED}❌ 前端生产构建失败，已停止启动${NC}"
        exit 1
    fi
    echo -e "${GREEN}✅ 生产前端构建完成${NC}"
fi

echo -e "${YELLOW}[5/5] 启动服务...${NC}"

lsof -ti:9098 | xargs kill -9 2>/dev/null
lsof -ti:9097 | xargs kill -9 2>/dev/null
sleep 1

echo "  🔧 启动后端 (端口 9098)..."
cd "$BACKEND_DIR"
# Web 演示必须与消融评测使用同一隔离边界。默认值 1 会阻止数据集专用
# few-shot 在本体 OFF 时泄漏模式信息；仍允许运维人员显式设为 0 运行普通
# 生产模式，但这种模式不能作为开关消融证据。
FQMA_STRICT_SWITCH_ISOLATION="${FQMA_STRICT_SWITCH_ISOLATION:-1}" \
FQMA_ENABLE_LLM_RESULT_ANALYSIS=1 \
"$PYTHON_BIN" app.py > "$BACKEND_LOG" 2>&1 &
BACKEND_PID=$!

echo -n "  等待后端启动"
BACKEND_READY=false
for i in $(seq 1 20); do
    sleep 1
    echo -n "."
    if curl -s http://localhost:9098/api/health > /dev/null 2>&1; then
        echo ""
        echo -e "  ${GREEN}✅ 后端已就绪${NC}"
        BACKEND_READY=true
        break
    fi
    if [ $i -eq 20 ]; then
        echo ""
        echo -e "  ${RED}❌ 后端启动失败，最近错误：${NC}"
        echo "  ─────────────────────────────"
        tail -20 "$BACKEND_LOG"
        echo "  ─────────────────────────────"
        echo -e "  完整日志: ${BACKEND_LOG}"
    fi
done

if [ "$BACKEND_READY" != true ]; then
    echo -e "${RED}❌ 已停止：后端未启动成功，前端不会单独启动。${NC}"
    exit 1
fi

echo "  🎨 启动前端 (端口 9097)..."
cd "$FRONTEND_DIR"
if [ "$FRONTEND_SERVE_MODE" = "dev" ]; then
    npm run dev &
else
    npm run preview &
fi
FRONTEND_PID=$!

sleep 4
open "http://localhost:9097" 2>/dev/null || xdg-open "http://localhost:9097" 2>/dev/null

echo ""
echo -e "${BLUE}════════════════════════════════════════${NC}"
echo -e "${GREEN}  ✨ 启动完成！                         ${NC}"
echo -e "${BLUE}════════════════════════════════════════${NC}"
echo ""
echo -e "  🌐 前端地址: ${GREEN}http://localhost:9097${NC}"
echo -e "  🔧 后端地址: ${GREEN}http://localhost:9098${NC}"
echo -e "  📄 后端日志: ${BACKEND_LOG}"
echo ""
echo -e "${YELLOW}  按 Ctrl+C 停止所有服务${NC}"
echo ""

cleanup() {
    echo ""
    echo -e "${YELLOW}正在停止所有服务...${NC}"
    kill $BACKEND_PID 2>/dev/null
    kill $FRONTEND_PID 2>/dev/null
    lsof -ti:9098 | xargs kill -9 2>/dev/null
    lsof -ti:9097 | xargs kill -9 2>/dev/null
    echo -e "${GREEN}✅ 已停止${NC}"
    exit 0
}
trap cleanup SIGINT SIGTERM

# systemd 监控的是本脚本。任一子服务单独退出时，本脚本必须也非零
# 退出，否则前端存活时后端即使已崩溃，systemd 仍会误报 active。
while kill -0 "$BACKEND_PID" 2>/dev/null && kill -0 "$FRONTEND_PID" 2>/dev/null; do
    sleep 2
done

if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    echo -e "${RED}❌ 后端进程已退出，停止整组服务以便守护进程重启${NC}"
else
    echo -e "${RED}❌ 前端进程已退出，停止整组服务以便守护进程重启${NC}"
fi
kill "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null
wait "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null
exit 1
