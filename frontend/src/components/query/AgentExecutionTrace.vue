<template>
  <section class="execution-trace" :class="{ 'is-running': running }">
    <button
      class="trace-summary"
      type="button"
      :aria-expanded="String(!collapsed)"
      @click="toggleTrace"
    >
      <span class="summary-leading">
        <span class="summary-orbit" aria-hidden="true">
          <i></i><i></i><i></i>
        </span>
        <span class="summary-copy">
          <strong>{{ summaryTitle }}</strong>
          <small>{{ summaryDetail }}</small>
        </span>
      </span>
      <span class="summary-action">
        {{ collapsed ? "展开执行过程" : "收起执行过程" }}
        <svg viewBox="0 0 20 20" aria-hidden="true">
          <path d="m5.5 7.5 4.5 4.5 4.5-4.5" />
        </svg>
      </span>
    </button>

    <div class="trace-collapse" :class="{ collapsed }">
      <div class="trace-collapse-inner">
        <div class="trace-content">
          <section v-if="running && !visibleRuns.length" class="preparing-state">
            <span class="preparing-spinner"></span>
            <div>
              <strong>正在准备查询环境</strong>
              <small>初始化本体、语义映射与数据源连接</small>
            </div>
          </section>

          <div class="trace-groups">
            <section
              v-for="group in traceGroups"
              :key="group.key"
              :class="{ 'trace-step': group.step }"
              :data-trace-step="group.step?.id"
              :data-result-count="group.step?.resultCount ?? undefined"
            >
              <button
                v-if="group.step"
                type="button"
                class="trace-step-toggle"
                :aria-expanded="isGroupOpen(group)"
                @click="toggleGroup(group)"
              >
                <span class="trace-step-id">Q{{ group.step.id }}</span>
                <span class="trace-step-copy">
                  <strong>{{ group.step.naturalQuestion || '子查询 ' + group.step.id }}</strong>
                  <small v-if="stepContext(group.step)">{{ stepContext(group.step) }}</small>
                </span>
                <span class="trace-step-state">
                  {{ stepStatus(group) }}<template v-if="group.step.resultCount !== null"> · {{ group.step.resultCount }} 行</template>
                </span>
                <svg class="agent-chevron" viewBox="0 0 20 20" aria-hidden="true"><path d="m5.5 7.5 4.5 4.5 4.5-4.5" /></svg>
              </button>
              <div v-if="!group.step || isGroupOpen(group)" :class="{ 'trace-step-body': group.step }">
                <div
                  v-for="run in group.runs"
                  :key="run.key"
                  class="agent-run"
                  :class="{ current: run.isCurrent }"
                  :data-current-agent="run.isCurrent ? 'true' : null"
                >
                  <article
                    class="agent-panel"
                    :class="[
                      `status-${runStatus(run)}`,
                      { expanded: isRunOpen(run) },
                    ]"
                    :style="agentStyle(run.meta)"
                  >
                    <button
                      class="agent-panel-head"
                      type="button"
                      :aria-expanded="String(isRunOpen(run))"
                      @click="toggleRun(run)"
                    >
                      <span class="agent-identity">
                        <span class="agent-icon" aria-hidden="true">
                          <svg v-if="run.agent === 'planning'" viewBox="0 0 24 24">
                            <circle cx="6" cy="6" r="2.25" />
                            <circle cx="18" cy="7" r="2.25" />
                            <circle cx="12" cy="18" r="2.25" />
                            <path d="m8 7 8 0M7.4 8l3.4 7.8M16.8 9l-3.4 6.8" />
                          </svg>
                          <svg v-else-if="run.agent === 'repair'" viewBox="0 0 24 24">
                            <path d="M12 3 19 6v5c0 4.7-2.8 8-7 10-4.2-2-7-5.3-7-10V6l7-3Z" />
                            <path d="m8.5 12 2.2 2.2 4.8-5" />
                          </svg>
                          <svg v-else-if="run.agent === 'adaptive'" viewBox="0 0 24 24">
                            <path d="M4 7h5c4.5 0 4.5 10 9 10h2" />
                            <path d="m17 14 3 3-3 3M4 17h5c1.7 0 2.8-1.4 3.8-3M15 7h5M17 4l3 3-3 3" />
                          </svg>
                          <svg v-else viewBox="0 0 24 24">
                            <path d="m12 3 8 4-8 4-8-4 8-4Z" />
                            <path d="m4 12 8 4 8-4M4 17l8 4 8-4" />
                          </svg>
                        </span>
                        <span class="agent-name">
                          <strong>{{ run.meta.name }}</strong>
                        </span>
                      </span>

                      <span class="agent-head-meta">
                        <span class="agent-summary">{{ runSummary(run) }}</span>
                        <span class="agent-state">
                          <i></i>{{ runStatusLabel(run) }}
                        </span>
                        <svg class="agent-chevron" viewBox="0 0 20 20" aria-hidden="true">
                          <path d="m5.5 7.5 4.5 4.5 4.5-4.5" />
                        </svg>
                      </span>
                    </button>

                    <div
                      class="agent-panel-collapse"
                      :class="{ collapsed: !isRunOpen(run) }"
                    >
                      <div class="agent-panel-collapse-inner">
                        <div class="agent-panel-body">
                          <template v-if="run.agent === 'planning'">
                            <section v-if="run.index === 0" class="operation-block operation-overview">
                              <div class="operation-label">
                                <span>01</span>
                                <div>
                                  <strong>任务分解与意图识别</strong>
                                  <small>
                                    {{
                                      emptyPlanningFailure
                                        ? emptyPlanningFailure.overview
                                        : model.totalSubqueries
                                        ? `分解为 ${model.totalSubqueries} 个具有依赖关系的子问题`
                                        : "正在理解复杂问题并规划查询链"
                                    }}
                                  </small>
                                </div>
                              </div>

                              <div v-if="question" class="root-question">
                                <span>原始复杂问题</span>
                                <p>{{ question }}</p>
                              </div>

                              <div v-if="dependencyEdges.length" class="dependency-flow">
                                <strong>子任务依赖</strong>
                                <span
                                  v-for="edge in dependencyEdges"
                                  :key="`${edge.from}-${edge.to}`"
                                >
                                  Q{{ edge.from }}
                                  <svg viewBox="0 0 28 12" aria-hidden="true">
                                    <path d="M1 6h24M20 1l5 5-5 5" />
                                  </svg>
                                  Q{{ edge.to }}
                                </span>
                              </div>

                              <div v-if="displaySubqueries.length" class="subquery-grid">
                                <article
                                  v-for="subquery in displaySubqueries"
                                  :key="`plan-${subquery.id}`"
                                  class="subquery-card"
                                >
                                  <div>
                                    <b>Q{{ subquery.id }}</b>
                                    <span v-if="subquery.dependencies.length">
                                      依赖 Q{{ subquery.dependencies.join("、Q") }}
                                    </span>
                                    <span v-else>无前置依赖</span>
                                  </div>
                                  <p>{{ subquery.displayQuestion }}</p>
                                </article>
                              </div>
                              <p v-else class="empty-operation">
                                {{ emptyPlanningFailure?.empty || "等待任务分解结果…" }}
                              </p>
                            </section>

                            <section
                              v-for="subquery in planningSubqueriesForRun(run)"
                              :key="`sparql-${subquery.id}`"
                              class="operation-block"
                            >
                              <div class="operation-title-row">
                                <div>
                                  <span class="operation-index">Q{{ subquery.id }}</span>
                                  <strong>生成的 SPARQL 查询</strong>
                                </div>
                                <span class="success-chip">已生成</span>
                              </div>
                              <pre class="query-code"><code>{{ subquery.sparql }}</code></pre>
                            </section>
                            <p
                              v-if="run.subquery && !planningSubqueriesForRun(run).length"
                              class="empty-operation"
                            >
                              正在为 Q{{ run.subquery }} 生成 SPARQL 查询…
                            </p>
                          </template>

                          <template v-else-if="run.agent === 'repair'">
                            <section
                              v-for="subquery in repairSubqueriesForRun(run)"
                              :key="`repair-${subquery.id}`"
                              class="operation-block"
                            >
                              <div class="operation-title-row">
                                <div>
                                  <span class="operation-index">Q{{ subquery.id }}</span>
                                  <strong>依据一阶逻辑规则检查语义与语法</strong>
                                </div>
                                <span
                                  class="status-chip"
                                  :class="`is-${subquery.validationStatus}`"
                                >
                                  {{ validationLabel(subquery) }}
                                </span>
                              </div>
                              <p class="operation-description">
                                {{ subquery.validationSummary || "正在执行一阶逻辑规则检查…" }}
                              </p>

                              <div
                                v-if="subquery.repairStatus !== 'none'"
                                class="repair-result"
                              >
                                <div class="repair-title">
                                  <strong>
                                    {{
                                      subquery.repairStatus === "running"
                                        ? `检测到下列冲突，正在第 ${subquery.repairAttempts || 1} 次修复`
                                        : subquery.repairStatus === "unrecorded"
                                          ? "执行前查询发生过改写"
                                          : `第 ${subquery.repairAttempts || 1} 次修复完成`
                                    }}
                                  </strong>
                                  <small>
                                    {{
                                      subquery.repairStatus === "running"
                                        ? "正在依据一阶逻辑规则生成修复候选"
                                        : subquery.repairStatus === "unrecorded"
                                          ? "旧历史无法确认冲突或修复轮次"
                                          : "已通过一阶逻辑规则复检"
                                    }}
                                  </small>
                                </div>
                                <div v-if="subquery.repairIssues.length" class="repair-evidence">
                                  <span>检测到的冲突</span>
                                  <ul>
                                    <li v-for="issue in subquery.repairIssues" :key="issue">
                                      {{ formatRepairIssue(issue) }}
                                    </li>
                                  </ul>
                                </div>
                                <div
                                  v-if="subquery.repairIssues.length || subquery.repairAction"
                                  class="repair-action"
                                >
                                  <span>{{ subquery.repairStatus === "unrecorded" ? "改写说明" : "修复动作" }}</span>
                                  <p>{{ repairActionSummary(subquery) }}</p>
                                </div>
                                <div
                                  v-if="subquery.repairedSparql"
                                  class="repair-query-comparison"
                                >
                                  <div>
                                    <span>{{ subquery.repairStatus === "unrecorded" ? "初始 SPARQL" : "修复前 SPARQL" }}</span>
                                    <pre class="query-code"><code>{{ subquery.sparql }}</code></pre>
                                  </div>
                                  <div>
                                    <span>{{ subquery.repairStatus === "unrecorded" ? "最终语义查询（SPARQL）" : "修复后 SPARQL" }}</span>
                                    <pre class="query-code"><code>{{ subquery.repairedSparql }}</code></pre>
                                  </div>
                                </div>
                              </div>
                            </section>
                          </template>

                          <template v-else-if="run.agent === 'adaptive'">
                            <section
                              v-for="subquery in adaptiveSubqueriesForRun(run)"
                              :key="`route-${subquery.id}`"
                              class="operation-block"
                            >
                              <div class="operation-title-row">
                                <div>
                                  <span class="operation-index">Q{{ subquery.id }}</span>
                                  <strong>子查询调度、路由、转换与执行</strong>
                                </div>
                                <span class="database-chip">{{ subquery.database || "路由中" }}</span>
                              </div>
                              <div v-if="subquery.native.text && !subquery.routeFailure" class="converted-query" data-native-query>
                                <span>{{ subquery.native.label }} · {{ subquery.native.note }}</span>
                                <pre class="query-code"><code>{{ queryText(subquery) }}</code></pre>
                                <button
                                  v-if="hasLongQuery(subquery)"
                                  class="query-expand-button"
                                  type="button"
                                  :aria-expanded="String(Boolean(expandedQueries[subquery.id]))"
                                  @click="toggleQuery(subquery.id)"
                                >
                                  {{ expandedQueries[subquery.id] ? "收起完整语句" : `展开完整 ${subquery.native.label}` }}
                                  <svg viewBox="0 0 20 20" aria-hidden="true">
                                    <path d="m5.5 7.5 4.5 4.5 4.5-4.5" />
                                  </svg>
                                </button>
                              </div>
                              <div v-else-if="subquery.routeFailure" class="route-failure-card">
                                <strong>{{ routeFailureTitle(subquery.routeFailure) }}</strong>
                                <p>{{ routeFailureDescription(subquery.routeFailure) }}</p>
                                <code>{{ subquery.routeFailure.code }}</code>
                              </div>
                              <p v-else class="operation-description">
                                {{ running && run.isCurrent && subquery.executionStatus !== "done"
                                  ? (subquery.database ? "正在等待数据库查询语句…" : "正在选择目标数据库…")
                                  : subquery.native.note }}
                              </p>

                              <div
                                v-if="['running', 'done', 'blocked'].includes(subquery.executionStatus)"
                                class="execution-summary"
                              >
                                <span :class="{ running: subquery.executionStatus === 'running' }">
                                  <i></i>{{ executionLabel(subquery) }}
                                </span>
                                <strong v-if="subquery.resultCount !== null">
                                  {{ subquery.resultCount }} <small>条记录</small>
                                </strong>
                                <button
                                  v-if="subquery.rows.length"
                                  type="button"
                                  :aria-expanded="String(Boolean(expandedResults[subquery.id]))"
                                  @click="toggleResult(subquery.id)"
                                >
                                  {{ expandedResults[subquery.id] ? "收起具体值" : "查看具体值" }}
                                  <svg viewBox="0 0 20 20" aria-hidden="true">
                                    <path d="m5.5 7.5 4.5 4.5 4.5-4.5" />
                                  </svg>
                                </button>
                              </div>

                              <div
                                v-if="isRunOpen(run) && expandedResults[subquery.id] && subquery.rows.length"
                                class="trace-result-table"
                              >
                                <ResultDataTable
                                  :columns="resultColumns(subquery)"
                                  :rows="subquery.rows"
                                  :label="'Q' + subquery.id + ' 查询返回'"
                                />
                              </div>
                            </section>
                          </template>

                          <template v-else>
                            <section class="aggregation-card">
                              <span class="aggregation-icon" aria-hidden="true">Σ</span>
                              <div>
                                <strong>{{ aggregationTitle }}</strong>
                                <p>{{ aggregationDescription }}</p>
                              </div>
                              <span
                                class="status-chip"
                                :class="model.aggregationWarnings.length ? 'is-failed' : `is-${model.aggregationStatus}`"
                              >
                                {{ aggregationStatusLabel }}
                              </span>
                            </section>
                          </template>
                        </div>
                      </div>
                    </div>
                  </article>

                </div>
                <p v-if="!group.runs.length" class="empty-operation">
                  {{ running ? "等待执行" : "未记录执行阶段" }}
                </p>
              </div>
            </section>
          </div>

          <p class="audit-note">
            此处仅展示面向用户的阶段摘要；完整执行日志保留在管理员日志审计中。
          </p>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, reactive, ref, watch } from "vue";
