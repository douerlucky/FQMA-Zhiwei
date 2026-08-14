<template>
  <section class="import-page">
    <header class="page-header">
      <div>
        <h1>数据导入</h1>
        <p>上传 CSV，预览数据与列类型，配置映射后通过后端连接直接写入 MySQL、PostgreSQL 或 Neo4j。</p>
      </div>
    </header>

    <div class="import-workspace">
      <!-- ── 步骤指示器 ── -->
      <nav class="step-indicator" aria-label="导入步骤">
        <button
          v-for="(step, idx) in steps"
          :key="idx"
          type="button"
          :class="{ active: currentStep === idx, done: currentStep > idx }"
          :disabled="currentStep < idx && !canSkipTo(idx)"
          @click="goToStep(idx)"
        >
          <span class="step-dot">{{ currentStep > idx ? '✓' : idx + 1 }}</span>
          <span class="step-label">{{ step }}</span>
        </button>
      </nav>

      <!-- ── 步骤 1：配置目标 ── -->
      <form v-show="currentStep === 0" class="import-form" @submit.prevent="goToStep(1)">
        <section class="form-section">
          <span class="step-number">01</span>
          <div class="field-content">
            <label>选择数据库类型</label>
            <div class="engine-options">
              <button
                v-for="engine in engines"
                :key="engine"
                type="button"
                :class="{ active: form.engine === engine }"
                @click="selectEngine(engine)"
              >
                <strong>{{ engine }}</strong>
                <small>{{ engineDescription(engine) }}</small>
              </button>
            </div>
          </div>
        </section>

        <section class="form-section">
          <span class="step-number">02</span>
          <div class="field-content two-columns">
            <div class="field">
              <label for="database">真实数据库</label>
              <select
                id="database"
                v-model="form.database"
                required
                :disabled="isLoadingDatabases"
              >
                <option value="" disabled>
                  {{ isLoadingDatabases ? "正在读取…" : "请选择数据库" }}
                </option>
                <option v-for="database in databaseOptions" :key="database">
                  {{ database }}
                </option>
              </select>
              <small v-if="databaseError" class="field-error">
                {{ databaseError }}
              </small>
            </div>
            <div class="field">
              <label for="target-name">{{ targetLabel }}</label>
              <input
                id="target-name"
                v-model.trim="form.target_name"
                required
                pattern="[A-Za-z_][A-Za-z0-9_]*"
                :placeholder="targetPlaceholder"
              />
              <small>仅支持字母、数字和下划线，不能以数字开头。</small>
            </div>
          </div>
        </section>

        <section class="form-section">
          <span class="step-number">03</span>
          <div class="field-content">
            <label>导入方式</label>
            <div class="mode-options">
              <label>
                <input v-model="form.mode" type="radio" value="append" />
                <span>
                  <strong>追加数据</strong>
                  <small>保留原有表/节点，在后面增加新数据。</small>
                </span>
              </label>
              <label class="danger-mode">
                <input v-model="form.mode" type="radio" value="replace" />
                <span>
                  <strong>覆盖重建</strong>
                  <small>删除同名表或同名节点标签后重新导入。</small>
                </span>
              </label>
            </div>
          </div>
        </section>

        <div class="step-actions">
          <span></span>
          <button type="submit" class="primary" :disabled="!step1Ready">
            下一步：上传 CSV →
          </button>
        </div>
      </form>

      <!-- ── 步骤 2：上传预览 ── -->
      <div v-show="currentStep === 1" class="import-form">
        <section class="form-section">
          <span class="step-number">04</span>
          <div class="field-content">
            <label for="csv-file">上传 CSV 文件</label>
            <label class="file-picker" for="csv-file">
              <input
                id="csv-file"
                type="file"
                accept=".csv,text/csv"
                @change="handleFileChange"
              />
              <span>⇧</span>
              <strong>{{ selectedFile?.name || "选择 CSV 文件" }}</strong>
              <small>
                {{
                  selectedFile
                    ? formatFileSize(selectedFile.size)
                    : "首行必须是字段名，UTF-8 编码，最大 20 MB"
                }}
              </small>
            </label>
            <!-- 上传进度条 -->
            <div v-if="previewProgress > 0 && previewProgress < 100" class="progress-wrap">
              <div class="progress-bar">
                <div class="progress-fill" :style="{ width: previewProgress + '%' }"></div>
              </div>
              <small>正在解析预览… {{ previewProgress }}%</small>
            </div>
          </div>
        </section>

        <!-- 预览面板 -->
        <section v-if="previewData" class="form-section preview-section">
          <span class="step-number">🔍</span>
          <div class="field-content">
            <label>CSV 预览
              <small>（共 {{ previewData.total_rows.toLocaleString("zh-CN") }} 行，{{ previewData.columns.length }} 列）</small>
            </label>
            <div class="preview-table-wrap">
              <table class="preview-table">
                <thead>
                  <tr>
                    <th v-for="col in previewData.columns" :key="col">
                      <span class="col-name">{{ col }}</span>
                      <small class="col-type">{{ previewData.inferred_types[col] || "TEXT" }}</small>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, ri) in previewData.sample_rows" :key="ri">
                    <td v-for="col in previewData.columns" :key="col">
                      {{ row[col] ?? "" }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <div class="step-actions">
          <button type="button" class="secondary" @click="goToStep(0)">← 上一步</button>
          <button
            type="button"
            class="primary"
            :disabled="!previewData"
            @click="goToStep(2)"
          >
            下一步：配置列映射 →
          </button>
        </div>
      </div>

      <!-- ── 步骤 3：列映射配置 ── -->
      <div v-show="currentStep === 2" class="import-form">
        <section class="form-section">
          <span class="step-number">05</span>
          <div class="field-content">
            <label>列映射配置
              <small>修改列名、数据类型、或禁用不需要的列。</small>
            </label>
            <div class="column-mapping-list">
              <div
                v-for="col in previewData?.columns || []"
                :key="col"
                class="column-mapping-row"
                :class="{ disabled: columnConfig[col]?.enabled === false }"
              >
                <label class="col-check" title="是否导入此列">
                  <input
                    type="checkbox"
                    :checked="columnConfig[col]?.enabled !== false"
                    @change="toggleColumn(col)"
                  />
                </label>
                <input
                  v-model="columnConfig[col].rename"
                  class="col-rename"
                  :disabled="columnConfig[col]?.enabled === false"
                  :title="'原列名：' + col"
                  placeholder="列名"
                />
                <select
                  v-model="columnConfig[col].type"
                  class="col-type-select"
                  :disabled="columnConfig[col]?.enabled === false"
                >
                  <option
                    v-for="type in columnTypeOptions"
                    :key="type"
                    :value="type"
                  >
                    {{ type }}
                  </option>
                </select>
              </div>
            </div>
            <div class="batch-actions">
              <button type="button" class="secondary" @click="setAllTypes('TEXT')">全部 TEXT</button>
              <button type="button" class="secondary" @click="resetColumnConfig">恢复默认</button>
            </div>
          </div>
        </section>

        <div class="step-actions">
          <button type="button" class="secondary" @click="goToStep(1)">← 上一步</button>
          <button type="button" class="primary" @click="goToStep(3)">
            下一步：确认导入 →
          </button>
        </div>
      </div>

      <!-- ── 步骤 4：确认并导入 ── -->
      <form v-show="currentStep === 3" class="import-form" @submit.prevent="submitImport">
        <section class="form-section">
          <span class="step-number">06</span>
          <div class="field-content">
            <label>确认导入配置</label>
            <div class="confirm-summary">
              <dl>
                <div><dt>数据库类型</dt><dd>{{ form.engine }}</dd></div>
                <div><dt>真实数据库</dt><dd>{{ form.database }}</dd></div>
                <div><dt>{{ targetLabel }}</dt><dd>{{ form.target_name }}</dd></div>
                <div><dt>导入方式</dt><dd>{{ form.mode === "append" ? "追加" : "覆盖重建" }}</dd></div>
                <div><dt>CSV 文件</dt><dd>{{ selectedFile?.name }}</dd></div>
                <div><dt>总行数</dt><dd>{{ previewData?.total_rows?.toLocaleString("zh-CN") || "—" }}</dd></div>
                <div><dt>有效列数</dt><dd>{{ enabledColumnCount }} / {{ previewData?.columns?.length || 0 }}</dd></div>
              </dl>
            </div>
          </div>
        </section>

        <!-- 导入进度条 -->
        <div v-if="uploadProgress > 0" class="progress-wrap" style="margin: 0 54px 16px">
          <div class="progress-bar">
            <div class="progress-fill" :style="{ width: uploadProgress + '%' }"></div>
          </div>
          <small>{{ isBusy ? "正在导入…" : "上传中…" }} {{ uploadProgress }}%</small>
        </div>

        <p v-if="pageError" class="notice error">{{ pageError }}</p>

        <div class="step-actions">
          <button type="button" class="secondary" @click="goToStep(2)" :disabled="isBusy">← 上一步</button>
          <button
            type="submit"
            class="primary"
            :disabled="isBusy || !canSubmit"
          >
            {{ isBusy ? "正在写入数据库…" : `导入到 ${form.engine}` }}
          </button>
        </div>
      </form>

      <!-- ── 右侧摘要面板 ── -->
      <aside class="import-summary">
        <h2>导入目标</h2>
        <dl>
          <div><dt>数据库类型</dt><dd>{{ form.engine }}</dd></div>
          <div><dt>真实数据库</dt><dd>{{ form.database || "未选择" }}</dd></div>
          <div><dt>{{ targetLabel }}</dt><dd>{{ form.target_name || "未填写" }}</dd></div>
          <div><dt>导入文件</dt><dd>{{ selectedFile?.name || "未选择" }}</dd></div>
          <div><dt>导入方式</dt><dd>{{ form.mode === "append" ? "追加" : "覆盖重建" }}</dd></div>
          <div v-if="previewData"><dt>数据预览</dt><dd>{{ previewData.total_rows.toLocaleString("zh-CN") }} 行 · {{ enabledColumnCount }} 列</dd></div>
        </dl>

        <div v-if="importResult" class="result-card">
          <strong>✓ 导入完成</strong>
          <span>{{ importResult.row_count.toLocaleString("zh-CN") }} 行数据</span>
          <span>{{ importResult.column_count }} 个字段</span>
          <small>{{ importResult.engine }} · {{ importResult.database }} · {{ importResult.target_name }}</small>
        </div>

        <RouterLink to="/admin/data" class="management-link">
          导入完成后前往数据源管理 →
        </RouterLink>
      </aside>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from "vue";
import axios from "axios";
import appConfig from "../../config.js";

const engines = ["MySQL", "PostgreSQL", "Neo4j"];
const databaseOptions = ref([]);
const selectedFile = ref(null);
const importResult = ref(null);
const pageError = ref("");
const databaseError = ref("");
const isBusy = ref(false);
const isLoadingDatabases = ref(false);
const previewData = ref(null);
const previewProgress = ref(0);
const uploadProgress = ref(0);
const currentStep = ref(0);
const steps = ["配置目标", "上传预览", "列映射", "确认导入"];
const columnTypeOptions = ["INTEGER", "REAL", "BOOLEAN", "DATE", "TEXT"];

const form = reactive({
  engine: "MySQL",
  database: "",
  target_name: "",
  mode: "append",
});

// 列配置：{ 原列名: { enabled: bool, rename: string, type: string } }
const columnConfig = reactive({});

function initColumnConfig() {
  if (!previewData.value?.columns) return;
  for (const col of previewData.value.columns) {
    if (!columnConfig[col]) {
      columnConfig[col] = {
        enabled: true,
        rename: col,
        type: previewData.value.inferred_types?.[col] || "TEXT",
      };
    }
  }
}

function toggleColumn(col) {
  if (columnConfig[col]) {
    columnConfig[col].enabled = !columnConfig[col].enabled;
  }
}

function setAllTypes(type) {
  for (const col of previewData.value?.columns || []) {
    if (columnConfig[col]) columnConfig[col].type = type;
  }
}

function resetColumnConfig() {
  if (!previewData.value?.columns) return;
  for (const col of previewData.value.columns) {
    columnConfig[col] = {
      enabled: true,
      rename: col,
      type: previewData.value.inferred_types?.[col] || "TEXT",
    };
  }
}

const enabledColumnCount = computed(() => {
  if (!previewData.value?.columns) return 0;
  return previewData.value.columns.filter(
    (col) => columnConfig[col]?.enabled !== false,
  ).length;
});

const targetLabel = computed(() =>
  form.engine === "Neo4j" ? "目标节点 Label" : "目标数据表名",
);
const targetPlaceholder = computed(() =>
  form.engine === "Neo4j" ? "例如 ImportedMicrobe" : "例如 imported_records",
);
const step1Ready = computed(
  () => form.database && form.target_name,
);
const canSubmit = computed(
  () => form.database && form.target_name && selectedFile.value && previewData.value,
);

function canSkipTo(step) {
  if (step === 0) return true;
  if (step === 1) return step1Ready.value;
  if (step === 2) return !!previewData.value;
  if (step === 3) return !!previewData.value;
  return false;
}

function goToStep(step) {
  if (step === currentStep.value) return;
  if (step > currentStep.value && !canSkipTo(step)) return;
  if (step === 3) initColumnConfig();
  currentStep.value = step;
  pageError.value = "";
}

function headers() {
  return {
    Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
  };
}

function engineDescription(engine) {
  if (engine === "Neo4j") return "CSV 每行创建一个节点";
  return "CSV 每行写入一条表记录";
}

function formatFileSize(size) {
  return size < 1024 * 1024
    ? `${(size / 1024).toFixed(1)} KB`
    : `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function suggestedTargetName(filename) {
  const stem = filename.replace(/\.[^.]+$/, "");
  let value = stem.replace(/[^A-Za-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
  if (!value || /^\d/.test(value)) value = `imported_${value || "data"}`;
  return value.slice(0, 63);
}

async function loadDatabaseOptions() {
  isLoadingDatabases.value = true;
  databaseError.value = "";
  form.database = "";
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/database-options`,
      { params: { engine: form.engine }, headers: headers() },
    );
    databaseOptions.value = data.items || [];
    form.database = databaseOptions.value[0] || "";
  } catch (error) {
    databaseOptions.value = [];
    databaseError.value =
      error.response?.data?.error || `无法连接 ${form.engine} 服务。`;
  } finally {
    isLoadingDatabases.value = false;
  }
}

