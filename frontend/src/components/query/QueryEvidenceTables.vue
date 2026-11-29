<script setup>
import { computed, reactive } from "vue";
import { databaseLabel, nativeQueryPresentation } from "../../utils/nativeQueryPresentation.js";
import ResultDataTable from "./ResultDataTable.vue";

const props = defineProps({ result: { type: Object, required: true } });
const visited = reactive(new Set());

function projectionColumns(result, id, rows, query) {
  const saved = result.result_columns?.[id];
  if (Array.isArray(saved) && saved.length) return saved;

  // Some older conversations saved the SELECT and rows without column names.
  const selection = query.match(/\bSELECT\s+(?:DISTINCT\s+|REDUCED\s+)?([\s\S]*?)(?:\bWHERE\b|\{)/i)?.[1] ?? "";
  const aliases = selection.replace(/\([^()]*?(?:\([^()]*\)[^()]*)*?\bAS\s+(\?\w+)\s*\)/gi, "$1");
  let fields = [...aliases.matchAll(/\?([A-Za-z_]\w*)/g)].map((match) => match[1]);
  if (!fields.length) {
    fields = [...new Set(rows.flatMap((row) =>
      row && typeof row === "object" && !Array.isArray(row) ? Object.keys(row) : []))];
  }
  const width = rows.reduce((count, row) => Math.max(count, Array.isArray(row) ? row.length : 1), fields.length);
  return Array.from({ length: width }, (_, i) => fields[i] ?? "字段 " + (i + 1));
}

const groups = computed(() => Object.entries(props.result.results ?? {}).map(([id, value]) => {
  const result = props.result;
  const index = Number(id) - 1;
  const subqueries = result.subqueries ?? [];
  const queryInfo = subqueries.find((item) => String(item?.id) === id)
    ?? (subqueries[index]?.id == null ? subqueries[index] : null) ?? {};
  const route = result.routed_sources?.[index];
  const source = typeof route === "string" ? route : route?.source ?? route?.database ?? "";
  const database = databaseLabel(source);
  const query = queryInfo.final_sparql || queryInfo.generated_sparql || "";
  const status = queryInfo.native_query_status;
  const incomplete = status === "skipped" || status === "failed";
  const native = nativeQueryPresentation(queryInfo.native_query, result.converted_queries?.[index], source, route?.adapter, status);
  const rows = Array.isArray(value) ? value : [];
  const tables = [];
  const record = queryInfo.source_records;
  if (Array.isArray(record?.columns) && Array.isArray(record?.rows)) {
    tables.push({ kind: "source", title: "来源记录", columns: record.columns, rows: record.rows,
      query: record.query, queryLabel: database === "Neo4j" ? "来源记录 · Neo4j Cypher" : "实际来源查询" });
  }
  tables.push({ kind: "projection", incomplete, title: incomplete ? "执行状态" : "查询返回", columns: projectionColumns(result, id, rows, query),
    rows, query: native.text, queryLabel: native.label + " · " + native.note, unavailable: native.note });
  const question = queryInfo.display_question || queryInfo.natural_question
    || queryInfo.displayQuestion || queryInfo.naturalQuestion;
  const outcome = status === "skipped" ? "已跳过" : status === "failed" ? "执行失败" : "";
  return { id, source, database, question, count: rows.length, outcome, tables };
}));

function markVisited(event, id) {
  if (event.currentTarget === event.target && event.currentTarget.open) visited.add(id);
}

const recordCount = computed(() => groups.value.reduce((sum, group) => sum + group.count, 0));
</script>

<template>
  <details v-if="groups.length" class="evidence-panel">
    <summary class="evidence-heading">
      <span class="grid-icon" aria-hidden="true"></span>
      <span class="heading-copy">
        <strong>分步查询结果</strong>
        <small>{{ groups.length }} 个子查询 · {{ recordCount }} 条返回记录</small>
      </span>
      <span class="heading-action"><span class="when-closed">展开</span><span class="when-open">收起</span><i class="chevron" aria-hidden="true"></i></span>
    </summary>
    <div class="evidence-body">
      <details v-for="group in groups" :key="group.id" class="evidence-group" :data-evidence-group="group.id"
        @toggle="markVisited($event, group.id)">
        <summary class="group-heading">
          <span class="step-id">Q{{ group.id }}</span>
          <span class="group-title">{{ group.question || group.database || "查询返回" }}</span>
          <span class="group-meta" :title="group.source || undefined">
            <span v-if="group.database && group.question" class="database-name">{{ group.database }}</span>
            <span>{{ group.outcome || group.count + " 条" }}</span>
          </span>
          <i class="chevron" aria-hidden="true"></i>
        </summary>
        <div v-if="visited.has(group.id)" class="group-body">
          <section v-for="table in group.tables" :key="table.kind" :data-evidence-step="group.id"
            :data-evidence-kind="table.kind" class="evidence-step">
            <header>
              <h4>{{ table.title }}</h4>
              <span v-if="!table.incomplete">{{ table.rows.length }} 条</span>
            </header>
            <ResultDataTable v-if="!table.incomplete" :columns="table.columns" :rows="table.rows"
              :label="'Q' + group.id + ' ' + table.title" empty-label="未返回记录" />
            <details v-if="table.query" class="evidence-query" :data-native-query="table.kind === 'projection' ? '' : undefined">
              <summary>{{ table.queryLabel }}<i class="chevron" aria-hidden="true"></i></summary>
              <pre tabindex="0"><code>{{ table.query }}</code></pre>
            </details>
            <p v-else-if="table.unavailable" class="query-unavailable">{{ table.unavailable }}</p>
          </section>
        </div>
      </details>
    </div>
  </details>
</template>

<style scoped>
.evidence-panel {
  width: 100%;
  min-width: 0;
  color: var(--text);
  background: var(--surface-solid);
  border: 1px solid var(--line);
  border-radius: 16px;
  overflow: hidden;
}
summary { list-style: none; cursor: pointer; }
summary::-webkit-details-marker { display: none; }
summary:focus-visible { outline: 2px solid var(--dataset-accent); outline-offset: -3px; }
.evidence-heading, .group-heading { display: flex; gap: 12px; align-items: center; }
.evidence-heading { padding: 13px 16px; }
.evidence-heading:hover, .group-heading:hover { background: var(--surface-soft); }
.grid-icon {
  flex: none;
  display: grid;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 10px;
  color: var(--dataset-accent);
  background: var(--dataset-accent-soft);
}
.grid-icon::before {
  content: "";
  width: 16px;
  height: 14px;
  border: 1.6px solid currentColor;
  border-radius: 3px;
  background: linear-gradient(currentColor, currentColor) 0 40% / 100% 1.4px no-repeat,
    linear-gradient(currentColor, currentColor) 37% 100% / 1.4px 60% no-repeat;
}
.heading-copy { display: grid; flex: 1; min-width: 0; gap: 3px; }
.heading-copy strong { font-size: 17px; line-height: 1.4; }
.heading-copy small { color: var(--muted); font-size: 13px; }
.heading-action { display: flex; align-items: center; gap: 9px; color: var(--dataset-accent); font-size: 13px; font-weight: 700; }
.when-open, .evidence-panel[open] > summary .when-closed { display: none; }
.evidence-panel[open] > summary .when-open { display: inline; }
.chevron {
  display: inline-block;
  flex: none;
  width: 8px;
  height: 8px;
  border-right: 1.6px solid currentColor;
  border-bottom: 1.6px solid currentColor;
  transform: translateY(-2px) rotate(45deg);
}
details[open] > summary > .chevron, .evidence-panel[open] > summary .chevron {
  transform: translateY(2px) rotate(225deg);
}
.evidence-body { padding: 2px 16px 16px; }
.evidence-group { border: 1px solid var(--line); border-radius: 11px; overflow: hidden; }
.evidence-group + .evidence-group { margin-top: 8px; }
.group-heading { padding: 10px 14px; min-height: 46px; }
.step-id {
  flex: none;
  color: var(--dataset-accent);
  font-size: 12px;
  font-weight: 800;
  padding: 3px 7px;
  border-radius: 6px;
  background: var(--dataset-accent-soft);
}
.group-title { min-width: 0; flex: 1; font-size: 14px; line-height: 1.55; font-weight: 600; overflow-wrap: anywhere; }
.group-meta { display: inline-flex; flex-wrap: wrap; justify-content: flex-end; gap: 2px 10px; color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.group-meta > span { white-space: nowrap; }
.group-heading > .chevron { color: var(--muted); }
.group-body { padding: 14px; border-top: 1px solid var(--line); }
.evidence-step + .evidence-step { margin-top: 18px; }
.evidence-step header { display: flex; align-items: baseline; gap: 8px; margin-bottom: 7px; }
.evidence-step h4 { margin: 0; font-size: 14px; font-weight: 700; }
.evidence-step header span { color: var(--muted); font-size: 12px; }
.query-unavailable { margin: 7px 0 0; font-size: 12px; color: var(--muted); }
.evidence-query { margin-top: 6px; }
.evidence-query summary {
  display: flex;
  width: fit-content;
  align-items: center;
  gap: 8px;
  padding: 5px 2px;
  color: var(--muted);
  font-size: 12px;
}
.evidence-query summary:hover { color: var(--dataset-accent); }
.evidence-query .chevron { width: 6px; height: 6px; }
.evidence-query pre {
  max-height: 17rem;
  margin: 4px 0 0;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  overflow: auto;
  line-height: 1.65;
  font-size: 12px;
  background: var(--surface-soft);
}
@media (max-width: 640px) {
  .evidence-heading { gap: 9px; padding: 12px; }
  .heading-copy strong { font-size: 15px; }
  .heading-copy small { font-size: 12px; }
  .evidence-body { padding: 0 8px 10px; }
  .group-heading { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: 3px 8px; padding: 10px; }
  .group-heading > .step-id { align-self: start; grid-row: 1 / 3; }
  .group-heading > .group-meta { grid-column: 2; justify-content: flex-start; }
  .group-heading > .chevron { grid-column: 3; grid-row: 1 / 3; }
  .group-body { padding: 10px 8px; }
}
</style>