import ResultDataTable from "./ResultDataTable.vue";
import { nativeQueryPresentation } from "../../utils/nativeQueryPresentation.js";
import { getEmptyPlanningFailureCopy } from "../../utils/executionTracePresentation.js";
import {
  hasCanonicalExecutionTrace,
  resolveThinkingTrace,
  inferHistoricalRewrite,
} from "../../utils/queryHistoryTrace.js";

const props = defineProps({
  steps: {
    type: Array,
    default: () => [],
  },
  result: {
    type: [Object, String],
    default: null,
  },
  question: {
    type: String,
    default: "",
  },
  collapsed: {
    type: Boolean,
    default: false,
  },
  running: {
    type: Boolean,
    default: false,
  },
  error: {
    type: String,
    default: "",
  },
});

const emit = defineEmits(["update:collapsed", "activity", "manual-interaction"]);

const agents = [
  {
    id: "planning",
    mark: "P",
    shortName: "规划生成",
    name: "查询规划与生成智能体",
    color: "#3d7dff",
    soft: "#edf4ff",
  },
  {
    id: "repair",
    mark: "R",
    shortName: "语义修复",
    name: "语义查询修复智能体",
    color: "#8a63a7",
    soft: "#f8f1fc",
  },
  {
    id: "adaptive",
    mark: "A",
    shortName: "路由适配",
    name: "查询路由适配智能体",
    color: "#d98a18",
    soft: "#fff7e8",
  },
  {
    id: "aggregation",
    mark: "G",
    shortName: "结果聚合",
    name: "结果聚合智能体",
    color: "#278f91",
    soft: "#edfafa",
  },
];

const agentById = Object.fromEntries(agents.map((agent) => [agent.id, agent]));
// 每一次智能体接管工作流都是独立运行实例；同一智能体处理 Q1、Q2、Q3 时
// 会在纵向链中重复出现，不再把多个子查询合并到一个固定卡片。
const openRuns = reactive({});
const openSteps = reactive({});
const expandedResults = reactive({});
const expandedQueries = reactive({});
// 用户正在查看某个节点时，不能被后续流式事件强制切走或收起。
// 该状态只在当前执行轨迹组件内生效；发起新查询会自然创建新的组件实例。
const hasManualRunControl = ref(false);

function createSubquery(id) {
  return {
    id,
    // question 是后端用于查询生成的形式计划；naturalQuestion 才是用户页文案。
    // 两者必须隔离，避免 QName、物理源和输出类等内部契约泄漏到展示层。
    question: "",
    naturalQuestion: "",
    dependencies: [],
    sparql: "",
    validationStatus: "pending",
    validationSummary: "",
    repairStatus: "none",
    repairAttempts: 0,
    repairIssues: [],
    repairAction: "",
    repairedSparql: "",
    database: "",
    adapter: "",
    convertedQuery: "",
    finalSparql: "",
    columns: [],
    nativeRecord: null,
    routedSource: "",
    executionStatus: "pending",
    routeFailure: null,
    resultCount: null,
    rows: [],
  };
}

function normalizeCode(value) {
  return String(value || "")
    .replace(/^```(?:sparql|sql|cypher)?\s*/i, "")
    .replace(/```\s*$/i, "")
    .trim();
}

function normalizeNaturalQuestion(value) {
  return typeof value === "string" ? value.replace(/\s+/g, " ").trim() : "";
}

