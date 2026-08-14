<template>
  <section class="mapping-page">
    <header class="page-header">
      <div>
        <h1>智能化映射</h1>
        <p>
          管理关系数据库的 R2RML / Turtle 映射；Neo4j
          使用原生图模式直接编译查询。
        </p>
      </div>
      <div class="header-actions">
        <button
          type="button"
          class="generator-button header-button"
          :disabled="generatorPreparing"
          @click="openGeneratorModal"
        >
          {{ generatorPreparing ? "正在读取数据源…" : "✦ 智能化映射" }}
        </button>
        <button
          type="button"
          class="secondary header-button"
          @click="openCreateMapping"
        >
          ＋ 新建映射
        </button>
        <label class="primary header-button import-button">
          <input
            ref="mappingFileInput"
            type="file"
            accept=".ttl"
            @change="prepareMappingUpload"
          />
          ⇧ 导入映射文件
        </label>
      </div>
    </header>

    <div v-if="pageError" class="notice error">{{ pageError }}</div>
    <div v-if="successMessage" class="notice success">{{ successMessage }}</div>

    <div class="mapping-workspace">
      <aside class="mapping-list-panel">
        <div class="panel-title">
          <strong>映射列表</strong><span>{{ mappings.length }} 个</span>
        </div>
        <div class="search-bar">
          <input
            v-model.trim="mappingSearch"
            placeholder="搜索映射名称…"
            aria-label="搜索映射"
          />
          <select v-model="mappingFilterDataset" aria-label="数据源过滤">
            <option value="">全部数据源</option>
            <option
              v-for="dataset in datasets"
              :key="dataset.id"
              :value="dataset.id"
            >
              {{ dataset.name }}
            </option>
          </select>
          <select v-model="mappingFilterEngine" aria-label="引擎过滤">
            <option value="">全部引擎</option>
            <option value="MySQL">MySQL</option>
            <option value="PostgreSQL">PostgreSQL</option>
          </select>
        </div>

        <!-- 新建和导入共用表单；导入时额外保存用户选择的 TTL 文件。 -->
        <div v-if="showMappingForm && !editingMapping" class="inline-form">
          <input v-model="mappingForm.name" placeholder="映射名称" />
          <label class="form-field">
            <span>数据源</span>
            <select
              v-model="mappingForm.dataset_id"
              @change="handleTargetDatasetChange(mappingForm.dataset_id)"
            >
              <option
                v-for="dataset in datasets"
                :key="dataset.id"
                :value="dataset.id"
              >
                {{ dataset.name }}
              </option>
            </select>
          </label>
          <label class="form-field">
            <span>源本体名称</span>
            <select v-model="mappingForm.ontology_id">
              <option
                v-for="ontology in ontologies"
                :key="ontology.id"
                :value="ontology.id"
              >
                {{ ontology.dataset_name }} · {{ ontology.name }}
              </option>
            </select>
          </label>
          <label class="form-field">
            <span>映射数据库</span>
            <select v-model="mappingForm.source_key">
              <option
                v-for="database in targetDatabases"
                :key="database.source_key"
                :value="database.source_key"
              >
                {{ database.engine }} · {{ database.name }}（{{
                  database.database
                }}）
              </option>
            </select>
          </label>
          <div class="readonly-fields">
            <span
              >数据库类型：{{ selectedFormDatabase?.engine || "未选择" }}</span
            >
            <span>映射格式：R2RML / Turtle</span>
          </div>
          <div class="form-actions">
            <button type="button" class="secondary" @click="closeMappingForm">
              取消
            </button>
            <button
              type="button"
              class="primary"
              :disabled="isBusy"
              @click="saveMappingMetadata"
            >
              {{ isImportMode ? "导入" : "创建" }}
            </button>
          </div>
        </div>

        <section
          v-for="datasetGroup in filteredMappingGroups"
          :key="datasetGroup.datasetId"
          class="mapping-dataset-group"
        >
          <p>{{ datasetGroup.datasetName }}</p>
          <section
            v-for="sourceGroup in datasetGroup.sources"
            :key="sourceGroup.sourceId"
            class="mapping-source-group"
          >
            <small>{{ sourceGroup.engine }} · {{ sourceGroup.source }}</small>
            <div
              v-for="mapping in sourceGroup.items"
              :key="mapping.id"
              class="mapping-row-group"
            >
              <div class="mapping-row">
                <button
                  class="mapping-item"
                  :class="{ active: selectedId === mapping.id }"
                  type="button"
                  @click="selectMapping(mapping.id)"
                >
                  <span class="mapping-icon">⇄</span>
                  <span>
                    <strong>{{ mapping.name }}</strong>
                    <small
                      >{{ mapping.ontology_name }} →
                      {{ mapping.database }}
                      <em v-if="mapping.active" class="active-label"
                        >当前生效</em
                      ></small
                    >
                  </span>
                </button>
                <button
                  type="button"
                  class="runtime-toggle"
                  :class="{ enabled: mapping.active }"
                  role="switch"
                  :aria-checked="mapping.active"
                  :aria-label="mapping.active ? '停用 Mapping' : '启用 Mapping'"
                  :title="
                    mapping.active
                      ? mapping.kind === 'built_in'
                        ? '停用该基线分卷（每个关系库至少保留一项）'
                        : '停用并回退内置基线'
                      : '启用为当前数据库 Mapping'
                  "
                  :disabled="mappingToggleDisabled(mapping)"
                  @click="toggleMappingActive(mapping)"
                >
                  <span></span>
                </button>
                <button
                  class="row-action"
                  type="button"
                  title="编辑映射信息"
                  @click="openEditMapping(mapping)"
                >
                  ✎
                </button>
                <button
                  class="row-action danger"
                  type="button"
                  title="删除映射"
                  @click="deleteMapping(mapping)"
                >
                  ×
                </button>
              </div>

              <!-- 与数据源管理一致：编辑表单只在当前 Mapping 下方展开。 -->
              <div
                v-if="
                  showMappingForm &&
                  editingMapping &&
                  mappingForm.id === mapping.id
                "
                class="inline-form"
              >
                <input v-model="mappingForm.name" placeholder="映射名称" />
                <label class="form-field">
                  <span>数据源</span>
                  <select
                    v-model="mappingForm.dataset_id"
                    @change="handleTargetDatasetChange(mappingForm.dataset_id)"
                  >
                    <option
                      v-for="dataset in datasets"
                      :key="dataset.id"
                      :value="dataset.id"
                    >
                      {{ dataset.name }}
                    </option>
                  </select>
                </label>
                <label class="form-field">
                  <span>源本体名称</span>
                  <select v-model="mappingForm.ontology_id">
                    <option
                      v-for="ontology in ontologies"
                      :key="ontology.id"
                      :value="ontology.id"
                    >
                      {{ ontology.dataset_name }} · {{ ontology.name }}
                    </option>
                  </select>
                </label>
                <label class="form-field">
                  <span>映射数据库</span>
                  <select v-model="mappingForm.source_key">
                    <option
                      v-for="database in targetDatabases"
                      :key="database.source_key"
                      :value="database.source_key"
                    >
                      {{ database.engine }} · {{ database.name }}（{{
                        database.database
                      }}）
                    </option>
                  </select>
                </label>
                <div class="readonly-fields">
                  <span
                    >数据库类型：{{
                      selectedFormDatabase?.engine || "未选择"
                    }}</span
                  >
                  <span>映射格式：R2RML / Turtle</span>
                </div>
                <div class="form-actions">
                  <button
                    type="button"
                    class="secondary"
                    @click="closeMappingForm"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    class="primary"
                    :disabled="isBusy"
                    @click="saveMappingMetadata"
                  >
                    保存
                  </button>
                </div>
              </div>
            </div>
          </section>
        </section>
        <p v-if="!mappings.length" class="empty-list">暂无映射文件。</p>
        <p
          v-else-if="mappings.length && !filteredMappingGroups.length"
          class="empty-list"
        >
          没有匹配的映射文件。
        </p>
      </aside>

      <main class="editor-panel">
        <template v-if="selectedMapping">
          <header class="mapping-header">
            <div>
              <p>语义映射路径</p>
              <h2>
                {{ selectedMapping.dataset_name }} <span>→</span>
                {{ selectedMapping.ontology_name }} <span>→</span>
                {{ selectedMapping.source }}
              </h2>
              <small
                >{{ selectedMapping.name }} · {{ selectedMapping.filename }} ·
                {{ formatSize(selectedMapping.size) }}</small
              >
            </div>
            <button
              type="button"
              class="secondary metadata-button"
              @click="openEditMapping(selectedMapping)"
            >
              编辑映射信息
            </button>
          </header>

          <!-- 五项元数据共同说明 Mapping 的完整归属关系。 -->
          <div class="mapping-info">
            <article>
              <span>数据源</span><b>{{ selectedMapping.dataset_name }}</b>
            </article>
            <article>
              <span>源本体名称</span><b>{{ selectedMapping.ontology_name }}</b>
            </article>
            <article>
              <span>映射数据库</span
              ><b
                >{{ selectedMapping.source }}（{{
                  selectedMapping.database
                }}）</b
              >
            </article>
            <article>
              <span>数据库类型</span><b>{{ selectedMapping.engine }}</b>
            </article>
            <article>
              <span>映射格式</span><b>{{ selectedMapping.mapping_format }}</b>
            </article>
          </div>

          <!-- 只展示 TTL 中显式声明的 rr:tableName / rr:column，供管理员核验映射来源。 -->
          <section
            v-if="selectedMapping.source_bindings?.length"
            class="source-binding-section"
          >
            <div class="source-binding-head">
              <div>
                <h3>映射来源核验</h3>
                <p>
                  点击源表字段可打开只读数据预览；SQL 查询映射不伪造为实体表。
                </p>
                <p v-if="sourceBindingNamespace" class="source-binding-prefix">
                  <span>本体 URI 前缀：</span>
                  <code :title="sourceBindingNamespace">{{
                    sourceBindingNamespace
                  }}</code>
                </p>
              </div>
              <RouterLink
                class="source-database-link"
                :to="{
                  path: '/admin/data',
                  query: {
                    dataset: selectedMapping.dataset,
                    source: selectedMapping.source_key,
                  },
                }"
              >
                查看源数据库 →
              </RouterLink>
            </div>
            <div class="source-binding-list">
              <article
                v-for="binding in selectedMapping.source_bindings"
                :key="`${binding.source_table}.${binding.source_column}.${binding.ontology_predicate}`"
              >
                <RouterLink
                  v-if="binding.previewable"
                  class="source-binding-link"
                  :to="{
                    path: '/admin/data',
                    query: {
                      dataset: selectedMapping.dataset,
                      source: selectedMapping.source_key,
                      table: binding.source_table,
                    },
                  }"
                >
                  {{ binding.source_table }}<b>.</b>{{ binding.source_column }}
                </RouterLink>
                <span v-else class="source-binding-static">
                  {{ binding.source_description }} · {{ binding.source_column }}
                </span>
                <span class="binding-arrow">→</span>
                <code :title="binding.ontology_predicate">{{
                  sourceBindingPredicateLabel(binding.ontology_predicate)
                }}</code>
              </article>
            </div>
          </section>

          <div class="editor-toolbar">
            <span v-if="isDirty" class="dirty-dot">● 有未保存修改</span>
            <span v-else
              >最后更新：{{ formatTime(selectedMapping.updated_at) }}</span
            >
            <div class="toolbar-actions">
              <button
                class="secondary"
                :class="{ selected: viewMode === 'editor' }"
                type="button"
                @click="viewMode = 'editor'"
              >
                ✎ 代码编辑
              </button>
              <button
                class="secondary"
                :class="{ selected: viewMode === 'graph' }"
                :disabled="isDirty"
                title="图谱展示读取已经保存到文件的版本"
                type="button"
                @click="viewMode = 'graph'"
              >
                ◉ 映射图谱
              </button>
              <button
                class="secondary"
                type="button"
                :disabled="isBusy"
                @click="checkSyntax"
              >
                检查语法
              </button>
              <button
                class="primary"
                type="button"
                :disabled="isBusy || !isDirty"
                @click="saveMapping"
              >
                保存映射
              </button>
            </div>
          </div>
          <textarea
            v-if="viewMode === 'editor'"
            v-model="editorContent"
            class="mapping-editor"
            spellcheck="false"
            aria-label="映射文件编辑器"
          ></textarea>
          <MappingCytoscapeGraph v-else :mapping-id="selectedId" />
          <div
            v-if="validationMessage"
            class="notice"
            :class="validationOk ? 'success' : 'error'"
          >
            {{ validationMessage }}
          </div>
        </template>
        <div v-else class="editor-empty">请选择或新增一个映射文件。</div>
      </main>
    </div>

    <div
      v-if="showGeneratorModal"
      class="generator-mask"
      @click.self="closeGeneratorModal"
    >
      <section class="generator-modal" aria-labelledby="generator-title">
        <header class="generator-header">
          <div>
            <h2 id="generator-title">智能化生成映射</h2>
            <p>
              通过 MA4ROM 多智能体流程读取关系库
              Schema，完成模式识别和语义对齐，再生成并验证 R2RML。
            </p>
          </div>
          <button
            type="button"
            class="modal-close"
            :disabled="generatorRunning"
            @click="closeGeneratorModal"
          >
            ×
          </button>
        </header>

        <div class="generator-body">
          <div class="generator-form">
            <label class="form-field">
              <span>映射名称</span>
              <input
                v-model.trim="generatorForm.name"
                :disabled="generatorRunning"
                placeholder="例如 GMQA_Semantic_Mapping"
              />
            </label>
            <label class="form-field">
              <span>数据源</span>
              <select
                v-model="generatorForm.dataset_id"
                :disabled="generatorRunning"
                @change="handleGeneratorDatasetChange"
              >
                <option
                  v-for="dataset in datasets"
                  :key="dataset.id"
                  :value="dataset.id"
                >
                  {{ dataset.name }}
                </option>
              </select>
            </label>
            <label class="form-field">
              <span>映射源本体</span>
              <select
                v-model="generatorForm.ontology_id"
                :disabled="generatorRunning"
              >
                <option
                  v-for="ontology in generatorOntologies"
                  :key="ontology.id"
                  :value="ontology.id"
                >
                  {{ ontology.name }}（{{ ontology.filename }}）
                </option>
              </select>
            </label>
            <label class="form-field">
              <span>映射数据库</span>
              <select
                v-model="generatorForm.source_key"
                :disabled="
                  generatorRunning || !generatorRelationalDatabases.length
                "
              >
                <option
                  v-for="database in generatorRelationalDatabases"
                  :key="database.source_key"
                  :value="database.source_key"
                >
                  {{ database.engine }} · {{ database.name }}（{{
                    database.database
                  }}）
                </option>
              </select>
              <small
                v-if="!generatorRelationalDatabases.length"
                class="form-warning"
              >
                该数据源没有可用于映射生成的关系数据库；Neo4j 使用原生图模式。
              </small>
              <small v-else-if="selectedGeneratorDatabase" class="form-hint">
                <template v-if="selectedGeneratorDatabase.engine === 'MySQL'">
                  MA4ROM 将读取实时 information_schema，经 LangGraph Agent
                  对齐后使用 MySQL R2RML 模板生成；旧 TTL 不作为候选。
                </template>
                <template v-else>
                  MA4ROM 将读取实时 Schema，并依据当前 OWL 完成映射生成；旧 TTL
                  仅用于结果审计，不替代新候选。
                </template>
              </small>
            </label>

            <label
              v-if="generatorCacheApplicable"
              class="generator-cache-option"
            >
              <input
                v-model="generatorForm.force_refresh"
                type="checkbox"
                :disabled="generatorRunning"
              />
              <span>
                <strong>忽略缓存并重新生成</strong>
                <small>
                  默认按实时 Schema、本体、模型和生成器版本复用已验证缓存；
                  缓存命中后仍会重新执行 SPARQL→SQL 与真实数据库探测。
                </small>
              </span>
            </label>

            <div class="generator-actions">
              <button
                type="button"
                class="primary start-generator"
                :disabled="!canStartGenerator || generatorRunning"
                @click="startGenerator"
              >
                {{ generatorRunning ? "正在智能生成…" : "开始智能化映射" }}
              </button>
              <button
                v-if="generatorRunning"
                type="button"
                class="secondary cancel-generator"
                :disabled="generatorCancelling"
                @click="cancelGenerator"
              >
                {{ generatorCancelling ? "正在取消…" : "取消生成" }}
              </button>
            </div>
          </div>

          <div class="generator-monitor">
            <div class="progress-head">
              <strong>{{ generatorStatusText }}</strong>
              <span>{{ generatorJob?.progress || 0 }}%</span>
            </div>
            <div class="progress-track">
              <span
                :style="{ width: `${generatorJob?.progress || 0}%` }"
              ></span>
            </div>
            <p class="current-step">
              {{ generatorJob?.current_step || "填写参数后开始生成。" }}
            </p>
            <div v-if="generatorRunSummary" class="generator-run-summary">
              <span>工作流：{{ generatorRunSummary.workflow }}</span>
              <span>{{ generatorRunSummary.llmCallsLabel }}：{{ generatorRunSummary.llmCalls }} 次</span>
              <span>缓存：{{ generatorRunSummary.cacheLabel }}</span>
              <span v-if="generatorRunSummary.initialLlmCalls !== null">
                初次生成调用：{{ generatorRunSummary.initialLlmCalls }} 次
              </span>
              <span v-if="generatorRunSummary.initialElapsed">
                初次生成耗时：{{ generatorRunSummary.initialElapsed }} 秒
              </span>
              <span>{{ generatorRunSummary.elapsedLabel }}：{{ generatorRunSummary.elapsed }} 秒</span>
              <span>{{ generatorRunSummary.mapCountLabel }}：{{ generatorRunSummary.mapCount }} 个</span>
              <span v-if="generatorRunSummary.logReplayLabel">
                日志：{{ generatorRunSummary.logReplayLabel }}
              </span>
            </div>
            <pre ref="generatorLogPanel" class="generator-log">{{
              generatorLogs
            }}</pre>
            <p v-if="generatorJob?.error" class="generator-error">
              {{ generatorJob.error }}
            </p>
            <div
              v-if="generatorQueryVerification"
              class="generator-verification"
              :class="generatorQueryVerification.status"
            >
              <strong>可查询性验证</strong>
              <p>{{ generatorQueryVerificationText }}</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>