async function selectEngine(engine) {
  form.engine = engine;
  importResult.value = null;
  previewData.value = null;
  selectedFile.value = null;
  currentStep.value = 0;
  await loadDatabaseOptions();
}

async function handleFileChange(event) {
  selectedFile.value = event.target.files?.[0] || null;
  importResult.value = null;
  previewData.value = null;
  previewProgress.value = 0;
  if (selectedFile.value && !form.target_name) {
    form.target_name = suggestedTargetName(selectedFile.value.name);
  }

  // 上传后自动预览
  if (!selectedFile.value) return;
  pageError.value = "";
  previewProgress.value = 10;
  try {
    const payload = new FormData();
    payload.append("file", selectedFile.value);

    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/database-imports/preview`,
      payload,
      {
        headers: headers(),
        onUploadProgress: (event) => {
          // 上传阶段占前 60%，解析阶段在拿到响应后补到 100%
          previewProgress.value = Math.round(10 + (event.loaded / event.total) * 50);
        },
      },
    );
    previewProgress.value = 100;
    previewData.value = data;
    initColumnConfig();
  } catch (error) {
    previewProgress.value = 0;
    pageError.value = error.response?.data?.error || "CSV 预览失败。";
  }
}

async function submitImport() {
  if (!canSubmit.value) return;
  if (
    form.mode === "replace" &&
    !window.confirm(
      `覆盖模式会先删除「${form.target_name}」的原有数据，确定继续吗？`,
    )
  )
    return;

  isBusy.value = true;
  pageError.value = "";
  importResult.value = null;
  uploadProgress.value = 0;

  // 构造列映射参数
  const columnTypes = {};
  const columnRename = {};
  const skipColumns = [];
  for (const col of previewData.value.columns || []) {
    const cfg = columnConfig[col];
    if (!cfg || cfg.enabled === false) {
      skipColumns.push(col);
      continue;
    }
    if (cfg.type && cfg.type !== "TEXT") {
      columnTypes[col] = cfg.type;
    }
    if (cfg.rename && cfg.rename !== col) {
      columnRename[col] = cfg.rename;
    }
  }

  try {
    const payload = new FormData();
    payload.append("engine", form.engine);
    payload.append("database", form.database);
    payload.append("target_name", form.target_name);
    payload.append("mode", form.mode);
    payload.append("file", selectedFile.value);
    if (Object.keys(columnTypes).length) {
      payload.append("column_types", JSON.stringify(columnTypes));
    }
    if (Object.keys(columnRename).length) {
      payload.append("column_rename", JSON.stringify(columnRename));
    }
    if (skipColumns.length) {
      payload.append("skip_columns", JSON.stringify(skipColumns));
    }

    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/database-imports`,
      payload,
      {
        headers: headers(),
        onUploadProgress: (event) => {
          uploadProgress.value = Math.round(
            (event.loaded / event.total) * 100,
          );
        },
      },
    );
    uploadProgress.value = 100;
    importResult.value = data;
  } catch (error) {
    uploadProgress.value = 0;
    pageError.value = error.response?.data?.error || "数据导入失败。";
  } finally {
    isBusy.value = false;
  }
}