function readNaturalQuestion(payload) {
  if (!payload || typeof payload !== "object") return "";

  // 只接受后端明确标记为展示/自然语言的字段。不回退到 question，
  // 因为 question 是规划器的形式契约，不保证适合直接呈现给用户。
  for (const candidate of [
    payload.display_question,
    payload.natural_question,
    payload.displayQuestion,
    payload.naturalQuestion,
  ]) {
    const normalized = normalizeNaturalQuestion(candidate);
    if (normalized) return normalized;
  }
  return "";
}

function formatRepairIssue(issue) {
  return String(issue || "")
    .replace(/^❌\s*/, "")
    .replace(/\bRule\s*\d+(?:\s*(?:--|–|—|-|至|到)\s*\d+)?\b/gi, "一阶逻辑规则")
    .replace(/\bRules?\b/gi, "一阶逻辑规则")
    .replace(/\s+/g, " ")
    .trim();
}

function extractRepairIssues(text) {
  const match = String(text || "").match(
    /【语义修复｜(?:检测|规则详情)】\s*([\s\S]*?)(?=\n?【语义修复｜|\n?检查结果:|$)/,
  );
  if (!match?.[1]) return [];

  const detail = match[1].trim();
  const issues = detail
    .split(/\r?\n|；(?=\s*❌)/)
    .map((line) => line.trim())
    .filter((line) => line && (line.startsWith("❌") || /错误|冲突|不匹配|未绑定|未声明|缺失|失败/.test(line)));

  return issues.length ? issues : [detail];
}

function repairActionSummary(subquery) {
  if (subquery.repairAction) return formatRepairIssue(subquery.repairAction);

  const issues = subquery.repairIssues.join(" ");
  if (/依赖占位符|上游依赖|SUBQUERY/i.test(issues)) {
    return "移除或改正未声明上游子查询的占位符过滤，并保持已声明的依赖约束。";
  }
  if (/对象属性方向|方向错误/.test(issues)) {
    return "按本体定义的对象属性方向重写关系三元组。";
  }
  if (/domain|range|定义域|值域|变量类型冲突/.test(issues)) {
    return "调整变量类型与属性端点，使其符合本体的定义域和值域约束。";
  }
  if (/命名空间|未知.*(?:类|属性|谓词)|本体.*(?:类|属性)/.test(issues)) {
    return "替换为本体中已定义的类、属性或命名空间。";
  }
  if (/关系桥接/.test(issues)) {
    return "用本体支持的中间类与对象属性链补齐语义桥接。";
  }
  if (/未声明数值筛选/.test(issues)) {
    return "移除问题中未给出的数值阈值，保留明确提出的筛选条件。";
  }
  if (/SELECT 未绑定变量/.test(issues)) {
    return "为返回变量补充有效的 WHERE 图模式绑定。";
  }
  if (/中间投影冗余|中间投影越界|依赖身份投影缺失/.test(issues)) {
    return "收敛中间结果的投影字段，使其与下游依赖契约一致。";
  }
  if (/跨子查询类型不一致/.test(issues)) {
    return "对齐上游投影字段与下游 FILTER 变量的本体类型。";
  }
  if (/语法|括号|WHERE/.test(issues)) {
    return "修正 SPARQL 语法结构后重新进行一阶逻辑规则复检。";
  }
  return "依据检测到的本体语义冲突重写 SPARQL，并重新进行复检。";
}

