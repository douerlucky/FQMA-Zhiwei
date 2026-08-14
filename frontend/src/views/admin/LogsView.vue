<template>
  <section class="logs-page">
    <header class="page-header">
      <div class="page-intro">
        <p class="history-records-desc">追踪每次查询的 SPARQL、语义修复、数据源路由、SQL/Cypher、执行耗时与结果聚合。</p>
      </div>
      <div class="header-actions">
        <label>
          <span>统计范围</span>
          <select v-model.number="windowSize" @change="loadAudit">
            <option v-for="option in windowOptions" :key="option" :value="option">
              最近 {{ option }} 条查询
            </option>
          </select>
        </label>
        <button type="button" class="secondary" :disabled="isLoading" @click="loadAudit">刷新日志</button>
        <button type="button" class="primary" :disabled="isRecording" @click="recordSnapshot">
          {{ isRecording ? "正在记录…" : "重新记录" }}
        </button>
      </div>
    </header>

    <p class="scope-note">
      统计按最近 <b>{{ windowSize }}</b> 条查询，而非按日期；“正确”只统计已有金标或管理员人工核验的记录。
    </p>
    <div v-if="pageMessage" class="notice success">{{ pageMessage }}</div>
    <div v-if="pageError" class="notice error">{{ pageError }}</div>

    <section class="experiment-result" aria-labelledby="experiment-result-title">
      <div class="experiment-score">
        <span>GMQA 全量实验结果</span>
        <strong>{{ benchmark.accuracy }}<small>%</small></strong>
        <p id="experiment-result-title">{{ benchmark.metric }}</p>
      </div>
      <div class="experiment-evidence">
        <article>
          <span>完全正确题数</span>
          <b>{{ benchmark.correct }} / {{ benchmark.total }}</b>
          <small>任务分解、SPARQL 生成、路由执行和结果聚合全部正确，整题才计为正确。</small>
        </article>
        <article class="repair-comparison">
          <span>语义修复算法提升</span>
          <div>
            <b>{{ benchmark.baselineAccuracy }}%</b>
            <i>→</i>
            <strong>{{ benchmark.accuracy }}%</strong>
          </div>
          <small>一阶逻辑规则与大模型评判驱动检测、修复和复检，最多迭代 {{ benchmark.maxRepairIterations }} 轮。</small>
        </article>
      </div>
    </section>

    <h2 class="audit-section-title">查询审计概览</h2>
    <div class="metric-grid">
      <article>
        <span>最近 {{ windowSize }} 条准确率</span>
        <b>{{ metrics.correct_count }} / {{ metrics.evaluated_count }}</b>
        <small>{{ accuracyText }}</small>
      </article>
      <article>
        <span>最近 {{ windowSize }} 条执行成功</span>
        <b>{{ metrics.successful_count }} / {{ metrics.sample_size }}</b>
        <small>{{ successRateText }}</small>
      </article>
      <article>
        <span>平均执行耗时</span><b>{{ durationText }}</b><small>规划至结果聚合</small>
      </article>
    </div>

    <div class="toolbar">
      <input v-model.trim="search" placeholder="搜索问题、SPARQL、SQL/Cypher 或数据源…" />
      <select v-model="statusFilter">
        <option value="">全部状态</option>
        <option value="success">执行成功</option>
        <option value="repaired">修复后成功</option>
        <option value="failed">执行失败</option>
      </select>
    </div>

    <div class="log-workspace">
      <section class="log-column session-column" aria-labelledby="history-session-heading">
        <h2 id="history-session-heading" class="workspace-heading">历史会话</h2>
        <div class="log-list">
          <button
            v-for="log in filteredLogs"
            :key="log.id"
            type="button"
            :class="{ active: selectedLog?.id === log.id }"
            @click="selectedLog = log"
          >
            <span class="status-dot" :class="log.status"></span>
            <span>
              <strong>{{ log.question }}</strong>
              <small>{{ log.id }} · {{ formatTime(log.recorded_at) }} · {{ formatDuration(log.duration_ms) }}</small>
            </span>
            <i>{{ statusText(log.status) }}</i>
          </button>
          <p v-if="!isLoading && !filteredLogs.length" class="empty">当前统计窗口内没有查询审计记录。</p>
        </div>
      </section>

      <section class="log-column detail-column" aria-labelledby="history-detail-heading">
        <h2 id="history-detail-heading" class="workspace-heading">详细历史执行记录</h2>
        <main v-if="selectedLog" class="log-detail">
          <div class="detail-heading">
            <div>
              <span>{{ selectedLog.id }} · {{ selectedLog.dataset }} · {{ selectedLog.model }}</span>
              <h2>{{ selectedLog.question }}</h2>
            </div>
            <i :class="selectedLog.status">{{ statusText(selectedLog.status) }}</i>
          </div>
          <section class="evaluation-panel">
            <div>
              <strong>答案准确性核验</strong>
              <small>{{ evaluationText(selectedLog) }}</small>
            </div>
            <div class="evaluation-actions">
              <button
                type="button"
                :class="{ selected: selectedLog.evaluation?.is_correct === true }"
                :disabled="isEvaluating"
                @click="setEvaluation(true)"
              >✓ 正确</button>
              <button
                type="button"
                :class="{ selected: selectedLog.evaluation?.is_correct === false }"
                :disabled="isEvaluating"
                @click="setEvaluation(false)"
              >× 错误</button>
            </div>
          </section>

          <ol class="trace">
            <li v-for="step in selectedLog.steps" :key="step.no">
              <span>{{ step.no }}</span>
              <div>
                <strong>{{ step.name }}</strong>
                <small>{{ step.meta }}</small>
                <pre v-if="step.code"><code>{{ step.code }}</code></pre>
                <p v-else>{{ step.description }}</p>
              </div>
            </li>
          </ol>
        </main>
        <main v-else class="log-detail empty-detail">选择一条查询记录查看完整审计轨迹。</main>
      </section>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from "vue";