onMounted(loadDatabaseOptions);
</script>

<style scoped>
.import-page {
  padding: 32px 38px;
}
.page-header {
  margin-bottom: 24px;
}
.eyebrow {
  margin: 0;
  color: #4c7de5;
  font-size: 12px;
  font-weight: 800;
  letter-spacing: 0.13em;
}
.page-header h1 {
  margin: 8px 0;
  font-size: 31px;
}
.page-header p:not(.eyebrow) {
  margin: 0;
  color: var(--muted);
}
.import-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 310px;
  gap: 20px;
  max-width: 1120px;
}

/* ── 步骤指示器 ── */
.step-indicator {
  grid-column: 1 / -1;
  display: flex;
  gap: 0;
  border: 1px solid var(--line);
  border-radius: 14px;
  overflow: hidden;
  background: var(--surface-solid);
}
.step-indicator button {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 14px 10px;
  border: 0;
  border-right: 1px solid var(--line);
  background: transparent;
  color: var(--muted-2);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  transition: 0.2s;
}
.step-indicator button:last-child {
  border-right: 0;
}
.step-indicator button.active {
  background: #eaf1ff;
  color: #2465e2;
}
.step-indicator button.done {
  color: #16815b;
}
.step-indicator button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.step-dot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #e4eaf5;
  color: #6e7f9c;
  font-size: 11px;
  font-weight: 800;
}
.step-indicator button.active .step-dot {
  background: #3d7dff;
  color: #fff;
}
.step-indicator button.done .step-dot {
  background: #e7f8f0;
  color: #16815b;
}