function buildTraceModel(steps, result) {
  const subqueryMap = new Map();
  const seenAgents = new Set();
  const sequence = [];
  let totalSubqueries = 0;
  let currentSubquery = null;
  let aggregationStatus = "pending";

  const ensureSubquery = (id) => {
    const numericId = Number(id);
    if (!subqueryMap.has(numericId)) {
      subqueryMap.set(numericId, createSubquery(numericId));
    }
    totalSubqueries = Math.max(totalSubqueries, numericId);
    return subqueryMap.get(numericId);
  };

  const touchAgent = (agent, subquery = currentSubquery) => {
    seenAgents.add(agent);
    const previous = sequence[sequence.length - 1];
    if (previous?.agent === agent && !previous.subquery && subquery) {
      previous.subquery = subquery;
    } else if (!previous || previous.agent !== agent || previous.subquery !== subquery) {
      sequence.push({ agent, subquery: subquery || null });
    }
  };

  for (const step of resolveThinkingTrace(result, steps)) {
    const text = String(step?.content ?? step ?? "").trim();
    if (!text) continue;

    const structuredSubqueryId = Number(
      step?.subquery_id ?? step?.subqueryId ?? step?.subquery?.id,
    );
    const structuredNaturalQuestion = readNaturalQuestion(
      step?.subquery && typeof step.subquery === "object" ? step.subquery : step,
    );
    if (Number.isInteger(structuredSubqueryId) && structuredSubqueryId > 0) {
      const item = ensureSubquery(structuredSubqueryId);
      if (structuredNaturalQuestion) item.naturalQuestion = structuredNaturalQuestion;
    }

    const plannedCount = text.match(/分解得到\s*(\d+)\s*个子查询/);
    if (text.includes("正在分解问题") || plannedCount) {
      touchAgent("planning", null);
      if (plannedCount) totalSubqueries = Number(plannedCount[1]);
    }

    const decompositionPattern =
      /(?:^|\s)(\d+)\.\s*\[依赖:\s*([^\]]+)\]\s*([\s\S]*?)(?=\s+\d+\.\s*\[依赖:|$)/g;
    const isNaturalPlanTrace = text.includes("【查询规划｜自然语言子问题】");
    let decompositionMatch;
    while ((decompositionMatch = decompositionPattern.exec(text))) {
      touchAgent("planning", null);
      const item = ensureSubquery(decompositionMatch[1]);
      item.dependencies = /^(?:无|none)$/i.test(decompositionMatch[2].trim())
        ? []
        : (decompositionMatch[2].match(/\d+/g) || []).map(Number);
      if (isNaturalPlanTrace) {
        item.naturalQuestion = normalizeNaturalQuestion(decompositionMatch[3]);
      } else {
        item.question = decompositionMatch[3].trim();
      }
    }

    const processing = text.match(/正在处理第\s*(\d+)\s*个子查询/);
    if (processing) {
      currentSubquery = Number(processing[1]);
      ensureSubquery(currentSubquery);
      touchAgent("planning", currentSubquery);
    }

    const generating = text.match(/正在生成第\s*(\d+)\s*个\s*SPARQL/);
    if (generating) {
      currentSubquery = Number(generating[1]);
      ensureSubquery(currentSubquery);
      touchAgent("planning", currentSubquery);
    }

    const subquestion = text.match(/(?:^|\n)📝\s*子问题:\s*([\s\S]+)/);
    if (subquestion && currentSubquery) {
      ensureSubquery(currentSubquery).question ||= subquestion[1].trim();
    }

    const completeSparql = text.match(/📄\s*完整SPARQL:\s*([\s\S]+)/);
    if (completeSparql && currentSubquery) {
      touchAgent("planning", currentSubquery);
      ensureSubquery(currentSubquery).sparql = normalizeCode(completeSparql[1]);
    }

    const evaluating = text.match(/第\s*(\d+)\s*个子查询正在评估/);
    if (evaluating) {
      currentSubquery = Number(evaluating[1]);
      const item = ensureSubquery(currentSubquery);
      item.validationStatus = "checking";
      item.validationSummary = "正在依据本体与一阶逻辑规则进行检查。";
      touchAgent("repair", currentSubquery);
    }

    if (text.includes("开始检查SPARQL查询") && currentSubquery) {
      const item = ensureSubquery(currentSubquery);
      item.validationStatus = "checking";
      item.validationSummary = "正在检查定义域、值域、关系方向、属性存在、查询连通与变量可达。";
      touchAgent("repair", currentSubquery);
    }

    const repairIssues = extractRepairIssues(text);
    if (repairIssues.length && currentSubquery) {
      const item = ensureSubquery(currentSubquery);
      repairIssues.forEach((issue) => {
        if (!item.repairIssues.includes(issue)) item.repairIssues.push(issue);
      });
      touchAgent("repair", currentSubquery);
    }

    const dependencyCleanup = text.match(/【语义修复｜依赖清理】\s*([\s\S]+)/);
    if (dependencyCleanup && currentSubquery) {
      const item = ensureSubquery(currentSubquery);
      item.repairAction = dependencyCleanup[1].trim();
      touchAgent("repair", currentSubquery);
    }

    const validation = text.match(/检查结果:\s*(合规|不合规)/);
    if (validation && currentSubquery) {
      const item = ensureSubquery(currentSubquery);
      item.validationStatus = validation[1] === "合规" ? "passed" : "failed";
      item.validationSummary = validation[1] === "合规"
        ? item.repairStatus !== "none"
          ? `初次检查发现冲突，完成第 ${item.repairAttempts || 1} 次修复后已通过一阶逻辑规则复检。`
          : "一阶逻辑规则检查通过，未发现语义或语法冲突。"
        : "发现语义或语法冲突，已进入迭代修复流程。";
      if (validation[1] === "不合规") item.repairStatus = "running";
      touchAgent("repair", currentSubquery);
    }

    const repairIteration = text.match(/语义不合规，进行第\s*(\d+)\s*次迭代修复/);
    if (repairIteration && currentSubquery) {
      const item = ensureSubquery(currentSubquery);
      item.repairStatus = "running";
      item.repairAttempts = Number(repairIteration[1]);
      touchAgent("repair", currentSubquery);
    }

    const repaired = text.match(/【语义修复｜修复后】\s*([\s\S]+)/);
    if (
      repaired &&
      currentSubquery &&
      ensureSubquery(currentSubquery).repairStatus === "running" &&
      /(?:PREFIX|SELECT|ASK|CONSTRUCT)/i.test(repaired[1])
    ) {
      const item = ensureSubquery(currentSubquery);
      item.repairStatus = "done";
      item.repairAttempts ||= 1;
      item.repairedSparql = normalizeCode(repaired[1]);
      touchAgent("repair", currentSubquery);
    }

    const repairDone = text.match(/第\s*(\d+)\s*个子查询的第\s*(\d+)\s*次修复完成/);
    if (repairDone) {
      currentSubquery = Number(repairDone[1]);
      const item = ensureSubquery(currentSubquery);
      // 只有已经由“不合规”事件显式开启的修复链，才能出现在用户界面。
      // 其他“修复/规范化”内部日志属于算法细节，不能伪装成一次错误修复。
      if (item.repairStatus === "running" || item.validationStatus === "failed") {
        item.repairStatus = "done";
        item.repairAttempts = Number(repairDone[2]);
        touchAgent("repair", currentSubquery);
      }
    }

    const routing = text.match(/子查询\s*(\d+)\s*正在选择数据库/);
    if (routing) {
      currentSubquery = Number(routing[1]);
      ensureSubquery(currentSubquery);
      touchAgent("adaptive", currentSubquery);
    }

    const selectedDatabase = text.match(/子查询\s*(\d+)\s*选择数据库:\s*([^\n]+)/);
    if (selectedDatabase) {
      currentSubquery = Number(selectedDatabase[1]);
      ensureSubquery(currentSubquery).database = selectedDatabase[2].trim();
      touchAgent("adaptive", currentSubquery);
    }

    const converted = text.match(/子查询\s*(\d+)\s*转换后的查询语言:\s*([\s\S]+)/);
    if (converted) {
      currentSubquery = Number(converted[1]);
      const item = ensureSubquery(currentSubquery);
      item.convertedQuery = normalizeCode(converted[2]);
      touchAgent("adaptive", currentSubquery);
    }

    const executing = text.match(/正在执行第\s*(\d+)\s*个查询/);
    if (executing) {
      currentSubquery = Number(executing[1]);
      ensureSubquery(currentSubquery).executionStatus = "running";
      touchAgent("adaptive", currentSubquery);
    }

    const completed = text.match(
      /子查询\s*(\d+)\s*查询完成：返回\s*(\d+)\s*条记录/,
    );
    if (completed) {
      currentSubquery = Number(completed[1]);
      const item = ensureSubquery(currentSubquery);
      item.executionStatus = "done";
      item.resultCount = Number(completed[2]);
      touchAgent("adaptive", currentSubquery);
    }

    const ontopSql = text.match(/子查询\s*(\d+)\s*Ontop\s*改写后的\s*SQL:\s*([\s\S]+)/i);
    if (ontopSql) {
      currentSubquery = Number(ontopSql[1]);
      const item = ensureSubquery(currentSubquery);
      item.convertedQuery = normalizeCode(ontopSql[2]);
      touchAgent("adaptive", currentSubquery);
    }

    if (/^=+\s*结果聚合\s*=+$/.test(text) || text === "=== 结果聚合 ===") {
      aggregationStatus = "running";
      touchAgent("aggregation", null);
    }
    if (text.includes("结果聚合完成")) {
      aggregationStatus = "done";
      touchAgent("aggregation", null);
    }
  }

  if (result && typeof result === "object") {
    const hasCanonicalTrace = hasCanonicalExecutionTrace(result);
    (result.subqueries || []).forEach((rawSubquery, index) => {
      const id = Number(rawSubquery.id || index + 1);
      const item = ensureSubquery(id);
      item.nativeRecord = rawSubquery.native_query;
      item.nativeStatus = rawSubquery.native_query_status;
      item.question = rawSubquery.question || item.question;
      item.naturalQuestion = readNaturalQuestion(rawSubquery) || item.naturalQuestion;
      item.dependencies = Array.isArray(rawSubquery.dependencies)
        ? rawSubquery.dependencies.map(Number)
        : item.dependencies;
      // generated_sparql 是最终执行版本；规划卡片必须保留模型第一次生成的
      // 原始版本，否则一次真实修复完成后两张卡片会显示成同一条查询。
      item.sparql = normalizeCode(
        rawSubquery.initial_sparql || rawSubquery.generated_sparql || item.sparql,
      );
      const finalSparql = normalizeCode(
        rawSubquery.final_sparql || rawSubquery.generated_sparql,
      );
      item.finalSparql = finalSparql;
      if (finalSparql && finalSparql !== item.sparql) {
        item.repairedSparql ||= finalSparql;
      }
      // 兼容修复前产生的浏览器历史：旧记录没有 Socket.IO thinking，
      // 但 initial_sparql 与 final_sparql 仍能证明查询发生过语义改写。
      // 此时不能把历史页伪装成“一次检查直接通过”。
      const historicalRewrite = !hasCanonicalTrace && item.repairStatus !== "done"
        ? inferHistoricalRewrite(rawSubquery)
        : null;
      if (historicalRewrite) {
        item.validationStatus = "unrecorded";
        item.validationSummary =
          "最终查询已执行；执行前发生过改写，但旧记录未保存逐步校验日志，" +
          "无法确认修复轮次或具体冲突。";
        item.repairStatus = "unrecorded";
        item.repairAttempts = 0;
        item.repairIssues = [];
        item.repairAction = historicalRewrite.action;
        item.repairedSparql ||= historicalRewrite.finalSparql;
      }
    });

    (result.converted_queries || []).forEach((query, index) => {
      const item = ensureSubquery(index + 1);
      item.convertedQuery = normalizeCode(query || item.convertedQuery);
      if (
        !hasCanonicalTrace &&
        item.repairStatus !== "done" &&
        item.validationStatus !== "failed"
      ) {
        item.validationStatus = "unrecorded";
        item.validationSummary = "最终查询已执行；该旧历史记录未保存初次检查过程。";
      }
    });

    (result.routed_sources || []).forEach((route, index) => {
      const item = ensureSubquery(index + 1);
      item.routedSource = typeof route === "string" ? route : route?.source || route?.database;
      item.database ||= item.routedSource || "";
      item.adapter = route?.adapter || item.adapter;
    });

    Object.entries(result.results || {}).forEach(([id, rows]) => {
      const item = ensureSubquery(id);
      item.executionStatus = "done";
      item.resultCount = Array.isArray(rows) ? rows.length : item.resultCount;
      item.rows = Array.isArray(rows) ? rows : [];
      item.columns = Array.isArray(result.result_columns?.[id]) ? result.result_columns[id] : [];
    });

    (result.query_failures || []).forEach((failure) => {
      const item = ensureSubquery(failure?.subquery_id);
      item.routeFailure = failure;
      item.executionStatus = "blocked";
      item.resultCount = null;
      item.rows = [];
      touchAgent("adaptive", item.id);
    });

    // Partial histories can contain a planning event but no routing event.
    // Add missing stages only when the final response carries their evidence.
    for (const item of subqueryMap.values()) {
      const stages = [];
      if (item.sparql || item.question || item.naturalQuestion) stages.push("planning");
      if (!["pending", "unrecorded"].includes(item.validationStatus) || item.repairStatus !== "none") stages.push("repair");
      if (item.database || item.convertedQuery || item.executionStatus !== "pending") stages.push("adaptive");
      for (const agent of stages) {
        if (!sequence.some((run) => run.agent === agent && run.subquery === item.id)) {
          const rank = agents.indexOf(agentById[agent]);
          const next = sequence.findIndex((run) => run.agent === "aggregation" ||
            (run.subquery && (run.subquery > item.id ||
              (run.subquery === item.id && agents.indexOf(agentById[run.agent]) > rank))));
          sequence.splice(next < 0 ? sequence.length : next, 0, { agent, subquery: item.id });
        }
      }
    }

    if (result.success !== false && (result.success === true || result.merged_table || result.explanation)) {
      aggregationStatus = "done";
      touchAgent("aggregation", null);
    }
  }

  const subqueries = [...subqueryMap.values()].sort((a, b) => a.id - b.id);
  for (const item of subqueries) {
    if (!item.routeFailure && ["failed", "skipped"].includes(item.nativeStatus)) {
      item.executionStatus = item.nativeStatus;
      item.resultCount = null;
    }
    item.native = nativeQueryPresentation(
      item.nativeRecord, item.convertedQuery, item.routedSource || item.database, item.adapter, item.nativeStatus,
    );
  }
  totalSubqueries = Math.max(totalSubqueries, subqueries.length);

  return {
    totalSubqueries,
    subqueries,
    seenAgents,
    sequence,
    activeAgent: sequence[sequence.length - 1]?.agent || null,
    activeSubquery: currentSubquery,
    aggregationStatus,
    aggregationWarnings: Array.isArray(result?.aggregation_warnings)
      ? result.aggregation_warnings
      : [],
    validJointAnswerCount: Number(result?.valid_joint_answer_count || 0),
  };
}