import axios from "axios";
import appConfig from "../../config.js";

const benchmark = appConfig.BENCHMARK_RESULTS.GMQA;
const logs = ref([]);
const selectedLog = ref(null);
const windowSize = ref(30);
const windowOptions = ref([7, 30, 100]);
const metrics = ref({
  sample_size: 0,
  successful_count: 0,
  evaluated_count: 0,
  correct_count: 0,
  accuracy: null,
  success_rate: null,
  average_duration_ms: null,
});
const search = ref("");
const statusFilter = ref("");
const isLoading = ref(false);
const isRecording = ref(false);
const isEvaluating = ref(false);
const pageError = ref("");
const pageMessage = ref("");

const headers = () => ({
  Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
});
const percent = (value) => value === null || value === undefined ? "暂无可核验记录" : `${(value * 100).toFixed(1)}%`;
const accuracyText = computed(() => percent(metrics.value.accuracy));
const successRateText = computed(() => percent(metrics.value.success_rate));
const durationText = computed(() => metrics.value.average_duration_ms === null ? "—" : formatDuration(metrics.value.average_duration_ms));

const filteredLogs = computed(() => {
  const keyword = search.value.toLowerCase();
  return logs.value.filter((log) => {
    const matchesStatus = !statusFilter.value || log.status === statusFilter.value;
    return matchesStatus && (!keyword || JSON.stringify(log).toLowerCase().includes(keyword));
  });
});

function statusText(status) {
  return { success: "执行成功", repaired: "修复后成功", failed: "执行失败" }[status] || status;
}
function formatDuration(milliseconds) {
  return `${(Number(milliseconds || 0) / 1000).toFixed(1)}s`;
}
function formatTime(value) {
  return value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "未知时间";
}
function evaluationText(log) {
  const value = log.evaluation?.is_correct;
  if (value === true) return `已核验正确 · ${log.evaluation.reviewed_by || "管理员"}`;
  if (value === false) return `已核验错误 · ${log.evaluation.reviewed_by || "管理员"}`;
  return "尚未核验：执行成功不等于回答正确。";
}