<script setup>
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
} from "vue";
import axios from "axios";
import appConfig from "../../config.js";
import MappingCytoscapeGraph from "../../components/admin/MappingCytoscapeGraph.vue";

const mappings = ref([]);
const ontologies = ref([]);
const datasets = ref([]);
const targetDatabases = ref([]);
const selectedId = ref("");
const selectedMapping = ref(null);
const editorContent = ref("");
const savedContent = ref("");
const pageError = ref("");
const successMessage = ref("");
const validationMessage = ref("");
const validationOk = ref(false);
const isBusy = ref(false);
// 代码编辑与 Cytoscape 关系图共用当前 selectedMapping。
const viewMode = ref("editor");
const showMappingForm = ref(false);
const editingMapping = ref(false);
const isImportMode = ref(false);
const pendingMappingFile = ref(null);
const mappingFileInput = ref(null);
const showGeneratorModal = ref(false);
const generatorDatabases = ref([]);
const generatorJob = ref(null);
const generatorLogPanel = ref(null);
const generatorPreparing = ref(false);
const mappingForm = reactive({
  id: "",
  name: "",
  ontology_id: "",
  dataset_id: "",
  source_key: "",
});
const generatorForm = reactive({
  name: "",
  dataset_id: "",
  ontology_id: "",
  source_key: "",
  use_cache: true,
  force_refresh: false,
});
let generatorPollTimer = null;

