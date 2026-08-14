<template>
  <nav v-if="totalPages > 1" class="paginator" aria-label="列表分页">
    <span class="paginator-info">共 {{ total }} 条，第 {{ modelValue }} / {{ totalPages }} 页</span>
    <div class="paginator-actions">
      <button
        class="secondary"
        :disabled="modelValue <= 1"
        @click="go(modelValue - 1)"
      >
        ‹ 上一页
      </button>
      <button
        class="secondary"
        :disabled="modelValue >= totalPages"
        @click="go(modelValue + 1)"
      >
        下一页 ›
      </button>
    </div>
  </nav>
</template>

<script setup>
import { computed } from "vue";

const props = defineProps({
  modelValue: { type: Number, required: true },
  total: { type: Number, required: true },
  pageSize: { type: Number, default: 15 },
});

const emit = defineEmits(["update:modelValue"]);

const totalPages = computed(() => Math.max(1, Math.ceil(props.total / props.pageSize)));

function go(page) {
  if (page >= 1 && page <= totalPages.value) {
    emit("update:modelValue", page);
  }
}
</script>

<style scoped>
.paginator {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-top: 1px solid var(--line);
  flex-wrap: wrap;
}
.paginator-info {
  color: var(--muted);
  font-size: 11px;
  white-space: nowrap;
}
.paginator-actions {
  display: flex;
  gap: 6px;
}
.secondary {
  min-height: 28px;
  padding: 0 10px;
  border: 1px solid #b9c9e8;
  border-radius: 7px;
  background: var(--surface-solid);
  color: #416bc2;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
}
.secondary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.secondary:hover:not(:disabled) {
  background: #eef3ff;
}
</style>