const model = computed(() => buildTraceModel(props.steps, props.result));
const controlledStop = computed(
  () => Boolean(props.result && typeof props.result === "object" && props.result.controlled_stop),
);
const visibleRuns = computed(() => {
  const lastIndex = model.value.sequence.length - 1;
  return model.value.sequence.map((run, index) => ({
    ...run,
    index,
    key: [run.subquery || "global", run.agent, model.value.sequence.slice(0, index)
      .filter((entry) => entry.agent === run.agent && entry.subquery === run.subquery).length].join("-"),
    meta: agentById[run.agent],
    isCurrent: props.running && index === lastIndex,
    isLast: index === lastIndex,
  }));
});

const traceGroups = computed(() => {
  const runs = visibleRuns.value;
  const globalGroup = (run) => ({ key: run.key, runs: [run] });
  return [
    ...runs.filter((run) => !run.subquery && run.agent !== "aggregation").map(globalGroup),
    ...model.value.subqueries.map((step) => ({
      key: "step-" + step.id, step,
      runs: runs.filter((run) => run.subquery === step.id),
    })),
    ...runs.filter((run) => run.agent === "aggregation").map(globalGroup),
  ];
});

function isGroupOpen(group) {
  return openSteps[group.step.id] ?? group.runs.some((run) => run.isCurrent);
}

function toggleGroup(group) {
  emit("manual-interaction");
  openSteps[group.step.id] = !isGroupOpen(group);
}

function stepContext(step) {
  const dependencies = step.dependencies.length ? "依赖 Q" + step.dependencies.join("、Q") : "";
  return [dependencies, step.database].filter(Boolean).join(" · ");
}

function stepStatus(group) {
  const step = group.step;
  if (step.executionStatus === "skipped") return "已跳过";
  if (step.executionStatus === "failed") return "执行失败";
  if (step.executionStatus === "blocked") return "已停止";
  if (step.executionStatus === "done") return "已完成";
  if (props.running) return group.runs.some((run) => run.isCurrent) ? "执行中" : "待执行";
  return props.error || controlledStop.value ? "未完成" : "未记录完成状态";
}

function runSubquery(run) {
  if (!run?.subquery) return null;
  return model.value.subqueries.find((item) => item.id === Number(run.subquery)) || null;
}

function planningSubqueriesForRun(run) {
  const item = runSubquery(run);
  return item?.sparql ? [item] : [];
}

function repairSubqueriesForRun(run) {
  const item = runSubquery(run);
  return item ? [item] : [];
}

function adaptiveSubqueriesForRun(run) {
  const item = runSubquery(run);
  return item ? [item] : [];
}

// Notify listeners about active live work without overwriting a manual toggle.
watch(
  () => [
    props.steps.length,
    props.running,
    model.value.sequence.length,
    model.value.activeAgent,
    model.value.activeSubquery,
  ],
  () => {
    const runs = visibleRuns.value;
    if (!runs.length) return;
    if (hasManualRunControl.value) return;
    const currentRun = runs[runs.length - 1];
    if (props.running) emit("activity", currentRun.key);
  },
  { immediate: true, flush: "post" },
);

const displaySubqueries = computed(() =>
  model.value.subqueries.map((item) => ({
    ...item,
    // 前端不切分、改写或从形式契约中反推子问题。
    displayQuestion: item.naturalQuestion || "子问题内容未返回",
  })),
);
const dependencyEdges = computed(() =>
  model.value.subqueries.flatMap((item) =>
    item.dependencies.map((dependency) => ({ from: dependency, to: item.id })),
  ),
);
const executionSubqueries = computed(() =>
  model.value.subqueries.filter((item) => item.executionStatus !== "pending"),
);
const emptyPlanningFailure = computed(() =>
  getEmptyPlanningFailureCopy({
    hasError: Boolean(props.error),
    totalSubqueries: model.value.totalSubqueries,
  }),
);

const summaryTitle = computed(() => {
  if (props.running && model.value.activeAgent) {
    return `${agentById[model.value.activeAgent].name}执行中`;
  }
  if (props.running) return "多智能体正在准备查询";
  if (controlledStop.value) return "本体词表校验未通过 · 已安全停止";
  if (props.error) return "多智能体执行未完成";
  return "多智能体协作执行过程";
});

const summaryDetail = computed(() => {
  if (controlledStop.value) {
    return props.result?.user_message || "未访问数据库，也未生成联合答案";
  }
  const completed = model.value.subqueries.filter(
    (item) => item.executionStatus === "done",
  ).length;
  const total = model.value.totalSubqueries;
  if (total) return `${total} 个关联子问题 · 已完成 ${completed}/${total}`;
  return props.running ? "正在准备查询" : "未记录子查询";
});

const aggregationTitle = computed(() => {
  if (model.value.aggregationWarnings.length) return "未形成有效联合答案";
  if (model.value.aggregationStatus === "done") return "跨库结果聚合完成";
  if (model.value.aggregationStatus === "running") return "正在聚合多库查询结果";
  return "等待汇总各子问题结果";
});

const aggregationDescription = computed(() => {
  const completed = executionSubqueries.value.filter(
    (item) => item.executionStatus === "done",
  ).length;
  if (model.value.aggregationWarnings.length) {
    return `底层分查询结果已保留，但依赖链不完整；有效联合答案为 ${model.value.validJointAnswerCount} 条。`;
  }
  if (model.value.aggregationStatus === "done") {
    return `已对 ${completed} 个子问题的异构数据库结果完成连接、去重与统一解释。`;
  }
  if (model.value.aggregationStatus === "running") {
    return `正在连接并统一 ${completed} 个已完成子问题的查询结果。`;
  }
  return "上游数据执行完成后，将进行跨库连接、去重与答案生成。";
});

const aggregationStatusLabel = computed(
  () => model.value.aggregationWarnings.length
    ? "关联不完整"
    : ({ pending: "等待中", running: "聚合中", done: "已完成" })[
        model.value.aggregationStatus
      ],
);

function toggleRun(run) {
  hasManualRunControl.value = true;
  emit("manual-interaction");
  openRuns[run.key] = !isRunOpen(run);
}

function toggleTrace() {
  emit("manual-interaction");
  emit("update:collapsed", !props.collapsed);
}

function isRunOpen(run) {
  return openRuns[run.key] ?? run.isCurrent;
}

function agentStyle(agent) {
  return {
    "--agent-color": agent.color,
    "--agent-soft": agent.soft,
  };
}

function runStatus(run) {
  const item = runSubquery(run);
  if (run.agent === "adaptive" && item?.executionStatus === "skipped") return "skipped";
  if (run.agent === "adaptive" && (item?.routeFailure || item?.executionStatus === "failed")) return "error";
  if (controlledStop.value && run.isLast) return "stopped";
  if (props.error && run.isLast) return "error";
  if (run.isCurrent) return "active";
  return "completed";
}

function runStatusLabel(run) {
  return {
    active: "执行中",
    completed: "已完成",
    stopped: "已安全停止",
    skipped: "已跳过",
    error: "执行异常",
  }[runStatus(run)];
}

function runSummary(run) {
  const item = runSubquery(run);
  if (controlledStop.value && run.isLast) {
    return "词表校验未通过 · 未访问数据库";
  }
  if (run.agent === "planning") {
    if (run.index === 0) {
      if (emptyPlanningFailure.value) return emptyPlanningFailure.value.summary;
      return `${model.value.totalSubqueries || 0} 个子问题 · ${item?.sparql ? "SPARQL 已生成" : "正在生成 SPARQL"}`;
    }
    return item?.sparql ? "SPARQL 已生成" : "正在生成 SPARQL";
  }
  if (run.agent === "repair") {
    if (item?.repairStatus === "running") return "检测到冲突 · 正在修复";
    if (item?.repairStatus === "done") return "修复完成 · 复检通过";
    if (item?.repairStatus === "unrecorded") return "执行前发生改写 · 详情未记录";
    if (item?.validationStatus === "passed") return "一阶逻辑规则检查通过";
    if (item?.validationStatus === "failed") return "发现语义或语法冲突";
    if (item?.validationStatus === "unrecorded") return "最终查询已执行 · 检查过程未记录";
    return "正在执行一阶逻辑规则检查";
  }
  if (run.agent === "adaptive") {
    if (item?.routeFailure?.code === "UNMAPPED_VOCABULARY") {
      return "词表校验未通过 · 未访问数据库";
    }
    if (item?.routeFailure) return "映射覆盖不足 · 未访问数据库";
    if (item?.executionStatus === "skipped") return "上游结果为空，已跳过";
    if (item?.executionStatus === "failed") return "未取得成功响应";
    if (item?.executionStatus === "done") {
      return `${item.database || "目标数据库"} · ${item.resultCount || 0} 条记录`;
    }
    if (item?.executionStatus === "running") return `${item.database || "目标数据库"} · 正在执行`;
    if (item?.native.text) return `${item.database || "目标数据库"} · 查询转换完成`;
    if (item?.database) return `已路由至 ${item.database}`;
    return "正在选择目标数据库";
  }
  return model.value.aggregationStatus === "done" ? "跨库聚合完成" : "等待执行结果";
}

function validationLabel(subquery) {
  if (subquery.repairStatus === "running") return "修复中";
  if (subquery.repairStatus === "done") return "修复后通过";
  return {
    pending: "等待检查",
    checking: "检查中",
    passed: "检查通过",
    failed: "发现冲突",
    unrecorded: "过程未记录",
  }[subquery.validationStatus];
}