const isDirty = computed(() => editorContent.value !== savedContent.value);

// Mapping 中的本体谓词通常共用一个 URI 命名空间。将它集中展示，列表只保留可读的局部名。
function ontologyPredicateNamespace(value) {
  const iri = typeof value === "string" ? value.trim() : "";
  const separator = Math.max(iri.lastIndexOf("#"), iri.lastIndexOf("/"));
  return separator > iri.indexOf("://") + 2 && separator < iri.length - 1
    ? iri.slice(0, separator + 1)
    : "";
}

const sourceBindingNamespace = computed(() => {
  const namespaces = new Set(
    (selectedMapping.value?.source_bindings || [])
      .map((binding) => ontologyPredicateNamespace(binding.ontology_predicate))
      .filter(Boolean),
  );
  return namespaces.size === 1 ? [...namespaces][0] : "";
});

function sourceBindingPredicateLabel(predicate) {
  const iri = typeof predicate === "string" ? predicate : "";
  const namespace = sourceBindingNamespace.value || ontologyPredicateNamespace(iri);
  return namespace && iri.startsWith(namespace)
    ? iri.slice(namespace.length)
    : iri;
}

const selectedFormDatabase = computed(() =>
  targetDatabases.value.find(
    (item) => item.source_key === mappingForm.source_key,
  ),
);
const generatorOntologies = computed(() =>
  ontologies.value.filter(
    (ontology) => ontology.dataset_id === generatorForm.dataset_id,
  ),
);
const generatorRelationalDatabases = computed(() =>
  generatorDatabases.value.filter(
    (database) =>
      database.engine === "PostgreSQL" || database.engine === "MySQL",
  ),
);
const selectedGeneratorDatabase = computed(() =>
  generatorRelationalDatabases.value.find(
    (database) => database.source_key === generatorForm.source_key,
  ),
);
const generatorCacheApplicable = computed(
  () => selectedGeneratorDatabase.value?.engine === "MySQL",
);
watch(generatorCacheApplicable, (applicable) => {
  if (!applicable) generatorForm.force_refresh = false;
});
const generatorRunning = computed(() =>
  ["queued", "running", "cancelling"].includes(generatorJob.value?.status),
);
const generatorCancelling = computed(
  () => generatorJob.value?.status === "cancelling",
);
const canStartGenerator = computed(
  () =>
    generatorForm.name &&
    generatorForm.dataset_id &&
    generatorForm.ontology_id &&
    generatorForm.source_key,
);
const generatorLogs = computed(() =>
  (generatorJob.value?.logs || []).join("\n"),
);
const generatorQueryVerification = computed(
  () => generatorJob.value?.result?.generation?.query_verification || null,
);
const generatorIsCacheHit = computed(
  () => generatorJob.value?.result?.generation?.cache?.status === "hit",
);
const generatorRunSummary = computed(() => {
  const generation = generatorJob.value?.result?.generation;
  if (!generation) return null;
  const cache = generation.cache || {};
  const cacheHit = cache.status === "hit";
  const cacheLabels = {
    hit: "已命中并复检",
    miss: "未命中，已写入",
    refreshed: "已强制刷新",
    schema_changed: "Schema 变化，未写入",
    disabled: "未启用",
  };
  const llmCalls = cacheHit
    ? Number(cache.current_llm_calls ?? 0)
    : Number(cache.current_llm_calls ?? generation.llm_metrics?.llm_calls ?? 0);
  const initialLlmCalls = cacheHit
    ? Number(cache.original_llm_calls ?? generation.llm_metrics?.llm_calls ?? 0)
    : null;
  const elapsedValue = cacheHit
    ? Number(cache.validation_elapsed_seconds ?? generation.elapsed_seconds ?? 0)
    : Number(generation.elapsed_seconds || 0);
  const initialElapsedValue = cacheHit
    ? Number(cache.original_elapsed_seconds ?? 0)
    : 0;
  const mapCount = cacheHit
    ? Number(cache.map_count ?? generation.map_count ?? generation.candidate?.map_count ?? 0)
    : Number(generation.map_count ?? generation.candidate?.map_count ?? 0);
  const logReplayLabels = {
    captured_generation_logs: "首次生成缓存回放",
    legacy_report_summary: "旧缓存审计摘要",
  };
  return {
    workflow: generation.workflow || "MA4ROM",
    llmCalls,
    llmCallsLabel: cacheHit ? "本次模型调用" : "模型调用",
    initialLlmCalls,
    cacheLabel:
      Object.keys(cache).length > 0
        ? cacheLabels[cache.status] || "已检查"
        : "不适用",
    elapsed: elapsedValue.toFixed(1),
    elapsedLabel: cacheHit ? "本次缓存验证耗时" : "耗时",
    initialElapsed: initialElapsedValue > 0 ? initialElapsedValue.toFixed(1) : "",
    mapCount,
    mapCountLabel: cacheHit ? "缓存映射" : "映射",
    logReplayLabel: cacheHit
      ? logReplayLabels[cache.log_replay_source] || "本次执行日志"
      : "",
  };
});
const generatorQueryVerificationText = computed(() => {
  const verification = generatorQueryVerification.value;
  if (!verification) return "";
  if (verification.status === "passed") {
    const attempts = verification.attempted_probe_count || 1;
    const mappingSource = generatorIsCacheHit.value
      ? "缓存 TTL"
      : "本次生成的 TTL";
    return `已使用${mappingSource}完成 ${attempts} 个通用探测，将 SPARQL 编译为 SQL，并从目标库返回 ${verification.row_count} 行真实数据。`;
  }
  if (verification.status === "executed_empty") {
    return "本次 TTL 已完成 SPARQL→SQL 并在目标库执行，但探测查询返回 0 行。";
  }
  if (verification.status === "database_unavailable") {
    return "TTL 已通过可执行编译检查，但目标数据库当前不可达，因此不能宣称已查到真实结果。";
  }
  return verification.message || "可查询性校验未完成。";
});
const generatorStatusText = computed(() => {
  const status = generatorJob.value?.status;
  if (status === "queued") return "任务已创建";
  if (status === "running") return "正在生成并校验映射";
  if (status === "cancelling") return "正在取消映射生成";
  if (status === "cancelled") return "映射生成已取消";
  if (status === "completed") return "智能化映射生成完成";
  if (status === "failed") return "智能化映射生成失败";
  return "等待开始";
});