.import-form,
.import-summary {
  border: 1px solid var(--line);
  border-radius: 18px;
  background: var(--surface-solid);
  box-shadow: var(--shadow-soft);
}
.import-form {
  padding: 8px 24px 24px;
}
.form-section {
  display: grid;
  grid-template-columns: 42px minmax(0, 1fr);
  gap: 12px;
  padding: 22px 0;
  border-bottom: 1px solid var(--line);
}
.step-number {
  color: #6f91d8;
  font-size: 12px;
  font-weight: 800;
}
.field-content,
.field {
  display: grid;
  gap: 10px;
}
.field-content > label,
.field > label {
  color: var(--text);
  font-size: 13px;
  font-weight: 800;
}
.field-content > label small {
  color: var(--muted);
  font-weight: 400;
}
.two-columns {
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
.field input,
.field select {
  width: 100%;
  height: 40px;
  padding: 0 11px;
  border: 1px solid #cbd7ea;
  border-radius: 9px;
  outline: none;
  background: #fff;
  color: var(--text);
  box-sizing: border-box;
}
.field small {
  color: var(--muted);
  font-size: 11px;
}
.field .field-error {
  color: #bd4c59;
}
.engine-options,
.mode-options {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.engine-options button,
.mode-options label {
  display: grid;
  gap: 4px;
  padding: 13px;
  border: 1px solid #d4deed;
  border-radius: 10px;
  background: #fbfdff;
  color: var(--text);
  text-align: left;
  cursor: pointer;
}
.engine-options button.active {
  border-color: #75a0f5;
  background: #eaf1ff;
  color: #2465e2;
}
.engine-options small,
.mode-options small {
  color: var(--muted);
  font-size: 10px;
  line-height: 1.5;
}
.mode-options {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
.mode-options label {
  grid-template-columns: 18px minmax(0, 1fr);
}
.mode-options span {
  display: grid;
  gap: 4px;
}
.danger-mode:has(input:checked) {
  border-color: #df8992;
  background: #fff3f3;
}
.file-picker {
  display: grid;
  place-items: center;
  gap: 6px;
  padding: 24px;
  border: 1px dashed #91afe8;
  border-radius: 11px;
  background: #f7faff;
  text-align: center;
  cursor: pointer;
}
.file-picker input {
  display: none;
}
.file-picker > span {
  color: #4d7edf;
  font-size: 25px;
}
.file-picker small {
  color: var(--muted);
  font-size: 11px;
}

/* ── 进度条 ── */
.progress-wrap {
  margin-top: 10px;
  display: grid;
  gap: 5px;
}
.progress-wrap small {
  color: var(--muted);
  font-size: 11px;
}
.progress-bar {
  width: 100%;
  height: 6px;
  border-radius: 3px;
  background: #e4eaf5;
  overflow: hidden;
}
.progress-fill {
  height: 100%;
  border-radius: 3px;
  background: #3d7dff;
  transition: width 0.3s;
}

/* ── 预览表格 ── */
.preview-section .field-content {
  overflow: hidden;
}
.preview-table-wrap {
  overflow-x: auto;
  border: 1px solid #dce6f5;
  border-radius: 10px;
}
.preview-table {
  width: max-content;
  min-width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.preview-table th,
.preview-table td {
  padding: 8px 12px;
  text-align: left;
  white-space: nowrap;
  border-bottom: 1px solid #eef2f8;
}
.preview-table th {
  background: #f7faff;
  color: var(--text);
  font-weight: 700;
}
.preview-table td {
  color: var(--muted);
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.col-name {
  display: block;
}
.col-type {
  display: block;
  color: #5e8df0;
  font-size: 10px;
  font-weight: 400;
}

/* ── 列映射配置 ── */
.column-mapping-list {
  display: grid;
  gap: 5px;
  max-height: 360px;
  overflow-y: auto;
}
.column-mapping-row {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr) 110px;
  gap: 6px;
  align-items: center;
  padding: 4px 0;
}
.column-mapping-row.disabled {
  opacity: 0.45;
}
.col-check {
  display: grid;
  place-items: center;
}
.col-rename,
.col-type-select {
  height: 30px;
  padding: 0 8px;
  border: 1px solid #cbd8f1;
  border-radius: 7px;
  font: inherit;
  font-size: 12px;
  outline: none;
  background: var(--surface-solid);
  color: var(--text);
  box-sizing: border-box;
}
.col-type-select {
  width: 100%;
}
.col-rename:focus,
.col-type-select:focus {
  border-color: #75a0f5;
  box-shadow: 0 0 0 2px rgba(61, 125, 255, 0.12);
}
.batch-actions {
  display: flex;
  gap: 6px;
  margin-top: 8px;
}

/* ── 步骤操作栏 ── */
.step-actions {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  margin: 20px 0 0 54px;
}

/* ── 确认摘要 ── */
.confirm-summary dl {
  display: grid;
  gap: 0;
  margin: 0;
}
.confirm-summary dl div {
  display: grid;
  gap: 4px;
  padding: 10px 0;
  border-bottom: 1px solid var(--line);
}
.confirm-summary dt {
  color: var(--muted);
  font-size: 11px;
}
.confirm-summary dd {
  overflow-wrap: anywhere;
  margin: 0;
  color: var(--text);
  font-size: 13px;
  font-weight: 700;
}

.notice {
  margin: 16px 0 0 54px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12px;
}
.notice.error {
  background: #fff0f0;
  color: #bd4c59;
}
.import-summary {
  align-self: start;
  padding: 22px;
}
.import-summary h2 {
  margin: 8px 0 18px;
  font-size: 19px;
}
.import-summary dl {
  display: grid;
  gap: 0;
  margin: 0;
}
.import-summary dl div {
  display: grid;
  gap: 4px;
  padding: 12px 0;
  border-bottom: 1px solid var(--line);
}
.import-summary dt {
  color: var(--muted);
  font-size: 11px;
}
.import-summary dd {
  overflow-wrap: anywhere;
  margin: 0;
  color: var(--text);
  font-size: 13px;
  font-weight: 700;
}
.result-card {
  display: grid;
  gap: 5px;
  margin-top: 18px;
  padding: 14px;
  border-radius: 10px;
  background: #e7f8f0;
  color: #16815b;
}
.result-card span,
.result-card small {
  font-size: 11px;
}
.management-link {
  display: block;
  margin-top: 18px;
  color: #3d72d9;
  font-size: 12px;
  font-weight: 700;
  text-decoration: none;
}

/* ── 复用按钮样式 ── */
.primary,
.secondary {
  min-height: 36px;
  padding: 0 16px;
  border-radius: 9px;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
}
.primary {
  border: 1px solid #3d7dff;
  background: #3d7dff;
  color: #fff;
}
.secondary {
  border: 1px solid #b9c9e8;
  background: var(--surface-solid);
  color: #416bc2;
}
button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
@media (max-width: 850px) {
  .import-page {
    padding: 24px;
  }
  .import-workspace,
  .two-columns {
    grid-template-columns: 1fr;
  }
  .engine-options {
    grid-template-columns: 1fr;
  }
  .step-indicator {
    flex-wrap: wrap;
  }
  .step-indicator button {
    flex: 1 1 50%;
  }
}
</style>
