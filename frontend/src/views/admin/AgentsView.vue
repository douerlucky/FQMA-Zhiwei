<template>
  <section class="agents-page">
    <header class="page-header">
      <div>
        <h1>智能体管理</h1>
        <p>查看四个智能体的协作拓扑；点击节点后只配置该智能体实际拥有的参数。</p>
      </div>
      <span class="status-badge"><i></i> 4 / 4 智能体已就绪</span>
    </header>

    <div class="agent-workspace">
      <main class="topology-panel">
        <div class="panel-heading">
          <div>
            <h2>联邦查询多智能体流程</h2>
          </div>
          <small>点击节点查看配置</small>
        </div>

        <div
          ref="topologyViewport"
          class="topology-viewport"
          :class="{ dragging: isDraggingTopology }"
          @pointerdown="beginTopologyDrag"
          @pointermove="dragTopology"
          @pointerup="endTopologyDrag"
          @pointercancel="endTopologyDrag"
        >
          <div class="agent-flow">
            <template v-for="(agent, index) in agents" :key="agent.id">
              <button
                type="button"
                class="agent-node"
                :class="[{ active: selectedAgent.id === agent.id }, agent.color]"
                @pointerdown.stop
                @click.stop="selectAgent(agent)"
              >
                <span>{{ String(index + 1).padStart(2, "0") }}</span>
                <strong>{{ agent.nameZh }}</strong>
                <i>{{ agent.status }}</i>
              </button>
              <div v-if="index < agents.length - 1" class="flow-arrow" aria-hidden="true">
                <span>→</span>
                <small>{{ agent.output }}</small>
              </div>
            </template>
          </div>
        </div>
        <p class="topology-hint">四个智能体位于同一流程；点击任一步骤卡片，右侧即切换到该智能体的实际配置。</p>

        <section class="selected-agent-summary">
          <h3>{{ selectedAgent.nameZh }}</h3>
          <p>{{ selectedAgent.description }}</p>
          <div>
            <small>输入：{{ selectedAgent.input }}</small>
            <small>输出：{{ selectedAgent.output }}</small>
          </div>
        </section>
      </main>

      <aside class="config-panel">
        <h2>{{ selectedAgent.nameZh }}</h2>

        <section class="global-config-card">
          <div class="config-section-heading">
            <strong>统一运行参数</strong>
          </div>

          <label>
            <span>全局推理模型</span>
            <select v-model="selectedModelKey" :disabled="isSettingsLoading || isSaving">
              <option v-for="model in modelOptions" :key="model.key" :value="model.key">
                {{ model.display_name }}
              </option>
            </select>
            <small>当前运行模型：{{ currentModelName || "加载中" }}；所有 Agent 共享。</small>
          </label>

          <label>
            <span>全局温度参数（0–2）</span>
            <div class="range-control">
              <input
                v-model.number="globalTemperature"
                type="range"
                min="0"
                max="2"
                step="0.1"
                :disabled="isSettingsLoading || isSaving"
              />
              <b>{{ Number(globalTemperature).toFixed(1) }}</b>
            </div>
          </label>
        </section>

        <section v-if="selectedAgent.id === 'adaptive'" class="agent-tuning-card adaptive-tuning-card">
          <div class="config-section-heading">
            <strong>查询路由适配专属参数</strong>
          </div>
          <label>
            <span>查询路由候选 Top-K</span>
            <div class="range-control">
              <input
                v-model.number="routingCandidateTopK"
                type="range"
                min="1"
                max="10"
                step="1"
                :disabled="isSettingsLoading || isSaving"
              />
              <b>{{ routingCandidateTopK }}</b>
            </div>
            <small>仅由查询路由适配阶段使用，限制智能化映射证实后的候选数据源数量。</small>
          </label>
        </section>

        <section v-else-if="selectedAgent.id === 'repair'" class="agent-tuning-card repair-tuning-card">
          <div class="config-section-heading">
            <strong>语义查询修复专属参数</strong>
          </div>
          <label>
            <span>最大语义修复迭代次数</span>
            <div class="range-control">
              <input
                v-model.number="maxRepairIterations"
                type="range"
                min="0"
                max="10"
                step="1"
                :disabled="isSettingsLoading || isSaving"
              />
              <b>{{ maxRepairIterations }}</b>
            </div>
            <small>仅由语义查询修复智能体的工作流循环使用；检测无冲突时不会触发修复。</small>
          </label>

          <div class="formal-rule-heading">
            <strong>R1–R6 一阶逻辑谓词</strong>
          </div>
          <p class="formal-rule-note">以下谓词与规则库保持一致，修复智能体按启用状态逐项检查查询；只有发现冲突时才进入修复循环。</p>
          <div class="formal-rule-list">
            <article v-for="rule in formalRules" :key="rule.id" class="formal-rule-card">
              <div class="formal-rule-title">
                <b>{{ rule.id }}</b>
                <strong>{{ rule.name }}</strong>
              </div>
              <code>谓词：{{ rule.predicate }}</code>
              <code>一阶逻辑：{{ rule.expression }}</code>
            </article>
          </div>
          <RouterLink class="rules-link" to="/admin/rules">维护规则库 →</RouterLink>
        </section>

        <div class="runtime-info">
          <span>当前状态</span><b>运行正常</b>
          <span>最近调用</span><b>{{ selectedAgent.lastRun }}</b>
          <span>平均耗时</span><b>{{ selectedAgent.latency }}</b>
        </div>

        <button
          type="button"
          class="save-button"
          :disabled="!selectedModelKey || isSettingsLoading || isSaving"
          @click="saveConfiguration"
        >
          {{ isSaving ? "正在保存运行配置…" : "保存运行配置" }}
        </button>
        <p v-if="configError" class="config-error">{{ configError }}</p>
        <p v-if="savedMessage" class="saved-message">{{ savedMessage }}</p>
      </aside>
    </div>
  </section>