// ── 搜索过滤 ──
const mappingSearch = ref("");
const mappingFilterDataset = ref("");
const mappingFilterEngine = ref("");

const filteredMappings = computed(() => {
  let items = mappings.value;
  if (mappingSearch.value) {
    const q = mappingSearch.value.toLowerCase();
    items = items.filter(
      (item) =>
        item.name?.toLowerCase().includes(q) ||
        item.filename?.toLowerCase().includes(q) ||
        item.source?.toLowerCase().includes(q),
    );
  }
  if (mappingFilterDataset.value) {
    items = items.filter((item) => item.dataset === mappingFilterDataset.value);
  }
  if (mappingFilterEngine.value) {
    items = items.filter((item) => item.engine === mappingFilterEngine.value);
  }
  return items;
});

const filteredMappingGroups = computed(() => {
  const groups = new Map();
  for (const mapping of filteredMappings.value) {
    if (!groups.has(mapping.dataset)) {
      groups.set(mapping.dataset, {
        datasetId: mapping.dataset,
        datasetName: mapping.dataset_name,
        sources: new Map(),
      });
    }
    const dataset = groups.get(mapping.dataset);
    if (!dataset.sources.has(mapping.source_id)) {
      dataset.sources.set(mapping.source_id, {
        sourceId: mapping.source_id,
        source: mapping.source,
        engine: mapping.engine,
        items: [],
      });
    }
    dataset.sources.get(mapping.source_id).items.push(mapping);
  }
  return [...groups.values()].map((dataset) => ({
    ...dataset,
    sources: [...dataset.sources.values()],
  }));
});

const headers = () => ({
  Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
});
const formatSize = (size) =>
  size < 1024 ? `${size} B` : `${(size / 1024).toFixed(1)} KB`;
const formatTime = (value) =>
  value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "未知";

async function loadSupportingData() {
  const [datasetResponse, ontologyResponse] = await Promise.all([
    axios.get(`${appConfig.API_BASE_URL}/admin/datasets`, {
      headers: headers(),
    }),
    axios.get(`${appConfig.API_BASE_URL}/admin/ontologies`, {
      headers: headers(),
    }),
  ]);
  datasets.value = datasetResponse.data.items || [];
  ontologies.value = ontologyResponse.data.items || [];
}