async function loadAudit() {
  isLoading.value = true;
  pageError.value = "";
  try {
    const { data } = await axios.get(`${appConfig.API_BASE_URL}/admin/query-audit`, {
      params: { window: windowSize.value },
      headers: headers(),
    });
    logs.value = data.items || [];
    metrics.value = data.metrics || metrics.value;
    windowOptions.value = data.window_options || windowOptions.value;
    const stillSelected = logs.value.find((log) => log.id === selectedLog.value?.id);
    selectedLog.value = stillSelected || logs.value[0] || null;
  } catch (error) {
    pageError.value = error.response?.data?.error || "无法读取查询审计记录。";
  } finally {
    isLoading.value = false;
  }
}

async function recordSnapshot() {
  isRecording.value = true;
  pageError.value = "";
  pageMessage.value = "";
  try {
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/query-audit/snapshots`,
      { window: windowSize.value },
      { headers: headers() },
    );
    const snapshot = data.snapshot;
    pageMessage.value = `已记录最近 ${snapshot.sample_size} 条查询：${snapshot.metrics.correct_count} / ${snapshot.metrics.evaluated_count} 题已核验正确。`;
    await loadAudit();
  } catch (error) {
    pageError.value = error.response?.data?.error || "无法重新记录准确率。";
  } finally {
    isRecording.value = false;
  }
}

async function setEvaluation(isCorrect) {
  if (!selectedLog.value) return;
  isEvaluating.value = true;
  pageError.value = "";
  try {
    // 部分演示浏览器或安全插件会在请求离开页面前拦截 PUT；POST 与原 PUT
    // 共用同一后端校验和持久化逻辑，兼容性更好且不会改变核验语义。
    await axios.post(
      `${appConfig.API_BASE_URL}/admin/query-audit/${encodeURIComponent(selectedLog.value.id)}/evaluation`,
      { is_correct: isCorrect },
      { headers: headers() },
    );
    await loadAudit();
  } catch (error) {
    pageError.value = error.response?.data?.error ||
      (error.code === "ECONNABORTED" ? "保存核验结果超时，请重试。" : "无法保存核验结果，请刷新页面后重试。");
  } finally {
    isEvaluating.value = false;
  }
}

onMounted(loadAudit);
</script>

<style scoped>
.logs-page { padding: 38px; }
.page-header { display: flex; align-items: flex-end; justify-content: space-between; gap: 24px; max-width: 1320px; }
.page-intro { min-width: 0; }
.eyebrow { margin: 0; color: #4c7de5; font-size: 11px; font-weight: 800; letter-spacing: .14em; }
.page-header .history-records-desc { max-width: 780px; margin: 0; color: var(--muted); font-size: 13px; line-height: 1.65; }
.scope-note { margin: 0; color: var(--muted); }
.header-actions { display: flex; align-items: end; gap: 8px; }
.header-actions label { display: grid; gap: 4px; color: var(--muted); font-size: 10px; font-weight: 800; }
.header-actions select, .toolbar select { min-height: 38px; padding: 0 10px; color: var(--text); border: 1px solid var(--line); border-radius: 10px; background: var(--surface-solid); }
.primary, .secondary { min-height: 38px; padding: 0 16px; border-radius: 10px; font-weight: 800; cursor: pointer; }
.secondary { color: var(--text); border: 1px solid var(--line); background: var(--surface); }
.primary { color: #fff; border: 1px solid #3d7dff; background: #3d7dff; }
button:disabled { opacity: .58; cursor: not-allowed; }
.scope-note { max-width: 1320px; margin-top: 15px; padding: 10px 13px; border-left: 3px solid #5f8bed; background: #f2f6ff; border-radius: 0 9px 9px 0; font-size: 12px; }
.scope-note b { color: #3d7dff; }
.notice { max-width: 1320px; margin: 12px 0 0; padding: 10px 12px; border-radius: 9px; font-size: 12px; }
.notice.success { color: #257b57; background: #e9f8f0; }.notice.error { color: #b94d5b; background: #fff0f1; }
.experiment-result { display: grid; grid-template-columns: 360px minmax(0, 1fr); max-width: 1320px; margin-top: 18px; overflow: hidden; border: 1px solid #cbd9f0; border-radius: 20px; background: var(--surface-solid); box-shadow: var(--shadow-soft); }
.experiment-score { display: grid; align-content: center; justify-items: center; padding: 24px 30px; background: radial-gradient(circle at 50% 15%, #e9f2ff, #f8fbff 70%); border-right: 1px solid #dce5f2; }
.experiment-score > span { color: #3d7dff; font-size: 11px; font-weight: 900; letter-spacing: .08em; }.experiment-score > strong { margin: 8px 0 4px; color: #2865df; font-size: 64px; line-height: 1; letter-spacing: -.06em; }.experiment-score > strong small { margin-left: 3px; font-size: 25px; }.experiment-score p { margin: 0; color: #52647f; font-size: 13px; font-weight: 800; }
.experiment-evidence { display: grid; grid-template-columns: .82fr 1.18fr; gap: 1px; background: #e2e9f3; }.experiment-evidence article { display: grid; align-content: center; gap: 10px; padding: 25px 28px; background: var(--surface-solid); }.experiment-evidence article > span { color: var(--muted); font-size: 11px; font-weight: 800; }.experiment-evidence article > b { color: #213454; font-size: 29px; }.experiment-evidence article > small { color: #718097; font-size: 10px; line-height: 1.65; }
.repair-comparison > div { display: flex; align-items: baseline; gap: 9px; flex-wrap: wrap; }.repair-comparison div b { color: #9161a2; font-size: 21px; }.repair-comparison div strong { color: #269469; font-size: 32px; }.repair-comparison div i { color: #8a6b39; font-size: 18px; font-style: normal; }
.audit-section-title { max-width: 1320px; margin: 22px 0 10px; font-size: 17px; }
.metric-grid { display: grid; grid-template-columns: repeat(3, minmax(150px, 1fr)); gap: 14px; max-width: 1320px; margin: 0 0 18px; }
.metric-grid article { display: grid; grid-template-columns: 1fr auto; gap: 7px 12px; padding: 18px; border: 1px solid var(--line); border-radius: 16px; background: var(--surface-solid); box-shadow: var(--shadow-soft); }
.metric-grid span { color: var(--muted); font-size: 12px; font-weight: 700; }.metric-grid b { grid-row: span 2; color: #3d7dff; font-size: 24px; white-space: nowrap; }.metric-grid small { color: #708099; font-size: 10px; }
.toolbar { display: grid; grid-template-columns: 1fr 180px; gap: 12px; max-width: 1320px; margin-bottom: 14px; }.toolbar input { padding: 11px 13px; color: var(--text); border: 1px solid var(--line); border-radius: 11px; background: var(--surface-solid); }
.log-workspace { display: grid; grid-template-columns: 380px minmax(0, 1fr); align-items: start; gap: 18px; max-width: 1320px; }
.log-column { min-width: 0; }
.workspace-heading { margin: 0 0 11px; color: var(--text); font-size: 22px; line-height: 1.25; letter-spacing: -.025em; }
.detail-column .workspace-heading { color: #315fbd; }
.log-list, .log-detail { border: 1px solid var(--line); border-radius: 20px; background: var(--surface-solid); box-shadow: var(--shadow-soft); }.log-list { padding: 12px; max-height: 720px; overflow-y: auto; }
.log-list button { display: grid; grid-template-columns: 10px 1fr auto; align-items: start; gap: 10px; width: 100%; margin-bottom: 7px; padding: 13px; text-align: left; color: inherit; border: 1px solid transparent; border-radius: 13px; background: transparent; cursor: pointer; }.log-list button:hover, .log-list button.active { border-color: #a9bff0; background: #f3f7ff; }
.status-dot { width: 8px; height: 8px; margin-top: 5px; border-radius: 50%; }.status-dot.success { background: #35ad77; }.status-dot.repaired { background: #d69a28; }.status-dot.failed { background: #d65b67; }.log-list strong, .log-list small { display: block; }.log-list strong { font-size: 12px; line-height: 1.55; }.log-list small { margin-top: 5px; color: var(--muted); font-size: 10px; }.log-list i { color: #4f7ce0; font-size: 9px; font-style: normal; font-weight: 800; white-space: nowrap; }.empty { color: var(--muted); text-align: center; }
.log-detail { padding: 24px; }.empty-detail { display: grid; min-height: 310px; place-items: center; color: var(--muted); }.detail-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 20px; }.detail-heading span { color: #4f7ce0; font-size: 10px; font-weight: 800; }.detail-heading h2 { max-width: 750px; margin: 7px 0 0; font-size: 20px; line-height: 1.5; }.detail-heading i { padding: 7px 10px; border-radius: 99px; font-size: 10px; font-style: normal; font-weight: 800; }.detail-heading i.success { color: #28724d; background: #e9f8f0; }.detail-heading i.repaired { color: #8a5b0d; background: #fff5df; }.detail-heading i.failed { color: #aa4250; background: #fff0f1; }
.evaluation-panel { display: flex; align-items: center; justify-content: space-between; gap: 14px; margin-top: 19px; padding: 13px; border: 1px solid #d8e3f4; border-radius: 12px; background: #f7faff; }.evaluation-panel strong, .evaluation-panel small { display: block; }.evaluation-panel strong { font-size: 12px; }.evaluation-panel small { margin-top: 4px; color: var(--muted); font-size: 10px; }.evaluation-actions { display: flex; gap: 7px; }.evaluation-actions button { min-height: 31px; padding: 0 10px; color: #617390; border: 1px solid #cdd9ec; border-radius: 8px; background: #fff; font-size: 11px; font-weight: 800; cursor: pointer; }.evaluation-actions button:first-child.selected { color: #24724d; border-color: #8ecbaa; background: #eaf8f0; }.evaluation-actions button:last-child.selected { color: #ac4050; border-color: #e8aab1; background: #fff0f1; }
.trace { margin: 25px 0 0; padding: 0; list-style: none; }.trace li { position: relative; display: grid; grid-template-columns: 36px 1fr; gap: 13px; padding-bottom: 20px; }.trace li:not(:last-child)::before { position: absolute; top: 36px; bottom: 0; left: 17px; width: 2px; background: #dbe4f1; content: ""; }.trace li > span { display: grid; z-index: 1; width: 35px; height: 35px; place-items: center; color: #fff; background: #3d7dff; border-radius: 10px; font-size: 10px; font-weight: 900; }.trace strong { font-size: 13px; }.trace small { display: block; margin: 3px 0 8px; color: var(--muted); font-size: 10px; }.trace p { margin: 0; color: var(--muted); font-size: 12px; line-height: 1.65; }.trace pre { overflow-x: auto; margin: 8px 0 0; padding: 13px; color: #dfe8f7; background: #182235; border-radius: 10px; font-size: 11px; line-height: 1.6; }
@media (max-width: 1120px) { .page-header { display: grid; }.experiment-result { grid-template-columns: 300px minmax(0, 1fr); }.experiment-evidence { grid-template-columns: 1fr; }.metric-grid { grid-template-columns: repeat(2, 1fr); }.log-workspace { grid-template-columns: 1fr; } }.header-actions { flex-wrap: wrap; }
@media (max-width: 760px) { .experiment-result { grid-template-columns: 1fr; }.experiment-score { border-right: 0; border-bottom: 1px solid #dce5f2; }.experiment-evidence { grid-template-columns: 1fr; } }
@media (max-width: 600px) { .logs-page { padding: 24px; }.metric-grid, .toolbar { grid-template-columns: 1fr; }.evaluation-panel { align-items: flex-start; flex-direction: column; } }
</style>