</template>

<script setup>
import { onMounted, ref } from "vue";
import axios from "axios";
import appConfig from "../../config.js";

const agents = ref([
  {
    id: "planning",
    name: "Query Planning and Generation Agent",
    nameZh: "查询规划与生成智能体",
    description: "理解自然语言问题，拆分跨库子问题，并依据领域本体生成 SPARQL 查询计划。",
    input: "自然语言问题、本体模式",
    output: "子查询与 SPARQL",
    status: "就绪",
    lastRun: "2 分钟前",
    latency: "2.8 s",
    color: "blue",
  },
  {
    id: "repair",
    name: "Semantic Query Repair Agent",
    nameZh: "语义查询修复智能体",
    description: "依据六条形式化一阶逻辑规则检查类型、谓词、方向、连通性和变量可达性，并迭代修复。",
    input: "候选 SPARQL、本体、规则库",
    output: "语义合法 SPARQL",
    status: "就绪",
    lastRun: "2 分钟前",
    latency: "1.6 s",
    color: "purple",
  },
  {
    id: "adaptive",
    name: "Query-Adaptive Agent",
    nameZh: "查询路由适配智能体",
    description: "调度具有依赖关系的子查询，识别目标数据源，将 SPARQL 转换为 Cypher / SQL 并执行。",
    input: "修复后 SPARQL、映射文件",
    output: "分库查询结果",
    status: "就绪",
    lastRun: "2 分钟前",
    latency: "1.1 s",
    color: "orange",
  },
  {
    id: "aggregation",
    name: "Result Aggregation Agent",
    nameZh: "结果聚合智能体",
    description: "根据共享实体与字段对多库结果进行连接、去重、解释并输出统一答案。",
    input: "分库结果与查询计划",
    output: "聚合结果与解释",
    status: "就绪",
    lastRun: "1 分钟前",
    latency: "1.4 s",
    color: "teal",
  },
]);

// 这里保持与规则库中展示的六条形式化规则一致，避免配置页再次“猜”一套规则。
// 它们只在选中 SemanticQueryRepair 时出现，因为其它 Agent 不负责语义修复。
const formalRules = [
  {
    id: "R1",
    name: "变量类型一致性",
    predicate: "Type(x) ∈ C",
    expression: "∀x (x ∈ V → Type(x) ∈ C)",
  },
  {
    id: "R2",
    name: "谓词引用一致性",
    predicate: "p ∈ OP ∨ p ∈ DP",
    expression: "∀p (p ∈ P → (p ∈ OP ∨ p ∈ DP))",
  },
  {
    id: "R3",
    name: "主语与宾语引用一致性",
    predicate: "Type(x) = dom(r) ∧ Type(y) = ran(r)",
    expression: "∀x ∀r ∀y ((x, r, y) ∈ Q ∧ r ∈ OP → Type(x) = dom(r) ∧ Type(y) = ran(r))",
  },
  {
    id: "R4",
    name: "关系方向一致性",
    predicate: "R(r, r′)",
    expression: "∀x ∀y ∀r ∀r′ ((x, r, y) ∈ Q ∧ (y, r′, x) ∈ Q ∧ r ∈ OP ∧ r′ ∈ OP ∧ ¬R(r, r′) → ⊥)",
  },
  {
    id: "R5",
    name: "关系链语义完整性",
    predicate: "∃x ∃p₁ ∃p₂ (s, p₁, x, p₂, o)",
    expression: "∀s, o, p ((s, p, o) ∈ Q ∧ p ∈ OP ∧ ¬(s, p, o) ∧ ∃x ∃p₁ ∃p₂ (s, p₁, x, p₂, o) → ⊥)",
  },
  {
    id: "R6",
    name: "跨子查询依赖一致性",
    predicate: "Typeᵢ(v) = Typeⱼ(v)",
    expression: "∀i, j, v (D(Qᵢ, Qⱼ) = true ∧ v ∈ Vars(Qᵢ) ∩ Vars(Qⱼ) ∧ Typeᵢ(v) ≠ Typeⱼ(v) → ⊥)",
  },
];