async function loadTargetDatabases(
  datasetId,
  preferredSourceKey = mappingForm.source_key,
) {
  if (!datasetId) {
    targetDatabases.value = [];
    mappingForm.source_key = "";
    return;
  }
  const { data } = await axios.get(
    `${appConfig.API_BASE_URL}/admin/datasets/${encodeURIComponent(datasetId)}/databases`,
    { headers: headers() },
  );
  targetDatabases.value = (data.items || []).filter(
    (database) =>
      database.engine === "MySQL" || database.engine === "PostgreSQL",
  );
  mappingForm.source_key = targetDatabases.value.some(
    (item) => item.source_key === preferredSourceKey,
  )
    ? preferredSourceKey
    : targetDatabases.value[0]?.source_key || "";
}

async function loadMappings(preferredId = selectedId.value) {
  const { data } = await axios.get(`${appConfig.API_BASE_URL}/admin/mappings`, {
    headers: headers(),
  });
  mappings.value = data.items || [];
  const targetId = mappings.value.some((item) => item.id === preferredId)
    ? preferredId
    : mappings.value[0]?.id;
  if (targetId) await selectMapping(targetId);
  else {
    selectedId.value = "";
    selectedMapping.value = null;
  }
}

async function toggleMappingActive(mapping) {
  if (isDirty.value) {
    validationOk.value = false;
    validationMessage.value = "请先保存当前 Mapping 内容，再切换活动版本。";
    return;
  }
  isBusy.value = true;
  pageError.value = "";
  successMessage.value = "";
  try {
    // 正式部署链路可能允许 POST/OPTIONS、却在到达 Flask 前丢弃 PUT。
    // active 是目标值，重复提交不会二次翻转，适合 POST 兼容入口。
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/mappings/${encodeURIComponent(mapping.id)}/active`,
      { active: !mapping.active },
      { headers: headers() },
    );
    await loadMappings(mapping.id);
    if (selectedId.value === mapping.id && selectedMapping.value) {
      selectedMapping.value = { ...selectedMapping.value, ...data.item };
    }
    successMessage.value = data.message;
  } catch (error) {
    pageError.value = error.response?.data?.error || "切换 Mapping 状态失败。";
  } finally {
    isBusy.value = false;
  }
}

function mappingToggleDisabled(mapping) {
  if (isBusy.value || isDirty.value) return true;
  if (mapping.kind !== "built_in" || !mapping.active) return false;
  return (
    mappings.value.filter(
      (item) => item.source_id === mapping.source_id && item.active,
    ).length <= 1
  );
}

async function selectMapping(id) {
  if (id === selectedId.value && selectedMapping.value) return;
  isBusy.value = true;
  validationMessage.value = "";
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/mappings/${encodeURIComponent(id)}`,
      { headers: headers() },
    );
    selectedId.value = id;
    selectedMapping.value = data;
    editorContent.value = data.content;
    savedContent.value = data.content;
  } catch (error) {
    pageError.value = error.response?.data?.error || "无法读取映射文件。";
  } finally {
    isBusy.value = false;
  }
}

async function prepareForm(mapping = null) {
  Object.assign(mappingForm, {
    id: mapping?.id || "",
    name: mapping?.name || "",
    ontology_id: mapping?.ontology_id || ontologies.value[0]?.id || "",
    dataset_id:
      mapping?.dataset ||
      selectedMapping.value?.dataset ||
      datasets.value[0]?.id ||
      "",
    source_key: mapping?.source_key || "",
  });
  await loadTargetDatabases(mappingForm.dataset_id, mappingForm.source_key);
}

async function openCreateMapping() {
  editingMapping.value = false;
  isImportMode.value = false;
  pendingMappingFile.value = null;
  await prepareForm();
  showMappingForm.value = true;
}

async function prepareMappingUpload(event) {
  const [file] = event.target.files || [];
  if (!file) return;
  editingMapping.value = false;
  isImportMode.value = true;
  pendingMappingFile.value = file;
  await prepareForm();
  mappingForm.name = file.name.replace(/\.ttl$/i, "");
  showMappingForm.value = true;
}

async function openEditMapping(mapping) {
  editingMapping.value = true;
  isImportMode.value = false;
  pendingMappingFile.value = null;
  await prepareForm(mapping);
  showMappingForm.value = true;
}

async function handleTargetDatasetChange(datasetId) {
  await loadTargetDatabases(datasetId, "");
}

async function loadGeneratorDatabases(datasetId) {
  if (!datasetId) {
    generatorDatabases.value = [];
    generatorForm.source_key = "";
    return;
  }
  const { data } = await axios.get(
    `${appConfig.API_BASE_URL}/admin/datasets/${encodeURIComponent(datasetId)}/databases`,
    { headers: headers() },
  );
  generatorDatabases.value = data.items || [];
  generatorForm.source_key = generatorRelationalDatabases.value.some(
    (database) => database.source_key === generatorForm.source_key,
  )
    ? generatorForm.source_key
    : generatorRelationalDatabases.value[0]?.source_key || "";
}

async function openGeneratorModal() {
  if (generatorPreparing.value) return;
  pageError.value = "";
  generatorPreparing.value = true;
  try {
    // 页面刚进入时用户可能立即点按钮。弹窗在打开前
    // 再确认一次基础数据，避免显示“只有 Neo4j”的假空状态。
    if (!datasets.value.length || !ontologies.value.length) {
      await loadSupportingData();
    }
    const selectedDataset = datasets.value.some(
      (dataset) => dataset.id === selectedMapping.value?.dataset,
    )
      ? selectedMapping.value.dataset
      : datasets.value[0]?.id || "";
    if (!selectedDataset) throw new Error("没有可用数据源。");
    generatorJob.value = null;
    Object.assign(generatorForm, {
      name: "FQMA_Semantic_Mapping",
      dataset_id: selectedDataset,
      ontology_id: "",
      source_key: "",
      use_cache: true,
      force_refresh: false,
    });
    generatorForm.ontology_id =
      ontologies.value.find(
        (ontology) => ontology.dataset_id === generatorForm.dataset_id,
      )?.id || "";
    await loadGeneratorDatabases(generatorForm.dataset_id);
    showGeneratorModal.value = true;
  } catch (error) {
    pageError.value =
      error.response?.data?.error || error.message || "无法加载数据库列表。";
  } finally {
    generatorPreparing.value = false;
  }
}

async function handleGeneratorDatasetChange() {
  generatorForm.ontology_id = generatorOntologies.value[0]?.id || "";
  generatorForm.source_key = "";
  await loadGeneratorDatabases(generatorForm.dataset_id);
}

function stopGeneratorPolling() {
  if (generatorPollTimer) window.clearTimeout(generatorPollTimer);
  generatorPollTimer = null;
}

function closeGeneratorModal() {
  if (generatorRunning.value) return;
  stopGeneratorPolling();
  showGeneratorModal.value = false;
}

async function scrollGeneratorLogToBottom() {
  await nextTick();
  if (generatorLogPanel.value) {
    generatorLogPanel.value.scrollTop = generatorLogPanel.value.scrollHeight;
  }
}