function executionLabel(subquery) {
  if (subquery.executionStatus === "blocked") return "数据库访问已阻止";
  return subquery.executionStatus === "done" ? "查询执行完成" : "正在执行查询";
}

function routeFailureTitle(failure) {
  return failure?.code === "UNMAPPED_VOCABULARY"
    ? "词表校验未通过"
    : "映射覆盖不足";
}

function routeFailureDescription(failure) {
  if (failure?.code === "UNMAPPED_VOCABULARY") {
    const predicates = (failure.unmapped_predicates || []).join("、");
    return `生成查询包含本体或映射未声明的词项${predicates ? `（${predicates}）` : ""}；系统已在访问数据库前停止。`;
  }
  return "当前原子子查询没有单一数据源完整覆盖；系统未删除约束或盲目执行。";
}

function toggleResult(subqueryId) {
  hasManualRunControl.value = true;
  emit("manual-interaction");
  expandedResults[subqueryId] = !expandedResults[subqueryId];
}

function toggleQuery(subqueryId) {
  hasManualRunControl.value = true;
  emit("manual-interaction");
  expandedQueries[subqueryId] = !expandedQueries[subqueryId];
}

function hasLongQuery(subquery) {
  return subquery.native.text.length > 620;
}

function queryText(subquery) {
  const query = subquery.native.text;
  if (expandedQueries[subquery.id] || query.length <= 620) return query;
  return `${query.slice(0, 620).trimEnd()}\n…（点击展开完整语句）`;
}

