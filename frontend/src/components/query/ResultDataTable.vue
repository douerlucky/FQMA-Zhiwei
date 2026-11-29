<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  columns: { type: Array, required: true },
  rows: { type: Array, required: true },
  label: { type: String, required: true },
  blankAsDash: Boolean,
  emptyLabel: { type: String, default: '本步未返回记录' },
})

const fieldLabels = {
  source_identity: '起点名称', target_identity: '终点名称', relationship_type: '关系类型',
  association_type: '关联类型', microbiota_name: '微生物名称', gene_symbol: '基因符号',
  pathway_id: '通路编号', pathway_name: '通路名称', pathway_title: '通路名称',
  host_type: '研究宿主', microbiota_gene_host_type: '研究宿主', gene_host_type: '宿主',
  annotation_host_type: '注释宿主', evidence_reference: '证据文献编号',
  evidence_id: '证据文献编号', microbiota_gene_evidence: '证据文献编号',
  microbiota_gene_alteration: '表达变化方向', expression_change: '表达变化方向',
  microbiota_gene_index: '记录编号', result_index: '记录编号', record_id: '记录编号',
  pvalue: 'P 值', p_value: 'P 值', condition: '实验条件', phenotype: '表型',
}
function labelFor(column) {
  return fieldLabels[String(column).toLowerCase()] || column
}
function cell(row, column, index) {
  if (Array.isArray(row)) return row[index]
  if (row !== null && typeof row === 'object') return row[column]
  return index === 0 ? row : null
}
function cellText(value) {
  if (value == null || (props.blankAsDash && value === '')) return '—'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
function isLong(text) {
  return text.length > 64 || text.includes('\n')
}

const pageSize = 50
const limit = ref(pageSize)
const expandedCells = ref(new Set())
watch(() => props.rows, () => {
  limit.value = pageSize
  expandedCells.value = new Set()
})
function toggle(key) {
  if (expandedCells.value.has(key)) expandedCells.value.delete(key)
  else expandedCells.value.add(key)
}
const visibleRows = computed(() => props.rows.slice(0, limit.value).map((row, i) =>
  props.columns.map((column, j) => {
    const value = cell(row, column, j)
    const text = cellText(value)
    return { key: i + '-' + j, text, missing: value == null, long: isLong(text) }
  })
))
// Reserve space for descriptions while keeping compact columns in the same viewport.
const widths = computed(() => props.columns.map((column, index) => {
  const lengths = props.rows.slice(0, 50).map(row => cellText(cell(row, column, index)).length)
  const max = Math.max(String(labelFor(column)).length, ...lengths)
  return max > 45 ? 228 : max > 18 ? 168 : max > 9 ? 104 : 74
}))
const totalWidth = computed(() => widths.value.reduce((sum, value) => sum + value, 0))
</script>

<template>
  <div v-if="rows.length && columns.length" class="data-table-container">
    <div class="data-table-viewport" tabindex="0" role="region" :aria-label="label">
      <table class="query-data-table" :aria-label="label" :style="{ minWidth: totalWidth + 'px' }">
        <colgroup><col v-for="(width, i) in widths" :key="i" :style="{ width: 100 * width / totalWidth + '%' }"></colgroup>
        <thead><tr>
          <th v-for="(column, i) in columns" :key="i" scope="col" :title="String(column)" :data-column="column">{{ labelFor(column) }}</th>
        </tr></thead>
        <tbody><tr v-for="(row, i) in visibleRows" :key="i">
          <td v-for="(item, j) in row" :key="item.key" :data-null="item.missing ? 'true' : undefined">
            <button v-if="item.long" type="button" class="cell-expand"
              :aria-label="(expandedCells.has(item.key) ? '收起' : '展开') + labelFor(columns[j]) + '全文，第 ' + (i + 1) + ' 行'"
              :aria-expanded="expandedCells.has(item.key)" @click="toggle(item.key)">
              <span class="cell-text">{{ item.text }}</span>
              <svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true"><path d="m4 6 4 4 4-4" /></svg>
            </button>
            <span v-else>{{ item.text }}</span>
          </td>
        </tr></tbody>
      </table>
    </div>
    <button v-if="limit < rows.length" class="table-more" type="button" @click="limit += pageSize">显示更多记录（{{ visibleRows.length }} / {{ rows.length }}）</button>
  </div>
  <p v-else class="table-empty">{{ emptyLabel }}</p>
</template>

<style scoped>
.data-table-container, .data-table-viewport { max-width: 100%; min-width: 0; }
.data-table-viewport { overflow: auto; max-height: min(55vh, 34rem); border: 1px solid var(--line); border-radius: 12px; background: var(--surface-solid); scrollbar-width: thin; }
.query-data-table { width: 100%; table-layout: fixed; border-spacing: 0; border-collapse: separate; color: var(--text); font-size: 13px; line-height: 1.55; text-align: left; }
th, td { padding: 9px 12px; overflow-wrap: anywhere; border-bottom: 1px solid var(--line); vertical-align: top; }
th { position: sticky; top: 0; z-index: 1; color: var(--muted); background: var(--surface-soft); font-size: 12px; font-weight: 650; }
td { white-space: pre-wrap; }
tbody tr:last-child td { border-bottom: 0; }
tbody tr:hover { background: color-mix(in srgb, var(--dataset-accent) 4%, var(--surface-solid)); }
td[data-null] { color: var(--muted); }
.cell-expand { display: flex; width: 100%; align-items: flex-start; gap: 5px; padding: 0; border: 0; text-align: left; color: inherit; background: transparent; font: inherit; cursor: pointer; }
.cell-text { flex: 1; min-width: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.cell-expand[aria-expanded="false"] .cell-text { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.cell-expand svg { flex: none; margin-top: 3px; stroke: var(--dataset-accent); stroke-width: 1.7; fill: none; }
.cell-expand[aria-expanded="true"] svg { transform: rotate(180deg); }
.table-more { margin-top: 7px; border: none; background: transparent; color: var(--dataset-accent); font: inherit; font-size: 13px; cursor: pointer; }
:focus-visible { outline: 2px solid var(--dataset-accent); outline-offset: -2px; }
.table-empty { margin: 0; padding: 12px; background: var(--surface-soft); border-radius: 10px; color: var(--muted); font-size: 13px; }
@media (max-width: 640px) { th, td { padding: 8px 10px; } }
</style>