async function pollGeneratorJob() {
  if (!generatorJob.value?.id) return;
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/mapping-generation-jobs/${encodeURIComponent(generatorJob.value.id)}`,
      { headers: headers() },
    );
    generatorJob.value = data.job;
    await scrollGeneratorLogToBottom();

    if (generatorRunning.value) {
      generatorPollTimer = window.setTimeout(pollGeneratorJob, 1000);
      return;
    }

    stopGeneratorPolling();
    if (generatorJob.value.status === "completed") {
      await loadMappings(generatorJob.value.result?.id);
      successMessage.value = "映射已生成、校验，并发布为当前数据库的活动映射。";
    } else if (generatorJob.value.status === "cancelled") {
      successMessage.value = "映射生成已取消，未登记新的 Mapping。";
    }
  } catch (error) {
    stopGeneratorPolling();
    generatorJob.value = {
      ...generatorJob.value,
      status: "failed",
      error: error.response?.data?.error || "无法读取 MA4ROM 任务状态。",
    };
  }
}

async function cancelGenerator() {
  if (!generatorJob.value?.id || !generatorRunning.value) return;
  try {
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/mapping-generation-jobs/${encodeURIComponent(generatorJob.value.id)}/cancel`,
      {},
      { headers: headers() },
    );
    generatorJob.value = data.job;
    stopGeneratorPolling();
    if (generatorRunning.value) {
      generatorPollTimer = window.setTimeout(pollGeneratorJob, 600);
    }
  } catch (error) {
    generatorJob.value = {
      ...generatorJob.value,
      error: error.response?.data?.error || "取消 MA4ROM 任务失败。",
    };
  }
}

async function startGenerator() {
  if (!canStartGenerator.value) return;
  pageError.value = "";
  try {
    const payload = {
      ...generatorForm,
      force_refresh:
        generatorCacheApplicable.value && generatorForm.force_refresh,
    };
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/mapping-generation-jobs`,
      payload,
      { headers: headers() },
    );
    generatorJob.value = data.job;
    stopGeneratorPolling();
    await pollGeneratorJob();
  } catch (error) {
    generatorJob.value = {
      status: "failed",
      progress: 0,
      current_step: "任务未启动",
      logs: [],
      error: error.response?.data?.error || "启动 MA4ROM 任务失败。",
    };
  }
}

function closeMappingForm() {
  showMappingForm.value = false;
  pendingMappingFile.value = null;
  if (mappingFileInput.value) mappingFileInput.value.value = "";
}

async function saveMappingMetadata() {
  if (
    !mappingForm.name ||
    !mappingForm.ontology_id ||
    !mappingForm.dataset_id ||
    !mappingForm.source_key
  ) {
    pageError.value = "请完整填写映射名称、数据源、源本体名称和映射数据库。";
    return;
  }
  isBusy.value = true;
  pageError.value = "";
  try {
    let item;
    if (editingMapping.value) {
      const { data } = await axios.put(
        `${appConfig.API_BASE_URL}/admin/mappings/${encodeURIComponent(mappingForm.id)}/metadata`,
        mappingForm,
        { headers: headers() },
      );
      item = data.item;
    } else if (isImportMode.value) {
      const formData = new FormData();
      formData.append("file", pendingMappingFile.value);
      formData.append("name", mappingForm.name);
      formData.append("ontology_id", mappingForm.ontology_id);
      formData.append("dataset_id", mappingForm.dataset_id);
      formData.append("source_key", mappingForm.source_key);
      const { data } = await axios.post(
        `${appConfig.API_BASE_URL}/admin/mappings/upload`,
        formData,
        { headers: headers() },
      );
      item = data.item;
    } else {
      const { data } = await axios.post(
        `${appConfig.API_BASE_URL}/admin/mappings`,
        mappingForm,
        { headers: headers() },
      );
      item = data.item;
    }
    const message = editingMapping.value
      ? "映射信息已保存。"
      : isImportMode.value
        ? "映射文件已导入。"
        : "映射文件已创建。";
    closeMappingForm();
    await loadMappings(item.id);
    successMessage.value = message;
  } catch (error) {
    pageError.value = error.response?.data?.error || "保存映射信息失败。";
  } finally {
    isBusy.value = false;
  }
}

async function deleteMapping(mapping) {
  if (!window.confirm(`确定删除映射「${mapping.name}」吗？`)) return;
  isBusy.value = true;
  try {
    await axios.post(
      `${appConfig.API_BASE_URL}/admin/mappings/${encodeURIComponent(mapping.id)}/delete`,
      {},
      { headers: headers() },
    );
    selectedId.value = "";
    selectedMapping.value = null;
    await loadMappings();
    successMessage.value = "映射已删除。";
  } catch (error) {
    pageError.value = error.response?.data?.error || "删除映射失败。";
  } finally {
    isBusy.value = false;
  }
}

async function checkSyntax() {
  isBusy.value = true;
  validationMessage.value = "";
  try {
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/mappings/${encodeURIComponent(selectedId.value)}/validate`,
      { content: editorContent.value },
      { headers: headers() },
    );
    validationOk.value = true;
    validationMessage.value = data.message;
  } catch (error) {
    validationOk.value = false;
    validationMessage.value =
      error.response?.data?.error || "映射语法检查失败。";
  } finally {
    isBusy.value = false;
  }
}

async function saveMapping() {
  if (!isDirty.value) return;
  isBusy.value = true;
  validationMessage.value = "";
  try {
    const { data } = await axios.put(
      `${appConfig.API_BASE_URL}/admin/mappings/${encodeURIComponent(selectedId.value)}`,
      { content: editorContent.value },
      { headers: headers() },
    );
    savedContent.value = editorContent.value;
    selectedMapping.value = { ...selectedMapping.value, ...data };
    validationOk.value = true;
    validationMessage.value = `保存成功；${data.triples} 条映射三元组已通过语法检查。`;
  } catch (error) {
    validationOk.value = false;
    validationMessage.value = error.response?.data?.error || "保存映射失败。";
  } finally {
    isBusy.value = false;
  }
}

onMounted(async () => {
  try {
    await loadSupportingData();
    await loadMappings();
  } catch (error) {
    pageError.value =
      error.response?.data?.error || "无法加载智能化映射管理数据。";
  }
});

onBeforeUnmount(stopGeneratorPolling);
</script>