function resultColumns(subquery) {
  if (subquery.columns.length) return subquery.columns;
  const keys = new Set();
  let width = 0;
  for (const row of subquery.rows) {
    if (Array.isArray(row)) width = Math.max(width, row.length);
    else if (row && typeof row === "object") Object.keys(row).forEach((key) => keys.add(key));
    else width = Math.max(width, 1);
  }
  if (keys.size) return [...keys];

  // Old array-only histories may have a SELECT but no column list. Use its
  // output variables only when all positions match; never label an aggregate
  // column with a variable inside its expression.
  const select = (subquery.finalSparql || subquery.sparql || "").match(
    /\bSELECT\s+(?:DISTINCT\s+|REDUCED\s+)?([\s\S]*?)(?:\bWHERE\b|\{)/i,
  )?.[1] || "";
  const projected = select.replace(/\([^()]*?(?:\([^()]*\)[^()]*)*?\bAS\s+(\?\w+)\s*\)/gi, "$1");
  const fields = /^\s*(?:\?[A-Za-z_]\w*\s*)+$/.test(projected)
    ? Array.from(projected.matchAll(/\?([A-Za-z_]\w*)/g), (match) => match[1]) : [];
  return fields.length === width ? fields : Array.from({ length: width }, (_, index) => "字段 " + (index + 1));
}
</script>

<style scoped>
.trace-groups { display: grid; gap: 8px; }
.trace-step { min-width: 0; background: var(--surface-solid); border: 1px solid var(--line); border-radius: 13px; overflow: hidden; }
.trace-step-toggle { display: grid; grid-template-columns: auto minmax(0,1fr) auto auto; align-items: center; gap: 10px; width: 100%; padding: 12px 14px; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; text-align: left; }
.trace-step-toggle:hover { background: var(--surface-soft); }
.trace-step-toggle:focus-visible { outline: 2px solid var(--dataset-accent, #4779f7); outline-offset: -3px; }
.trace-step-id { color: var(--dataset-accent, #4779f7); font-weight: 700; font-size: 13px; }
.trace-step-copy { display: grid; gap: 3px; }
.trace-step-copy strong { font-size: 14px; line-height: 1.45; overflow-wrap: anywhere; }
.trace-step-state, .trace-step-copy small { color: var(--muted); font-size: 12px; }
.trace-step-state { white-space: nowrap; }
.trace-step-toggle .agent-chevron { color: var(--muted); }
.trace-step-toggle[aria-expanded="true"] .agent-chevron { transform: rotate(180deg); }
.trace-step-body { display: grid; gap: 8px; padding: 0 10px 10px; }
@media (max-width: 560px) {
  .trace-step-toggle { grid-template-columns: auto minmax(0,1fr) auto; gap: 4px 8px; padding: 10px; }
  .trace-step-state { grid-column: 2; }
  .trace-step-toggle .agent-chevron { grid-column: 3; grid-row: 1 / 3; }
}

.execution-trace {
  --trace-line: color-mix(in srgb, var(--line) 86%, transparent);
  overflow: hidden;
  margin-bottom: 10px;
  background: var(--surface-solid);
  border: 1px solid var(--line);
  border-radius: 16px;
  box-shadow: var(--shadow-soft);
}

.trace-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  width: 100%;
  min-height: 58px;
  padding: 10px 14px;
  color: var(--text);
  text-align: left;
  background:
    radial-gradient(circle at 8% 0%, rgba(61, 125, 255, 0.1), transparent 32%),
    var(--surface-solid);
  border: 0;
  cursor: pointer;
}

.summary-leading,
.agent-identity,
.agent-head-meta,
.operation-title-row,
.operation-title-row > div,
.operation-label,
.aggregation-card,
.execution-card {
  display: flex;
  align-items: center;
}

.summary-leading {
  min-width: 0;
  gap: 12px;
}

.summary-orbit {
  position: relative;
  display: block;
  width: 32px;
  height: 32px;
  flex: 0 0 32px;
  background: linear-gradient(135deg, #3d7dff, #278f91);
  border-radius: 13px;
  box-shadow: 0 9px 22px rgba(61, 125, 255, 0.2);
}

.summary-orbit i {
  position: absolute;
  width: 7px;
  height: 7px;
  background: white;
  border: 2px solid rgba(255, 255, 255, 0.45);
  border-radius: 50%;
  box-shadow: 0 0 0 2px rgba(255, 255, 255, 0.16);
}

.summary-orbit i:nth-child(1) { top: 6px; left: 6px; }
.summary-orbit i:nth-child(2) { top: 7px; right: 5px; }
.summary-orbit i:nth-child(3) { bottom: 5px; left: 13px; }

.is-running .summary-orbit i { animation: tracePulse 1.5s ease-in-out infinite; }
.is-running .summary-orbit i:nth-child(2) { animation-delay: 0.18s; }
.is-running .summary-orbit i:nth-child(3) { animation-delay: 0.36s; }

.summary-copy {
  display: grid;
  min-width: 0;
  gap: 4px;
}

.summary-copy strong { font-size: 14px; }
.summary-copy small { color: var(--muted); font-size: 12px; }

.summary-action {
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
  gap: 7px;
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 800;
}

.summary-action svg,
.agent-chevron {
  width: 18px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.8;
  transition: transform 0.28s ease;
}

.trace-summary[aria-expanded="true"] .summary-action svg,
.agent-panel.expanded .agent-chevron {
  transform: rotate(180deg);
}

.trace-collapse,
.agent-panel-collapse {
  display: grid;
  grid-template-rows: 1fr;
  opacity: 1;
  visibility: visible;
  transition:
    grid-template-rows 0.38s cubic-bezier(0.22, 1, 0.36, 1),
    opacity 0.24s ease,
    visibility 0s linear 0s;
}

.trace-collapse.collapsed,
.agent-panel-collapse.collapsed {
  grid-template-rows: 0fr;
  opacity: 0;
  visibility: hidden;
  pointer-events: none;
  transition:
    grid-template-rows 0.38s cubic-bezier(0.22, 1, 0.36, 1),
    opacity 0.24s ease,
    visibility 0s linear 0.38s;
}

.trace-collapse-inner,
.agent-panel-collapse-inner {
  min-height: 0;
  overflow: hidden;
}

.trace-content {
  padding: 12px;
  background: color-mix(in srgb, var(--surface-soft) 74%, transparent);
  border-top: 1px solid var(--line);
}

.handoff-section {
  padding: 10px 11px;
  background: var(--surface-solid);
  border: 1px solid var(--line);
  border-radius: 13px;
}

.section-heading {
  display: grid;
  grid-template-columns: auto 1fr;
  align-items: baseline;
  gap: 3px 9px;
}

.section-heading > span {
  color: var(--dataset-accent);
  font-size: 9px;
  font-weight: 900;
  letter-spacing: 0.12em;
}

.section-heading strong { font-size: 13px; }
.section-heading small {
  grid-column: 2;
  color: var(--muted);
  font-size: 11px;
}

.handoff-track {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-top: 8px;
  overflow-x: auto;
  padding: 2px 1px 7px;
  scrollbar-width: thin;
}

.handoff-node {
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
  gap: 5px;
  min-height: 25px;
  padding: 3px 8px 3px 4px;
  color: var(--agent-color);
  font-size: 10px;
  font-weight: 800;
  background: var(--agent-soft);
  border: 1px solid color-mix(in srgb, var(--agent-color) 25%, var(--line));
  border-radius: 999px;
}

.handoff-node i {
  display: grid;
  width: 18px;
  height: 18px;
  place-items: center;
  color: white;
  font-size: 8px;
  font-style: normal;
  background: var(--agent-color);
  border-radius: 50%;
}

.handoff-node small {
  color: color-mix(in srgb, var(--agent-color) 70%, var(--text));
  font-size: 9px;
}

.handoff-node.current {
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--agent-color) 12%, transparent);
}

.handoff-arrow {
  position: relative;
  display: inline-grid;
  flex: 0 0 32px;
  place-items: center;
  color: #9aa8bc;
}

.handoff-arrow svg {
  width: 28px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.4;
}

.handoff-arrow small {
  position: absolute;
  top: 11px;
  font-size: 7px;
  white-space: nowrap;
}

.preparing-state {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 15px;
  background: var(--surface-solid);
  border: 1px solid var(--line);
  border-radius: 16px;
}

.preparing-state div { display: grid; gap: 3px; }
.preparing-state strong { font-size: 13px; }
.preparing-state small { color: var(--muted); font-size: 11px; }
.preparing-spinner,
.mini-spinner {
  width: 18px;
  height: 18px;
  border: 2px solid #d9e4f4;
  border-top-color: var(--dataset-accent);
  border-radius: 50%;
  animation: traceSpin 0.8s linear infinite;
}

.agent-stack-list { margin-top: 11px; }

.agent-run {
  position: relative;
}

.agent-stream-enter-active {
  transition:
    opacity 0.28s ease,
    transform 0.32s cubic-bezier(0.22, 1, 0.36, 1);
}

.agent-stream-enter-from {
  opacity: 0;
  transform: translateY(-12px);
}

.agent-panel {
  overflow: hidden;
  background: var(--surface-solid);
  border: 1px solid color-mix(in srgb, var(--agent-color) 28%, var(--line));
  border-left: 5px solid var(--agent-color);
  border-radius: 14px;
  box-shadow: 0 8px 24px color-mix(in srgb, var(--agent-color) 6%, transparent);
  transition:
    box-shadow 0.25s ease,
    transform 0.25s ease,
    opacity 0.25s ease;
}

.agent-panel.status-active {
  box-shadow:
    0 0 0 3px color-mix(in srgb, var(--agent-color) 12%, transparent),
    0 12px 28px color-mix(in srgb, var(--agent-color) 12%, transparent);
}

.agent-panel.status-waiting { opacity: 0.68; }
.agent-panel.status-error { border-color: #d85d67; }
.agent-panel.status-stopped { border-color: #d79a24; }
.agent-panel.status-stopped .agent-state {
  color: #98630d;
  background: #fff3d8;
}

.agent-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  width: 100%;
  min-height: 58px;
  padding: 9px 12px;
  color: var(--text);
  text-align: left;
  background: linear-gradient(100deg, var(--agent-soft), var(--surface-solid) 72%);
  border: 0;
  cursor: pointer;
}

.agent-identity { min-width: 0; gap: 11px; }

.agent-icon {
  display: grid;
  width: 34px;
  height: 34px;
  flex: 0 0 34px;
  place-items: center;
  color: white;
  background: var(--agent-color);
  border-radius: 10px;
  box-shadow: 0 9px 20px color-mix(in srgb, var(--agent-color) 20%, transparent);
}

.agent-icon svg {
  width: 19px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.65;
}

.agent-name { display: grid; min-width: 0; gap: 3px; }
.agent-name small {
  overflow: hidden;
  color: var(--agent-color);
  font-size: 8px;
  font-weight: 900;
  letter-spacing: 0.04em;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.agent-name strong { font-size: 13px; }

.agent-head-meta { justify-content: flex-end; gap: 10px; }
.agent-summary {
  max-width: 210px;
  overflow: hidden;
  color: var(--muted);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.agent-state {
  display: inline-flex;
  align-items: center;
  flex: 0 0 auto;
  gap: 5px;
  min-height: 25px;
  padding: 3px 8px;
  color: var(--agent-color);
  font-size: 9px;
  font-weight: 900;
  background: var(--agent-soft);
  border-radius: 999px;
}

.agent-state i {
  width: 6px;
  height: 6px;
  background: currentColor;
  border-radius: 50%;
}

.status-active .agent-state i { animation: tracePulse 1.1s ease-in-out infinite; }
.agent-chevron { flex: 0 0 18px; color: var(--agent-color); }

.agent-panel-body {
  display: grid;
  gap: 8px;
  padding: 10px;
  border-top: 1px solid color-mix(in srgb, var(--agent-color) 18%, var(--line));
}

.operation-block {
  padding: 10px;
  background: color-mix(in srgb, var(--agent-soft) 48%, var(--surface-solid));
  border: 1px solid color-mix(in srgb, var(--agent-color) 17%, var(--line));
  border-radius: 11px;
}

.operation-overview { background: var(--surface-solid); }
.operation-label { gap: 10px; }
.operation-label > span,
.operation-index {
  display: inline-grid;
  min-width: 27px;
  height: 27px;
  place-items: center;
  padding: 0 6px;
  color: white;
  font-size: 9px;
  font-weight: 900;
  background: var(--agent-color);
  border-radius: 8px;
}

.operation-label div { display: grid; gap: 3px; }
.operation-label strong,
.operation-title-row strong { font-size: 12px; }
.operation-label small,
.operation-description { color: var(--muted); font-size: 10px; }

.root-question {
  margin-top: 8px;
  padding: 8px 9px;
  background: color-mix(in srgb, var(--agent-soft) 58%, var(--surface-solid));
  border-left: 2px solid var(--agent-color);
  border-radius: 0 8px 8px 0;
}

.root-question > span {
  color: var(--agent-color);
  font-size: 8px;
  font-weight: 900;
  letter-spacing: 0.08em;
}

.root-question p {
  margin: 3px 0 0;
  color: var(--text);
  font-size: 10px;
  line-height: 1.55;
}

.dependency-flow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px 8px;
  margin-top: 8px;
  color: var(--agent-color);
}

.dependency-flow > strong {
  color: var(--muted);
  font-size: 9px;
}

.dependency-flow > span {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px 6px;
  font-size: 9px;
  font-weight: 900;
  background: var(--agent-soft);
  border-radius: 999px;
}

.dependency-flow svg {
  width: 18px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.5;
}

.subquery-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 7px;
  margin-top: 9px;
}

.subquery-card {
  min-width: 0;
  padding: 8px;
  background: var(--agent-soft);
  border: 1px solid color-mix(in srgb, var(--agent-color) 16%, var(--line));
  border-radius: 11px;
}

.subquery-card > div { display: flex; align-items: center; gap: 7px; }
.subquery-card b { color: var(--agent-color); font-size: 11px; }
.subquery-card span {
  color: color-mix(in srgb, var(--agent-color) 72%, var(--text));
  font-size: 8px;
  font-weight: 800;
}
.subquery-card p {
  display: -webkit-box;
  margin: 5px 0 0;
  overflow: hidden;
  color: var(--text);
  font-size: 10px;
  line-height: 1.55;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
}

.operation-title-row { justify-content: space-between; gap: 12px; }
.operation-title-row > div { min-width: 0; gap: 8px; }

.success-chip,
.status-chip,
.database-chip {
  flex: 0 0 auto;
  padding: 4px 8px;
  color: var(--agent-color);
  font-size: 9px;
  font-weight: 900;
  background: var(--agent-soft);
  border: 1px solid color-mix(in srgb, var(--agent-color) 20%, var(--line));
  border-radius: 999px;
}

.status-chip.is-passed,
.status-chip.is-done { color: #23835a; background: #ebf9f1; border-color: #bfe6cf; }
.status-chip.is-failed { color: #b34e56; background: #fff0f1; border-color: #f2c2c6; }
.status-chip.is-checking,
.status-chip.is-running { color: #a3670e; background: #fff7e7; border-color: #f0d39f; }
.status-chip.is-pending { color: var(--muted); background: var(--surface-soft); }
.status-chip.is-unrecorded { color: #5f718d; background: #f1f5fb; border-color: #ced9e9; }

.query-code {
  max-height: 150px;
  margin: 8px 0 0;
  overflow: auto;
  padding: 12px;
  color: #dbe8ff;
  font: 10px/1.65 "SFMono-Regular", "Cascadia Mono", Consolas, monospace;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  background: #142035;
  border: 1px solid rgba(124, 161, 221, 0.2);
  border-radius: 11px;
  scrollbar-width: thin;
}

.operation-description { margin: 9px 0 0; line-height: 1.65; }
.repair-result {
  margin-top: 10px;
  padding: 11px;
  background: #fff9eb;
  border: 1px solid #efd7a6;
  border-radius: 11px;
}
.repair-title { display: grid; gap: 3px; }
.repair-title strong { color: #8a5b0d; font-size: 11px; }
.repair-title small { color: #9b7a42; font-size: 9px; }
.repair-evidence,
.repair-action {
  margin-top: 8px;
  padding: 8px 9px;
  border-radius: 8px;
}

.repair-evidence {
  background: #fff2f3;
  border: 1px solid #f1c8cd;
}

.repair-evidence > span,
.repair-action > span {
  display: block;
  font-size: 9px;
  font-weight: 900;
}

.repair-evidence > span { color: #a94b56; }
.repair-evidence ul {
  margin: 4px 0 0;
  padding-left: 15px;
}
.repair-evidence li {
  color: #754950;
  font-size: 10px;
  line-height: 1.55;
}

.repair-action {
  background: #fffdf5;
  border: 1px solid #f1e1b9;
}
.repair-action > span { color: #8a671f; }
.repair-action p {
  margin: 3px 0 0;
  color: #755e33;
  font-size: 10px;
  line-height: 1.55;
}
.repair-query-comparison {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 10px;
}
.repair-query-comparison > div > span {
  color: #8a5b0d;
  font-size: 12px;
  font-weight: 900;
}
.repair-query-comparison > div:last-child > span { color: #23835a; }
.repair-query-comparison .query-code { min-height: 138px; }
@media (max-width: 900px) {
  .repair-query-comparison { grid-template-columns: 1fr; }
}
.converted-query > span {
  display: inline-block;
  margin-top: 9px;
  color: var(--agent-color);
  font-size: 9px;
  font-weight: 900;
}

.route-failure-card {
  position: relative;
  display: grid;
  gap: 5px;
  margin-top: 10px;
  padding: 11px 86px 11px 12px;
  background: #fff4f1;
  border: 1px solid #efb2a8;
  border-radius: 10px;
}

.route-failure-card strong { color: #a33f35; font-size: 12px; }
.route-failure-card p { margin: 0; color: #754a45; font-size: 11px; line-height: 1.6; }
.route-failure-card code {
  position: absolute;
  top: 10px;
  right: 10px;
  padding: 3px 6px;
  color: #963b32;
  font-size: 9px;
  background: #ffe1dc;
  border-radius: 6px;
}

.query-expand-button {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  margin-top: 7px;
  padding: 4px 7px;
  color: var(--agent-color);
  font-size: 9px;
  font-weight: 900;
  background: var(--agent-soft);
  border: 1px solid color-mix(in srgb, var(--agent-color) 22%, var(--line));
  border-radius: 8px;
  cursor: pointer;
}

.query-expand-button svg {
  width: 14px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.8;
  transition: transform 0.25s ease;
}

.query-expand-button[aria-expanded="true"] svg { transform: rotate(180deg); }

.execution-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 9px;
  padding-top: 8px;
  border-top: 1px dashed color-mix(in srgb, var(--agent-color) 25%, var(--line));
}

.execution-summary > span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: #27835a;
  font-size: 10px;
  font-weight: 800;
}

.execution-summary > span i {
  width: 6px;
  height: 6px;
  background: currentColor;
  border-radius: 50%;
}

.execution-summary > span.running {
  color: #a3670e;
}

.execution-summary > span.running i { animation: tracePulse 1.1s ease-in-out infinite; }

.execution-summary > strong {
  margin-left: auto;
  color: var(--agent-color);
  font-size: 13px;
}

.execution-summary > strong small {
  color: var(--muted);
  font-size: 9px;
  font-weight: 700;
}

.execution-summary button {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 4px 7px;
  color: var(--agent-color);
  font-size: 9px;
  font-weight: 900;
  background: var(--agent-soft);
  border: 1px solid color-mix(in srgb, var(--agent-color) 22%, var(--line));
  border-radius: 8px;
  cursor: pointer;
}

.execution-summary button svg {
  width: 14px;
  fill: none;
  stroke: currentColor;
  stroke-linecap: round;
  stroke-linejoin: round;
  stroke-width: 1.8;
  transition: transform 0.25s ease;
}

.execution-summary button[aria-expanded="true"] svg { transform: rotate(180deg); }

.trace-result-table { min-width: 0; margin-top: 8px; }

.empty-operation {
  margin: 0;
  padding: 13px;
  color: var(--muted);
  font-size: 10px;
  text-align: center;
  background: var(--surface-soft);
  border: 1px dashed var(--line);
  border-radius: 11px;
}

.execution-grid { display: grid; gap: 8px; }
.execution-card {
  gap: 10px;
  padding: 11px;
  background: var(--agent-soft);
  border: 1px solid color-mix(in srgb, var(--agent-color) 17%, var(--line));
  border-radius: 12px;
}
.execution-card > div { display: grid; min-width: 0; flex: 1; gap: 3px; }
.execution-card > div strong { font-size: 11px; }
.execution-card > div small { color: var(--muted); font-size: 9px; }
.execution-card > b { color: var(--agent-color); font-size: 19px; }
.execution-card > b small { font-size: 9px; }
.mini-spinner { width: 15px; height: 15px; border-color: var(--agent-soft); border-top-color: var(--agent-color); }

.aggregation-card { gap: 12px; }
.aggregation-icon {
  display: grid;
  width: 42px;
  height: 42px;
  flex: 0 0 42px;
  place-items: center;
  color: white;
  font-size: 19px;
  font-weight: 900;
  background: var(--agent-color);
  border-radius: 13px;
}
.aggregation-card > div { min-width: 0; flex: 1; }
.aggregation-card strong { font-size: 12px; }
.aggregation-card p { margin: 4px 0 0; color: var(--muted); font-size: 10px; line-height: 1.6; }

.agent-connector {
  position: relative;
  display: grid;
  height: 20px;
  place-items: center;
  color: #a7b1c0;
}
.agent-connector > span { width: 1px; height: 100%; background: var(--line); }
.agent-connector small {
  position: absolute;
  padding: 2px 7px;
  font-size: 8px;
  background: color-mix(in srgb, var(--surface-soft) 92%, white);
  border-radius: 999px;
}
.agent-connector.reached { color: var(--dataset-accent); }
.agent-connector.reached > span { background: color-mix(in srgb, var(--dataset-accent) 48%, var(--line)); }

.audit-note {
  margin: 14px 0 0;
  color: var(--muted);
  font-size: 9px;
  text-align: center;
}

/* 展示模式的可读性下限：执行过程默认展开时，每个节点仍需在投屏上清晰。 */
.summary-copy strong { font-size: 18px; }
.summary-copy small,
.summary-action { font-size: 14px; }
.agent-name strong { font-size: 16px; }
.agent-name small,
.agent-summary,
.agent-state { font-size: 12px; }
.operation-label strong,
.operation-title-row strong { font-size: 16px; }
.operation-label small,
.operation-description,
.root-question span,
.dependency-flow strong,
.subquery-card span,
.repair-title small,
.repair-evidence span,
.repair-action span,
.database-chip,
.success-chip,
.status-chip { font-size: 13px; }
.root-question p,
.subquery-card p,
.repair-action p,
.repair-evidence li,
.converted-query > span { font-size: 15px; line-height: 1.7; }
.query-code,
.query-code code { font-size: 14px; line-height: 1.7; }
.execution-card > div strong,
.aggregation-card strong { font-size: 15px; }
.execution-card > div small,
.execution-card > b small,
.aggregation-card p,
.empty-operation,
.audit-note { font-size: 12px; }
.agent-connector small { font-size: 11px; }
.section-heading > span { font-size: 13px; }
.section-heading strong { font-size: 15px; }
.section-heading small { font-size: 13px; }
.handoff-node { min-height: 31px; font-size: 13px; }
.handoff-node i { width: 22px; height: 22px; font-size: 11px; }
.handoff-node small { font-size: 12px; }
.repair-title strong { font-size: 15px; }
.query-expand-button,
.execution-summary button { padding: 6px 9px; font-size: 13px; }
.execution-summary > span { font-size: 13px; }
.execution-summary > strong small { font-size: 12px; }

@keyframes tracePulse {
  0%, 100% { opacity: 0.45; transform: scale(0.88); }
  50% { opacity: 1; transform: scale(1.08); }
}

@keyframes traceSpin { to { transform: rotate(360deg); } }

@media (max-width: 760px) {
  .trace-summary { align-items: flex-start; }
  .summary-action { margin-top: 7px; }
  .agent-panel-head { align-items: flex-start; }
  .agent-head-meta { flex-wrap: wrap; }
  .agent-summary { display: none; }
  .subquery-grid { grid-template-columns: 1fr; }
  .section-heading { grid-template-columns: 1fr; }
  .section-heading small { grid-column: 1; }
}

@media (max-width: 520px) {
  .trace-summary,
  .agent-panel-head { gap: 9px; padding: 12px; }
  .trace-content { padding: 11px; }
  /* 手机端保留“收起/展开”文字，评委可直接理解执行过程的操作入口。 */
  .summary-copy small { display: none; }
  .summary-copy strong { font-size: 15px; }
  .summary-action { margin-top: 2px; font-size: 11px; white-space: nowrap; }
  .summary-action svg { width: 16px; }
  .agent-name small { display: none; }
  .agent-name strong { font-size: 12px; }
  .agent-state { padding-inline: 6px; }
  .operation-title-row { align-items: flex-start; }
  .operation-label strong,
  .operation-title-row strong { font-size: 14px; }
  .root-question p,
  .subquery-card p,
  .repair-action p,
  .repair-evidence li { font-size: 13px; line-height: 1.62; }
  .query-code,
  .query-code code { font-size: 12px; line-height: 1.6; }
  .route-failure-card { padding: 10px; }
  .route-failure-card code { position: static; width: fit-content; }
}

@media (prefers-reduced-motion: reduce) {
  .trace-collapse,
  .agent-panel-collapse,
  .summary-action svg,
  .agent-chevron { transition-duration: 0.01ms; }
  .is-running .summary-orbit i,
  .status-active .agent-state i,
  .preparing-spinner,
  .mini-spinner { animation: none; }
}
</style>