const selectedAgent = ref(agents.value[0]);
const modelOptions = ref([]);
const selectedModelKey = ref("");
const currentModelName = ref("");
const globalTemperature = ref(0);
const routingCandidateTopK = ref(3);
const maxRepairIterations = ref(2);
const isSettingsLoading = ref(true);
const isSaving = ref(false);
const configError = ref("");
const savedMessage = ref("");
const topologyViewport = ref(null);
const isDraggingTopology = ref(false);
const topologyDrag = { startX: 0, startScrollLeft: 0, moved: false };

function beginTopologyDrag(event) {
  // 卡片本身始终优先响应点击；仅从流程空白区域开始拖动。
  if (event.pointerType === "mouse" && event.button !== 0) return;
  if (event.target?.closest?.(".agent-node")) return;
  topologyDrag.startX = event.clientX;
  topologyDrag.startScrollLeft = topologyViewport.value?.scrollLeft || 0;
  topologyDrag.moved = false;
  isDraggingTopology.value = true;
  topologyViewport.value?.setPointerCapture?.(event.pointerId);
}

function dragTopology(event) {
  if (!isDraggingTopology.value || !topologyViewport.value) return;
  const distance = event.clientX - topologyDrag.startX;
  if (Math.abs(distance) > 4) topologyDrag.moved = true;
  topologyViewport.value.scrollLeft = topologyDrag.startScrollLeft - distance;
}

function endTopologyDrag(event) {
  if (!isDraggingTopology.value) return;
  topologyViewport.value?.releasePointerCapture?.(event.pointerId);
  isDraggingTopology.value = false;
}

function selectAgent(agent) {
  selectedAgent.value = agent;
}

function applyRuntimeSettings(payload) {
  modelOptions.value = payload.models || [];
  selectedModelKey.value = payload.current_model_key || "";
  currentModelName.value = payload.current_model || "";
  globalTemperature.value = Number(payload.temperature ?? 0);
  routingCandidateTopK.value = Number(payload.routing_candidate_top_k ?? 3);
  maxRepairIterations.value = Number(payload.max_repair_iterations ?? 2);
}

async function loadRuntimeSettings() {
  isSettingsLoading.value = true;
  configError.value = "";
  try {
    const { data } = await axios.get(`${appConfig.API_BASE_URL}/admin/runtime/settings`);
    applyRuntimeSettings(data);
  } catch (error) {
    configError.value = error.response?.data?.error || "读取全局运行配置失败";
  } finally {
    isSettingsLoading.value = false;
  }
}

async function saveConfiguration() {
  if (!selectedModelKey.value || isSaving.value) return;
  isSaving.value = true;
  configError.value = "";
  try {
    const { data } = await axios.put(`${appConfig.API_BASE_URL}/admin/runtime/settings`, {
      model: selectedModelKey.value,
      temperature: globalTemperature.value,
      routing_candidate_top_k: routingCandidateTopK.value,
      max_repair_iterations: maxRepairIterations.value,
    });
    applyRuntimeSettings(data);
    savedMessage.value = "全局运行配置已保存，下一次查询生效。";
  } catch (error) {
    configError.value = error.response?.data?.error || "保存全局运行配置失败";
  } finally {
    isSaving.value = false;
  }
  window.setTimeout(() => {
    savedMessage.value = "";
  }, 2400);
}

onMounted(loadRuntimeSettings);
</script>

