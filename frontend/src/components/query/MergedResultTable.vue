<script setup>
import { computed } from 'vue'
import { marked } from 'marked'
import ResultDataTable from './ResultDataTable.vue'
import { readResultCsv } from '../../utils/readResultCsv.js'

const props = defineProps({ csv: String, markdown: String })
defineEmits(['download'])
const table = computed(() => {
  const csvTable = readResultCsv(props.csv)
  if (csvTable) return csvTable
  const token = marked.lexer(props.markdown || '').find(item => item.type === 'table')
  if (!token) return null
  const text = cell => cell.text.replace(/<br\s*\/?\s*>/gi, '\n')
  return { columns: token.header.map(text), rows: token.rows.map(row => row.map(text)) }
})
</script>

<template>
  <section class="merged-table-section" aria-label="联合汇总表">
    <header class="merged-table-header">
      <div class="merged-heading">
        <h3>联合汇总表</h3><span v-if="table">{{ table.rows.length }} 行 · {{ table.columns.length }} 列</span>
      </div>
      <button v-if="csv" type="button" class="download-btn" @click="$emit('download')">
        <svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.65" aria-hidden="true"><path d="M10 2.5v9m-3.5-3.6L10 11.5l3.5-3.6M3.5 12.5v3.8h13v-3.8" /></svg>
        下载 CSV
      </button>
    </header>
    <ResultDataTable v-if="table" :columns="table.columns" :rows="table.rows" blank-as-dash label="联合汇总表" />
    <slot v-else />
  </section>
</template>

<style scoped>
.merged-table-header { margin-bottom: 12px; }
.merged-heading { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 10px; }
.merged-heading h3 { color: var(--text); font-size: 16px; line-height: 1.5; }
.merged-heading span { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.download-btn { display: inline-flex; gap: 6px; align-items: center; white-space: nowrap; color: var(--dataset-accent); font-weight: 600; cursor: pointer; }
.download-btn:focus-visible { outline: 2px solid var(--dataset-accent); outline-offset: 2px; }
</style>