<style scoped>
.mapping-page {
  padding: 32px 38px;
}
.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 24px;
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
.header-actions {
  display: flex;
  gap: 10px;
}
.header-button {
  display: inline-flex;
  align-items: center;
  height: 40px;
  padding: 0 15px;
  border-radius: 10px;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
}
.generator-button {
  border: 1px solid #775ee8;
  background: linear-gradient(135deg, #775ee8, #4d7ff0);
  color: #fff;
  box-shadow: 0 8px 18px rgba(94, 93, 224, 0.2);
}
.generator-button:disabled {
  cursor: wait;
  opacity: 0.65;
}
.import-button input {
  display: none;
}
.mapping-workspace {
  display: grid;
  grid-template-columns: 330px minmax(0, 1fr);
  min-height: 650px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 18px;
  background: var(--surface-solid);
  box-shadow: var(--shadow-soft);
}
.mapping-list-panel {
  padding: 17px 12px;
  border-right: 1px solid var(--line);
  background: var(--surface-soft);
}
.panel-title {
  display: flex;
  justify-content: space-between;
  padding: 0 9px 12px;
}
.panel-title span {
  color: var(--muted);
  font-size: 12px;
}
/* ── 搜索过滤条 ── */
.search-bar {
  display: flex;
  gap: 5px;
  padding: 0 9px 10px;
  flex-wrap: wrap;
}
.search-bar input,
.search-bar select {
  width: 100%;
  height: 30px;
  padding: 0 8px;
  border: 1px solid #cbd8f1;
  border-radius: 7px;
  font: inherit;
  font-size: 11px;
  outline: none;
  background: var(--surface-solid);
  color: var(--text);
  box-sizing: border-box;
}
.search-bar input:focus,
.search-bar select:focus {
  border-color: #75a0f5;
  box-shadow: 0 0 0 2px rgba(61, 125, 255, 0.12);
}
.search-bar select {
  width: auto;
  min-width: 90px;
}
.mapping-dataset-group {
  margin: 6px 0 16px;
}
.mapping-dataset-group > p {
  margin: 0 9px 7px;
  color: #6680b4;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.08em;
}
.mapping-source-group > small {
  display: block;
  margin: 8px 9px 4px;
  color: var(--muted);
  font-size: 10px;
}
.mapping-row-group {
  display: flex;
  flex-direction: column;
}
.mapping-row {
  display: flex;
  align-items: center;
  gap: 2px;
}
.mapping-item {
  display: flex;
  flex: 1;
  min-width: 0;
  gap: 9px;
  padding: 11px 8px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--text);
  text-align: left;
  cursor: pointer;
}
.mapping-item:hover {
  background: rgba(61, 125, 255, 0.08);
}
.mapping-item.active {
  background: #eaf1ff;
  color: #2465e2;
}
.mapping-icon {
  color: #5587ef;
}
.mapping-item > span:last-child {
  display: grid;
  min-width: 0;
  gap: 3px;
}
.mapping-item strong,
.mapping-item small {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.mapping-item strong {
  font-size: 12px;
}
.mapping-item small {
  color: var(--muted);
  font-size: 10px;
}
.active-label {
  margin-left: 4px;
  color: #17a673;
  font-size: 9px;
  font-style: normal;
  font-weight: 800;
}
.runtime-toggle {
  position: relative;
  width: 30px;
  height: 18px;
  flex: 0 0 30px;
  padding: 0;
  border: 0;
  border-radius: 999px;
  background: #c8d3e6;
  cursor: pointer;
  transition: background 0.18s ease;
}
.runtime-toggle span {
  position: absolute;
  top: 3px;
  left: 3px;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: #fff;
  box-shadow: 0 1px 3px rgba(38, 57, 88, 0.28);
  transition: transform 0.18s ease;
}
.runtime-toggle.enabled {
  background: #25b887;
}
.runtime-toggle.enabled span {
  transform: translateX(12px);
}
.runtime-toggle:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}
.row-action {
  width: 24px;
  height: 26px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #6e7f9c;
  cursor: pointer;
}
.row-action:hover {
  background: #e7eefb;
}
.row-action.danger {
  color: #db5362;
}
.row-action.danger:hover {
  background: #fff0f1;
}
.inline-form {
  display: grid;
  gap: 8px;
  margin: 4px 5px 11px;
  padding: 10px;
  border: 1px solid #cbd8f1;
  border-radius: 10px;
  background: #fff;
}
.inline-form input,
.inline-form select {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 8px;
  border: 1px solid #cbd8f1;
  border-radius: 7px;
  font: inherit;
  font-size: 11px;
}
.form-field {
  display: grid;
  gap: 4px;
  color: var(--muted);
  font-size: 10px;
}
.readonly-fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 5px;
  color: #5275bb;
  font-size: 10px;
}
.form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
}
.form-actions button {
  min-height: 30px;
  padding: 0 10px;
  border-radius: 7px;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
}
.editor-panel {
  display: flex;
  min-width: 0;
  flex-direction: column;
  background: #fbfdff;
}
.mapping-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 20px 22px 15px;
  border-bottom: 1px solid var(--line);
}
.mapping-header > div {
  min-width: 0;
}
.mapping-header p {
  margin: 0 0 7px;
  color: #5d88e8;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.1em;
}
.mapping-header h2 {
  margin: 0 0 7px;
  font-size: 19px;
}
.mapping-header h2 span {
  color: #5785ec;
}
.mapping-header small {
  color: var(--muted);
}
.metadata-button {
  flex: 0 0 auto;
  min-height: 34px;
  padding: 0 12px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 700;
  white-space: nowrap;
  cursor: pointer;
}
.mapping-info {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 9px;
  padding: 16px 22px;
  border-bottom: 1px solid var(--line);
}
.mapping-info article {
  display: grid;
  gap: 5px;
  min-width: 0;
  padding: 10px;
  border-radius: 8px;
  background: #f2f6ff;
}
.mapping-info span {
  color: var(--muted);
  font-size: 10px;
}
.mapping-info b {
  overflow: hidden;
  color: #30466f;
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.source-binding-section {
  padding: 15px 22px;
  border-bottom: 1px solid var(--line);
  background: color-mix(in srgb, #f2f6ff 58%, var(--surface-solid));
}
.source-binding-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}
.source-binding-head h3 {
  font-size: 13px;
}
.source-binding-head p {
  margin-top: 3px;
  color: var(--muted);
  font-size: 11px;
}
.source-binding-head .source-binding-prefix {
  display: flex;
  align-items: center;
  gap: 4px;
  max-width: min(760px, 100%);
  color: #647ba7;
}
.source-binding-prefix span {
  flex: 0 0 auto;
  font-weight: 700;
}
.source-binding-prefix code {
  min-width: 0;
  overflow: hidden;
  color: #566d98;
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.source-database-link,
.source-binding-link {
  color: #326ad7;
  font-weight: 800;
  text-decoration: none;
}
.source-database-link {
  flex: 0 0 auto;
  font-size: 12px;
}
.source-database-link:hover,
.source-binding-link:hover {
  text-decoration: underline;
}
.source-binding-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 7px;
  max-height: 180px;
  overflow-y: auto;
}
.source-binding-list article {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 7px;
  padding: 8px 9px;
  border: 1px solid color-mix(in srgb, #9eb8ec 35%, var(--line));
  border-radius: 8px;
  background: var(--surface-solid);
  font-size: 11px;
}
.source-binding-link,
.source-binding-static,
.source-binding-list code {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.source-binding-link,
.source-binding-static {
  flex: 0 1 42%;
}
.source-binding-link b {
  color: var(--muted-2);
}
.source-binding-static {
  color: var(--muted);
}
.binding-arrow {
  color: #7e96be;
}
.source-binding-list code {
  flex: 1 1 auto;
  color: #566d98;
  font-size: 10px;
}
.editor-toolbar {
  display: flex;
  align-items: center;
  min-height: 52px;
  padding: 8px 22px;
  color: var(--muted);
  font-size: 12px;
}
.dirty-dot {
  color: #e58b2b;
}
.toolbar-actions {
  display: flex;
  gap: 9px;
  margin-left: auto;
}
.toolbar-actions button {
  height: 32px;
  padding: 0 12px;
  border-radius: 8px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.toolbar-actions button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.toolbar-actions button.selected {
  border-color: #3d7dff;
  background: #eaf1ff;
  color: #2465e2;
}
.secondary {
  border: 1px solid #b9c9e8;
  background: #fff;
  color: #416bc2;
}
.primary {
  border: 1px solid #3d7dff;
  background: #3d7dff;
  color: #fff;
}
.mapping-editor {
  flex: 1;
  width: 100%;
  min-height: 330px;
  resize: none;
  padding: 18px 22px;
  border: 0;
  outline: 0;
  background: #fbfdff;
  color: #273757;
  font:
    13px/1.7 ui-monospace,
    SFMono-Regular,
    Menlo,
    Monaco,
    Consolas,
    monospace;
}
.notice {
  margin: 0 22px 17px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 13px;
}
.mapping-page > .notice {
  margin: 0 0 14px;
}
.success {
  background: #e7f8f0;
  color: #16815b;
}
.error {
  background: #fff0f0;
  color: #bd4c59;
}
.empty-list {
  padding: 20px 9px;
  color: var(--muted);
  font-size: 13px;
}
.editor-empty {
  display: grid;
  flex: 1;
  place-items: center;
  color: var(--muted);
}
.generator-mask {
  position: fixed;
  z-index: 1000;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 24px;
  background: rgba(24, 37, 66, 0.5);
  backdrop-filter: blur(5px);
}
.generator-modal {
  display: flex;
  width: min(980px, calc(100vw - 48px));
  max-height: min(760px, calc(100vh - 48px));
  overflow: hidden;
  flex-direction: column;
  border: 1px solid #d7e1f4;
  border-radius: 18px;
  background: #fbfdff;
  box-shadow: 0 28px 80px rgba(25, 42, 78, 0.28);
}
.generator-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  padding: 22px 24px 18px;
  border-bottom: 1px solid var(--line);
  background: #fff;
}
.generator-header h2 {
  margin: 6px 0;
  font-size: 23px;
}
.generator-header p:not(.eyebrow) {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}
.modal-close {
  width: 34px;
  height: 34px;
  border: 0;
  border-radius: 9px;
  background: #edf2fb;
  color: #667792;
  font-size: 22px;
  cursor: pointer;
}
.modal-close:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.generator-body {
  display: grid;
  min-height: 0;
  overflow: auto;
  grid-template-columns: 330px minmax(0, 1fr);
}
.generator-form {
  display: grid;
  align-content: start;
  gap: 15px;
  padding: 22px;
  border-right: 1px solid var(--line);
  background: #f7faff;
}
.generator-form .form-field {
  gap: 7px;
  font-size: 12px;
  font-weight: 700;
}
.generator-form input,
.generator-form select {
  width: 100%;
  box-sizing: border-box;
  min-height: 39px;
  padding: 0 10px;
  border: 1px solid #c7d5ee;
  border-radius: 9px;
  outline: 0;
  background: #fff;
  color: var(--text);
  font: inherit;
}
.generator-form input:focus,
.generator-form select:focus {
  border-color: #4e80ed;
  box-shadow: 0 0 0 3px rgba(78, 128, 237, 0.12);
}
.form-warning {
  color: #bd6a2e;
  font-size: 11px;
  font-weight: 500;
  line-height: 1.5;
}
.form-hint {
  color: #607493;
  font-size: 11px;
  font-weight: 500;
  line-height: 1.5;
}
.generator-cache-option {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px;
  color: #405678;
  background: #eef5ff;
  border: 1px solid #cbdcf7;
  border-radius: 10px;
  cursor: pointer;
}
.generator-form .generator-cache-option input {
  width: 17px;
  min-height: 17px;
  margin-top: 2px;
  padding: 0;
  accent-color: #4e80ed;
}
.generator-cache-option span {
  display: grid;
  gap: 4px;
}
.generator-cache-option strong { font-size: 14px; }
.generator-cache-option small { color: #617595; font-size: 13px; line-height: 1.55; }
.generator-actions {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
}
.start-generator,
.cancel-generator {
  min-height: 42px;
  margin-top: 4px;
  border-radius: 9px;
  font-weight: 800;
  cursor: pointer;
}
.cancel-generator {
  color: #b42318;
  border-color: #f1b6b2;
  background: #fff7f6;
}
.start-generator:disabled,
.cancel-generator:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.generator-monitor {
  display: flex;
  min-width: 0;
  min-height: 430px;
  flex-direction: column;
  padding: 22px;
}
.progress-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  color: #33486f;
  font-size: 13px;
}
.progress-head span {
  color: #4d78d3;
  font-weight: 800;
}
.progress-track {
  height: 8px;
  overflow: hidden;
  margin: 10px 0 9px;
  border-radius: 999px;
  background: #e5ecf8;
}
.progress-track span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: linear-gradient(90deg, #775ee8, #3d83f7);
  transition: width 0.25s ease;
}
.current-step {
  min-height: 18px;
  margin: 0 0 12px;
  color: var(--muted);
  font-size: 11px;
}
.generator-run-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 0 0 10px;
}
.generator-run-summary span {
  padding: 4px 8px;
  border: 1px solid #d7e3f8;
  border-radius: 999px;
  background: #f2f6ff;
  color: #4e668d;
  font-size: 13px;
  font-weight: 700;
}
.generator-log {
  flex: 1;
  min-height: 300px;
  overflow: auto;
  margin: 0;
  padding: 15px;
  border: 1px solid #243655;
  border-radius: 11px;
  background: #172238;
  color: #d5e4ff;
  font:
    13px/1.7 ui-monospace,
    SFMono-Regular,
    Menlo,
    Monaco,
    Consolas,
    monospace;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.generator-error {
  margin: 11px 0 0;
  color: #c64958;
  font-size: 12px;
}
.generator-verification {
  margin-top: 11px;
  padding: 10px 12px;
  border: 1px solid #d8e0ee;
  border-radius: 9px;
  background: #f7f9fd;
  color: #53647f;
  font-size: 12px;
  line-height: 1.55;
}
.generator-verification strong,
.generator-verification p {
  margin: 0;
}
.generator-verification.passed {
  border-color: #b9dfce;
  background: #eef9f4;
  color: #26704f;
}
.generator-verification.database_unavailable {
  border-color: #ead7a4;
  background: #fff9e9;
  color: #8a6715;
}
@media (max-width: 980px) {
  .mapping-page {
    padding: 24px;
  }
  .page-header {
    display: grid;
  }
  .mapping-workspace {
    grid-template-columns: 1fr;
  }
  .mapping-list-panel {
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
  .mapping-info {
    grid-template-columns: repeat(2, 1fr);
  }
  .source-binding-list {
    grid-template-columns: 1fr;
  }
  .editor-toolbar {
    flex-wrap: wrap;
  }
  .toolbar-actions {
    margin-left: 0;
  }
  .generator-body {
    grid-template-columns: 1fr;
  }
  .generator-form {
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
  .generator-monitor {
    min-height: 360px;
  }
}
</style>