<style scoped>
.agents-page { padding: 28px 34px 44px; }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 28px; max-width: 1600px; }
.eyebrow { margin: 0; color: #4c7de5; font-size: 11px; font-weight: 800; letter-spacing: .14em; }
.page-header h1 { margin: 4px 0 7px; font-size: 42px; line-height: 1.15; }
.page-header p:not(.eyebrow) { margin: 0; color: var(--muted); font-size: 15px; line-height: 1.6; }
.status-badge { display: flex; align-items: center; gap: 8px; padding: 10px 14px; color: #35745a; border: 1px solid #b7ddcd; border-radius: 99px; background: #eefaf5; font-size: 13px; font-weight: 800; }
.status-badge i { width: 10px; height: 10px; background: #35ad77; border-radius: 50%; box-shadow: 0 0 0 5px rgba(53,173,119,.12); }
.agent-workspace { display: grid; grid-template-columns: minmax(0, 1fr) minmax(330px, 370px); gap: 18px; max-width: 1600px; margin-top: 20px; }
.topology-panel, .config-panel { border: 1px solid var(--line); border-radius: 20px; background: var(--surface-solid); box-shadow: var(--shadow-soft); }
.topology-panel { padding: 22px; overflow: hidden; }
.panel-heading { display: flex; align-items: flex-start; justify-content: space-between; }
.panel-heading span { color: #4f7ce0; font-size: 10px; font-weight: 800; letter-spacing: .1em; }
.panel-heading h2 { margin: 4px 0; font-size: 22px; }
.panel-heading small { color: var(--muted); font-size: 12px; font-weight: 700; }
.topology-viewport { width: 100%; margin-top: 14px; overflow-x: auto; overflow-y: hidden; cursor: default; scrollbar-color: #8ba8e4 transparent; touch-action: pan-y; }
.topology-viewport.dragging { cursor: grabbing; user-select: none; }
.topology-viewport::-webkit-scrollbar { height: 8px; }.topology-viewport::-webkit-scrollbar-thumb { background: #9bb4e7; border-radius: 99px; }
.agent-flow { display: flex; align-items: stretch; width: 100%; min-width: 0; margin: 6px 0 12px; padding: 0 2px; }
.topology-hint { margin: 0 0 14px; color: var(--muted); font-size: 12px; line-height: 1.55; }
.agent-node { display: grid; flex: 1 1 0; min-width: 0; min-height: 142px; place-items: center; padding: 14px 8px; text-align: center; color: var(--text); border: 2px solid #bdd0f5; border-radius: 15px; background: #f4f7ff; cursor: pointer; transition: transform .2s, box-shadow .2s; }
.agent-node:hover, .agent-node.active { transform: translateY(-2px); box-shadow: 0 9px 20px rgba(62,92,145,.15); }
.agent-node > span { display: grid; width: 34px; height: 34px; place-items: center; color: #fff; background: #3d7dff; border-radius: 9px; font-size: 12px; font-weight: 900; }
.agent-node strong { margin-top: 8px; font-size: 16px; line-height: 1.4; overflow-wrap: anywhere; }
.agent-node small { margin-top: 4px; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.agent-node i { margin-top: 7px; color: #2b9a68; font-size: 11px; font-style: normal; font-weight: 900; }
.agent-node.purple { border-color: #cbb8db; background: #fbf7fd; }
.agent-node.purple > span { background: #8a63a7; }
.agent-node.orange { border-color: #f1cb8d; background: #fffaf1; }
.agent-node.orange > span { background: #d69018; }
.agent-node.green { border-color: #acd6bb; background: #f4fbf6; }
.agent-node.green > span { background: #4a9a69; }
.agent-node.teal { border-color: #a7d8d6; background: #f1fbfb; }
.agent-node.teal > span { background: #319895; }
.flow-arrow { display: grid; flex: 0 1 42px; min-width: 28px; place-items: center; color: #7895c9; pointer-events: none; }
.flow-arrow span { font-size: 24px; }
.flow-arrow small { width: 54px; margin-top: 2px; text-align: center; font-size: 9px; line-height: 1.3; overflow-wrap: anywhere; }
.selected-agent-summary { padding: 16px 18px; border: 1px solid var(--line); border-radius: 14px; background: var(--surface); }
.selected-agent-summary > span { color: #4f7ce0; font-size: 10px; font-weight: 800; }
.selected-agent-summary h3 { margin: 2px 0 6px; font-size: 19px; }
.selected-agent-summary p { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; }
.selected-agent-summary div { display: flex; flex-wrap: wrap; gap: 7px; margin-top: 10px; }
.selected-agent-summary small { padding: 6px 9px; color: #52647f; background: #edf2fa; border-radius: 8px; font-size: 11px; }
.config-panel { padding: 20px; }
.config-panel h2 { margin: 2px 0 14px; font-size: 20px; line-height: 1.35; }
.global-config-card { display: grid; gap: 12px; padding: 15px; border: 1px solid var(--line); border-radius: 14px; background: var(--surface); }
.config-section-heading { display: grid; gap: 4px; }
.config-section-heading span { color: #4c7de5; font-size: 9px; font-weight: 900; letter-spacing: .1em; }
.config-section-heading strong { font-size: 15px; }
.global-config-card > label { display: grid; gap: 7px; }
.config-panel label > span { color: var(--muted); font-size: 14px; font-weight: 800; }
select { width: 100%; padding: 12px 14px; color: var(--text); border: 1px solid var(--line); border-radius: 11px; background: var(--surface); font-size: 15px; }
.global-config-card small { color: var(--muted); font-size: 13px; line-height: 1.55; }
select:disabled { cursor: wait; opacity: .65; }
.range-control { display: grid; grid-template-columns: 1fr 36px; align-items: center; gap: 12px; }
.range-control input { width: 100%; accent-color: #3d7dff; }
.range-control b { display: grid; height: 36px; place-items: center; color: #3d7dff; background: #eaf1ff; border-radius: 9px; font-size: 14px; }
.agent-tuning-card { display: grid; gap: 11px; margin-top: 12px; padding: 15px; border: 1px solid var(--line); border-radius: 14px; background: var(--surface); }
.agent-tuning-card > label { display: grid; gap: 7px; }
.agent-tuning-card small { color: var(--muted); font-size: 13px; line-height: 1.55; }
.adaptive-tuning-card { border-color: #f1d29d; background: #fffaf2; }
.repair-tuning-card { border-color: #d5c2e3; background: #fcf9fe; }
.formal-rule-heading { display: grid; gap: 4px; padding-top: 5px; border-top: 1px solid #eadff1; }
.formal-rule-heading span { color: #8a63a7; font-size: 9px; font-weight: 900; letter-spacing: .1em; }
.formal-rule-heading strong { font-size: 15px; }
.formal-rule-note { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; }
.formal-rule-list { display: grid; gap: 9px; max-height: 380px; overflow-y: auto; padding-right: 3px; scrollbar-color: #c9b5d8 transparent; }
.formal-rule-card { display: grid; gap: 7px; padding: 11px 12px; border: 1px solid #eadff1; border-radius: 10px; background: rgba(255,255,255,.72); }
.formal-rule-title { display: flex; align-items: center; gap: 7px; }
.formal-rule-title b { display: grid; width: 30px; height: 26px; place-items: center; color: #fff; border-radius: 7px; background: #8a63a7; font-size: 11px; }
.formal-rule-title strong { font-size: 14px; }
.formal-rule-card code { display: block; overflow-wrap: anywhere; color: #4f4261; font-family: "SFMono-Regular", Consolas, monospace; font-size: 13px; line-height: 1.55; white-space: normal; }
.rules-link { color: #75519a; font-size: 13px; font-weight: 800; text-decoration: none; }
.runtime-info { display: grid; grid-template-columns: 1fr auto; gap: 7px 12px; margin: 14px 0; padding: 13px 15px; border: 1px solid var(--line); border-radius: 12px; }
.runtime-info span { color: var(--muted); font-size: 14px; }
.runtime-info b { font-size: 14px; }
.save-button { width: 100%; min-height: 48px; color: #fff; border: 0; border-radius: 12px; background: #3d7dff; font-size: 16px; font-weight: 800; cursor: pointer; }
.save-button:disabled { cursor: not-allowed; opacity: .58; }
.saved-message { margin: 10px 0 0; color: #319468; text-align: center; font-size: 13px; }
.config-error { margin: 10px 0 0; color: #bf4d5b; text-align: center; font-size: 13px; line-height: 1.5; }
@media (max-width: 1400px) { .agent-workspace { grid-template-columns: 1fr; } }
@media (max-width: 760px) {
  .agent-flow { width: max-content; min-width: 680px; }
  .topology-viewport { cursor: grab; }
  .topology-hint::after { content: " 小屏可左右拖动查看。"; }
}
@media (max-width: 600px) { .agents-page { padding: 20px; } .page-header { display: grid; } }
</style>
