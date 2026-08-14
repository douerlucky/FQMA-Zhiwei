<template>
  <section class="source-page">
    <header class="page-header">
      <div>
        <h1>应用领域数据源</h1>
        <p>按“应用领域 → 数据库 → 表 → 字段与样例”核验 FQMA 的本地接入配置。</p>
      </div>
      <button
        type="button"
        class="primary add-button"
        @click="openCreateDataset"
      >
        ＋ 新建应用领域
      </button>
    </header>

    <div v-if="pageError" class="notice error">{{ pageError }}</div>
    <div v-if="successMessage" class="notice success">{{ successMessage }}</div>

    <div class="source-workspace">
      <!-- 第一栏：应用领域，即 backend/data 下的 GMQA、RODI 等目录。 -->
      <aside class="side-panel dataset-panel">
        <div class="panel-title">
          <strong>应用领域</strong><span>{{ datasets.length }} 个</span>
        </div>
        <div class="search-bar">
          <input
            v-model.trim="datasetSearch"
            placeholder="搜索应用领域…"
            aria-label="搜索应用领域"
          />
        </div>
        <!-- 新建时没有具体的数据源可挂靠，因此把创建表单放在列表最上方。 -->
        <div v-if="showDatasetForm && !editingDataset" class="inline-form">
          <input v-model="datasetForm.id" placeholder="ID，例如 DEMO" />
          <input v-model="datasetForm.name" placeholder="应用领域名称" />
          <textarea
            v-model="datasetForm.description"
            rows="2"
            placeholder="应用领域说明"
          ></textarea>
          <div class="form-actions">
            <button type="button" class="secondary" @click="closeDatasetForm">
              取消
            </button>
            <button
              type="button"
              class="primary"
              :disabled="isBusy"
              @click="saveDataset"
            >
              创建
            </button>
          </div>
        </div>

        <!-- 外层负责纵向排列；里面的一行按钮仍然保持横向排列。 -->
        <div
          v-for="dataset in pagedDatasets"
          :key="dataset.id"
          class="dataset-row-group"
        >
          <div class="list-row">
            <button
              type="button"
              class="list-select"
              :class="{ active: selectedDatasetId === dataset.id }"
              @click="selectDataset(dataset.id)"
            >
              <span class="dataset-icon">◫</span>
              <span
                ><strong>{{ dataset.name }}</strong
                ><small>{{ dataset.database_count }} 个数据库</small></span
              >
            </button>
            <button
              type="button"
              class="row-action"
              title="编辑应用领域"
              @click="openEditDataset(dataset)"
            >
              ✎
            </button>
            <button
              type="button"
              class="row-action danger"
              title="删除应用领域"
              @click="deleteDataset(dataset)"
            >
              ×
            </button>
          </div>

          <!-- 只在当前点击“编辑”的这一条数据源下方展开表单。 -->
          <div
            v-if="
              showDatasetForm && editingDataset && datasetForm.id === dataset.id
            "
            class="inline-form"
          >
            <input
              v-model="datasetForm.id"
              disabled
              placeholder="ID，例如 DEMO"
            />
            <input v-model="datasetForm.name" placeholder="应用领域名称" />
            <textarea
              v-model="datasetForm.description"
              rows="2"
              placeholder="应用领域说明"
            ></textarea>
            <div class="form-actions">
              <button type="button" class="secondary" @click="closeDatasetForm">
                取消
              </button>
              <button
                type="button"
                class="primary"
                :disabled="isBusy"
                @click="saveDataset"
              >
                保存
              </button>
            </div>
          </div>
        </div>
        <AdminPaginator
          v-model="datasetPage"
          :total="filteredDatasets.length"
          :page-size="datasetPageSize"
        />
      </aside>

      <!-- 第二栏：当前数据源在 dataset.json 中登记的数据库。 -->
      <aside class="side-panel database-panel">
        <div class="panel-title">
          <strong>数据库</strong><span>{{ databases.length }} 个</span>
        </div>
        <p class="panel-hint">
          {{ selectedDataset?.name || "请先选择应用领域" }}
        </p>
        <div class="search-bar">
          <input
            v-model.trim="databaseSearch"
            placeholder="搜索数据库名称…"
            aria-label="搜索数据库"
          />
          <select v-model="databaseEngineFilter" aria-label="引擎过滤">
            <option value="">全部引擎</option>
            <option value="Neo4j">Neo4j</option>
            <option value="MySQL">MySQL</option>
            <option value="PostgreSQL">PostgreSQL</option>
          </select>
        </div>
        <button
          type="button"
          class="secondary add-database"
          :disabled="!selectedDataset"
          @click="openCreateDatabase"
        >
          ＋ 添加数据库接入
        </button>
        <!-- 新增数据库时，表单放在“添加数据库接入”按钮下方。 -->
        <div v-if="showDatabaseForm && !editingDatabase" class="inline-form">
          <input
            v-model="databaseForm.source_key"
            placeholder="数据库键，例如 mysql_main"
          />
          <!-- 先选数据库类型；切换时向后端读取该服务端已有的真实数据库。 -->
          <select
            v-model="databaseForm.engine"
            @change="handleDatabaseEngineChange"
          >
            <option>MySQL</option>
            <option>Neo4j</option>
            <option>PostgreSQL</option>
          </select>
          <select
            v-model="databaseForm.database"
            :disabled="isDatabaseOptionsLoading || !databaseOptions.length"
          >
            <option value="" disabled>
              {{
                isDatabaseOptionsLoading
                  ? "正在读取数据库…"
                  : "请选择真实数据库"
              }}
            </option>
            <option v-for="name in databaseOptions" :key="name" :value="name">
              {{ name }}
            </option>
          </select>
          <p v-if="databaseOptionsError" class="form-field-error">
            {{ databaseOptionsError }}
          </p>
          <input
            v-model="databaseForm.display_name"
            placeholder="展示名称，例如 GutMGene"
          />
          <div class="form-actions">
            <button type="button" class="secondary" @click="closeDatabaseForm">
              取消
            </button>
            <button
              type="button"
              class="primary"
              :disabled="isBusy"
              @click="saveDatabase"
            >
              添加
            </button>
          </div>
        </div>
        <!-- 第二栏先按引擎分组，再显示每一条数据库接入。 -->
        <div
          v-for="group in filteredDatabaseGroups"
          :key="group.engine"
          class="database-engine-group"
        >
          <div class="engine-group-title">
            <strong>{{ group.engine }}</strong>
            <span>{{ group.items.length }} 个</span>
          </div>

          <!-- 与数据源栏相同：外层纵向，数据库行横向，编辑表单在对应条目下方。 -->
          <div
            v-for="database in group.items"
            :key="database.id"
            class="database-row-group"
          >
            <div class="list-row">
              <button
                type="button"
                class="list-select"
                :class="{ active: selectedDatabaseId === database.id }"
                @click="selectDatabase(database)"
              >
                <span class="database-icon">{{
                  database.engine === "Neo4j"
                    ? "⬡"
                    : database.engine === "MySQL"
                      ? "▤"
                      : "▥"
                }}</span>
                <span>
                  <strong>{{ database.name }}</strong>
                  <small>真实库：{{ database.database }}</small>
                </span>
              </button>
              <button
                type="button"
                class="row-action"
                title="编辑数据库接入"
                @click="openEditDatabase(database)"
              >
                ✎
              </button>
              <button
                type="button"
                class="row-action danger"
                title="删除数据库接入"
                @click="deleteDatabase(database)"
              >
                ×
              </button>
            </div>

            <!-- 当前被编辑的数据库，才显示自己的表单。 -->
            <div
              v-if="
                showDatabaseForm &&
                editingDatabase &&
                databaseForm.source_key === database.source_key
              "
              class="inline-form"
            >
              <input
                v-model="databaseForm.source_key"
                disabled
                placeholder="数据库键，例如 mysql_main"
              />
              <select
                v-model="databaseForm.engine"
                @change="handleDatabaseEngineChange"
              >
                <option>MySQL</option>
                <option>Neo4j</option>
                <option>PostgreSQL</option>
              </select>
              <select
                v-model="databaseForm.database"
                :disabled="isDatabaseOptionsLoading || !databaseOptions.length"
              >
                <option value="" disabled>
                  {{
                    isDatabaseOptionsLoading
                      ? "正在读取数据库…"
                      : "请选择真实数据库"
                  }}
                </option>
                <option
                  v-for="name in databaseOptions"
                  :key="name"
                  :value="name"
                >
                  {{ name }}
                </option>
              </select>
              <p v-if="databaseOptionsError" class="form-field-error">
                {{ databaseOptionsError }}
              </p>
              <input
                v-model="databaseForm.display_name"
                placeholder="展示名称，例如 GutMGene"
              />
              <div class="form-actions">
                <button
                  type="button"
                  class="secondary"
                  @click="closeDatabaseForm"
                >
                  取消
                </button>
                <button
                  type="button"
                  class="primary"
                  :disabled="isBusy"
                  @click="saveDatabase"
                >
                  保存
                </button>
              </div>
            </div>
          </div>
        </div>
        <p v-if="selectedDataset && !databases.length" class="empty-list">
          该应用领域暂未配置数据库。
        </p>
        <p
          v-else-if="selectedDataset && databases.length && !filteredDatabaseFlat.length"
          class="empty-list"
        >
          没有匹配的数据库。
        </p>
      </aside>

      <!-- 第三栏：选中数据库的实时连接状态、表结构和可编辑接入配置。 -->
      <main class="source-detail-panel">
        <div v-if="isTableDetailLoading" class="empty-state">
          正在读取字段与分页样例…
        </div>
        <template v-else-if="selectedTable">
          <header class="detail-header table-detail-header">
            <div>
              <button type="button" class="back-button" @click="returnToDatabase">
                ← 返回数据库：{{ selectedSource?.database }}
              </button>
              <p>{{ selectedTable.engine }} · {{ selectedTable.engine === "Neo4j" ? "节点标签" : "数据表" }}</p>
              <h2>{{ selectedTable.table_name }}</h2>
              <span>{{ selectedTable.database }} · 管理员字段与真实数据样例</span>
            </div>
            <div class="detail-actions">
              <b class="online">● 只读预览</b>
              <span class="page-badge">第 {{ selectedTable.page }} 页</span>
            </div>
          </header>
          <div v-if="tableDetailError" class="notice error">{{ tableDetailError }}</div>
          <template v-else>
            <section class="preview-summary">
              <article>
                <b>{{ selectedTable.columns.length }}</b><span>字段数</span>
              </article>
              <article>
                <b>{{ formatNumber(selectedTable.total_rows) }}</b>
                <span>{{ selectedTable.row_count_is_estimate ? "估算总行数" : "总行数" }}</span>
              </article>
              <article>
                <b>{{ selectedTable.rows.length }}</b><span>本页样例行</span>
              </article>
            </section>
            <section class="field-section">
              <div class="table-section-head">
                <h3>字段结构</h3>
                <span>字段名 · 类型 · 可空性</span>
              </div>
              <div class="field-grid">
                <article v-for="column in selectedTable.columns" :key="column.name">
                  <strong>{{ column.name }}</strong>
                  <span>{{ column.data_type || "未知类型" }}</span>
                  <small>{{ column.nullable ? "允许为空" : "非空" }}</small>
                </article>
              </div>
            </section>
            <section class="sample-section">
              <div class="table-section-head">
                <h3>真实数据样例</h3>
                <span>后端分页读取 · 每页 {{ selectedTable.page_size }} 行</span>
              </div>
              <div v-if="!selectedTable.rows.length" class="empty-tables">
                当前页没有数据记录。
              </div>
              <div v-else class="sample-table-wrap">
                <table class="sample-table">
                  <thead>
                    <tr><th v-for="column in selectedTable.columns" :key="column.name">{{ column.name }}</th></tr>
                  </thead>
                  <tbody>
                    <tr v-for="(row, index) in selectedTable.rows" :key="index">
                      <td v-for="column in selectedTable.columns" :key="column.name">{{ formatPreviewValue(row[column.name]) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <AdminPaginator
                v-model="tablePreviewPage"
                :total="selectedTable.total_rows"
                :page-size="selectedTable.page_size"
              />
            </section>
          </template>
        </template>
        <div v-else-if="isLoading" class="empty-state">
          正在读取数据库结构与统计信息…
        </div>
        <template v-else-if="selectedSource">
          <header class="detail-header">
            <div>
              <p>{{ selectedSource.engine }} 数据库</p>
              <h2>{{ selectedSource.database }}</h2>
              <span
                >{{ selectedDataset?.name }} ·
                {{ selectedSource.description }}</span
              >
            </div>
            <div class="detail-actions">
              <b :class="selectedSource.available ? 'online' : 'offline'">{{
                selectedSource.available ? "● 已连接" : "● 不可用"
              }}</b>
              <button
                type="button"
                class="secondary"
                @click="openEditDatabase(selectedSource)"
              >
                编辑接入
              </button>
            </div>
          </header>
          <div v-if="!selectedSource.available" class="notice error">
            无法连接此数据库：{{ selectedSource.error }}
          </div>
          <p
            v-if="!selectedSource.available && selectedSource.connection_hint"
            class="source-hint"
          >
            {{ selectedSource.connection_hint }}
          </p>
          <template v-else>
            <div class="stats">
              <article>
                <b>{{ selectedSource.table_count }}</b
                ><span>{{
                  selectedSource.engine === "Neo4j" ? "节点标签" : "数据表"
                }}</span>
              </article>
              <article>
                <b>{{ formatNumber(selectedSource.total_rows) }}</b
                ><span>{{
                  selectedSource.engine === "Neo4j"
                    ? "节点总数"
                    : hasEstimatedRowCounts
                      ? "估算总行数"
                      : "数据总行数"
                }}</span>
              </article>
              <article>
                <b>{{ selectedSource.engine }}</b
                ><span>数据库类型</span>
              </article>
            </div>
            <section class="table-section">
              <div class="table-section-head">
                <h3>
                  {{
                    selectedSource.engine === "Neo4j"
                      ? "标签与节点数量"
                      : "数据表与行数"
                  }}
                </h3>
                <span>{{ selectedSource.table_count }} 项</span>
              </div>
              <div class="search-bar" style="padding: 0 0 10px">
                <input
                  v-model.trim="tableSearch"
                  :placeholder="selectedSource.engine === 'Neo4j' ? '搜索标签…' : '搜索数据表…'"
                  aria-label="搜索表或标签"
                />
              </div>
              <div v-if="!selectedSource.tables.length" class="empty-tables">
                当前数据库未发现可读取的数据表。
              </div>
              <div v-else class="table-list">
                <!-- 表头和每一行使用同一套 grid 列定义，三列会始终竖直对齐。 -->
                <div class="table-list-header">
                  <span></span>
                  <span>{{
                    selectedSource.engine === "Neo4j" ? "标签" : "数据表"
                  }}</span>
                  <span>类型</span>
                  <span>{{
                    selectedSource.engine === "Neo4j" ? "节点数" : "行数"
                  }}</span>
                </div>
                <button
                  v-for="table in pagedTables"
                  :key="table.name"
                  type="button"
                  class="table-row"
                  :class="{ active: selectedTable?.table_name === table.name }"
                  @click="selectTable(table)"
                >
                  <span class="table-icon">{{
                    selectedSource.engine === "Neo4j" ? "◇" : "▦"
                  }}</span
                  ><strong>{{ table.name }}</strong
                  ><em>{{ table.kind }}</em
                  ><b
                    >{{ table.row_count_is_estimate ? "约 " : "" }}{{ formatNumber(table.row_count) }}
                    {{ selectedSource.engine === "Neo4j" ? "节点" : "行" }}</b
                  >
                </button>
              </div>
            </section>
          </template>
        </template>
        <div v-else class="empty-state">从左侧选择一个应用领域和数据库。</div>
      </main>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from "vue";
import { useRoute } from "vue-router";
import axios from "axios";
import appConfig from "../../config.js";
import AdminPaginator from "../../components/admin/AdminPaginator.vue";

// 三栏状态：数据源列表、当前数据源、当前数据源下的数据库、当前数据库详情。
const datasets = ref([]);
const databases = ref([]);
const selectedDatasetId = ref("");
const selectedDatabaseId = ref("");
const selectedSource = ref(null);
const selectedTable = ref(null);
const selectedTableName = ref("");
const isTableDetailLoading = ref(false);
const tableDetailError = ref("");
const isLoading = ref(false);
const isBusy = ref(false);
const pageError = ref("");
const successMessage = ref("");

// 创建/编辑表单共用一份状态；editing 为 true 时执行 PUT，否则执行 POST。
const showDatasetForm = ref(false);
const editingDataset = ref(false);
const datasetForm = reactive({ id: "", name: "", description: "" });
const showDatabaseForm = ref(false);
const editingDatabase = ref(false);
const databaseForm = reactive({
  source_key: "",
  engine: "MySQL",
  database: "",
  display_name: "",
});
// 真实数据库名不是手填：由后端连接服务端后，读取到这里供 select 使用。
const databaseOptions = ref([]);
const isDatabaseOptionsLoading = ref(false);
const databaseOptionsError = ref("");

// ── 搜索过滤 ──
const datasetSearch = ref("");
const databaseSearch = ref("");
const databaseEngineFilter = ref("");
const tableSearch = ref("");

// ── 本地分页 ──
const datasetPage = ref(1);
const datasetPageSize = 10;
const tablePage = ref(1);
const tablePageSize = 20;
const tablePreviewPage = ref(1);
const route = useRoute();

// 过滤后的数据源列表
const filteredDatasets = computed(() => {
  if (!datasetSearch.value) return datasets.value;
  const q = datasetSearch.value.toLowerCase();
  return datasets.value.filter(
    (item) =>
      item.name?.toLowerCase().includes(q) ||
      item.id?.toLowerCase().includes(q),
  );
});

// 分页后的数据源列表
const pagedDatasets = computed(() => {
  const start = (datasetPage.value - 1) * datasetPageSize;
  return filteredDatasets.value.slice(start, start + datasetPageSize);
});

// 过滤后的数据库（按名称）
const filteredDatabases = computed(() => {
  let items = databases.value;
  if (databaseSearch.value) {
    const q = databaseSearch.value.toLowerCase();
    items = items.filter(
      (item) =>
        item.name?.toLowerCase().includes(q) ||
        item.database?.toLowerCase().includes(q),
    );
  }
  return items;
});

// 过滤后按引擎分组
const filteredDatabaseGroups = computed(() =>
  ["Neo4j", "MySQL", "PostgreSQL"]
    .map((engine) => ({
      engine,
      items: filteredDatabases.value.filter(
        (item) =>
          item.engine === engine &&
          (!databaseEngineFilter.value || item.engine === databaseEngineFilter.value),
      ),
    }))
    .filter((group) => group.items.length),
);

// 过滤后打平（用于判断空状态）
const filteredDatabaseFlat = computed(() =>
  filteredDatabaseGroups.value.flatMap((g) => g.items),
);

// 过滤后的表/标签
const filteredTables = computed(() => {
  if (!selectedSource.value?.tables) return [];
  if (!tableSearch.value) return selectedSource.value.tables;
  const q = tableSearch.value.toLowerCase();
  return selectedSource.value.tables.filter((t) =>
    t.name?.toLowerCase().includes(q),
  );
});

// 分页后的表/标签
const pagedTables = computed(() => {
  const start = (tablePage.value - 1) * tablePageSize;
  return filteredTables.value.slice(start, start + tablePageSize);
});

// 关系库总览使用系统元数据的估算行数，避免为展示数字扫描整张大表。
const hasEstimatedRowCounts = computed(() =>
  Boolean(selectedSource.value?.tables?.some((table) => table.row_count_is_estimate)),
);

// 搜索条件变化时重置页码
watch(datasetSearch, () => {
  datasetPage.value = 1;
});
watch([databaseSearch, databaseEngineFilter], () => {
  /* 数据库栏暂不分页，整个面板滚动 */
});
watch(tableSearch, () => {
  tablePage.value = 1;
});
watch(tablePreviewPage, () => {
  if (selectedTableName.value) loadTablePreview(selectedTableName.value);
});
watch(
  () => [route.query.dataset, route.query.source, route.query.table],
  async ([datasetId, sourceKey, tableName]) => {
    // Mapping 页的“核验源字段”深链使用路由参数，仍由后端读取数据库。
    if (!datasetId || !sourceKey) return;
    try {
      await loadDatasets(
        String(datasetId),
        String(sourceKey),
        tableName ? String(tableName) : "",
      );
    } catch (error) {
      pageError.value = error.response?.data?.error || "无法打开映射对应的数据源。";
    }
  },
);

const selectedDataset = computed(
  () =>
    datasets.value.find((item) => item.id === selectedDatasetId.value) || null,
);
const headers = () => ({
  Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
});
const formatNumber = (number) =>
  new Intl.NumberFormat("zh-CN").format(Number(number) || 0);
const formatPreviewValue = (value) => {
  if (value === null || value === undefined) return "—";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
};

function resetMessages() {
  pageError.value = "";
  successMessage.value = "";
}

async function loadDatasets(
  preferredId = selectedDatasetId.value,
  preferredSourceKey = "",
  preferredTableName = "",
) {
  // 读取 backend/data 下所有 dataset.json，渲染第一栏应用领域。
  const { data } = await axios.get(`${appConfig.API_BASE_URL}/admin/datasets`, {
    headers: headers(),
  });
  datasets.value = data.items || [];
  const targetId = datasets.value.some((item) => item.id === preferredId)
    ? preferredId
    : datasets.value[0]?.id;
  if (targetId) {
    await selectDataset(targetId, preferredSourceKey, preferredTableName);
  }
  else {
    selectedDatasetId.value = "";
    databases.value = [];
    selectedSource.value = null;
    selectedTable.value = null;
    selectedTableName.value = "";
  }
}

async function selectDataset(datasetId, preferredSourceKey = "", preferredTableName = "") {
  // 点击第一栏：只加载该应用领域的数据库接入，作为第二栏内容。
  selectedDatasetId.value = datasetId;
  selectedDatabaseId.value = "";
  selectedSource.value = null;
  selectedTable.value = null;
  selectedTableName.value = "";
  tableDetailError.value = "";
  closeDatabaseForm();
  const { data } = await axios.get(
    `${appConfig.API_BASE_URL}/admin/datasets/${encodeURIComponent(datasetId)}/databases`,
    { headers: headers() },
  );
  databases.value = data.items || [];
  const target = databases.value.find(
    (database) => database.source_key === preferredSourceKey,
  ) || databases.value[0];
  if (target) await selectDatabase(target, preferredTableName);
}

async function selectDatabase(database, preferredTableName = "") {
  // 点击第二栏：继续请求已有的数据库详情接口，填充第三栏。
  selectedDatabaseId.value = database.id;
  selectedTable.value = null;
  selectedTableName.value = "";
  tableDetailError.value = "";
  isLoading.value = true;
  pageError.value = "";
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/data-sources/${encodeURIComponent(database.id)}`,
      { headers: headers() },
    );
    selectedSource.value = data;
    const table = preferredTableName && data.tables?.find(
      (item) => item.name === preferredTableName,
    );
    if (table) await selectTable(table);
  } catch (error) {
    pageError.value = error.response?.data?.error || "无法读取数据库详情。";
  } finally {
    isLoading.value = false;
  }
}

async function selectTable(table) {
  selectedTableName.value = table.name;
  if (tablePreviewPage.value !== 1) {
    // 页码变更监听会加载第 1 页，避免同一次点击发出两个预览请求。
    tablePreviewPage.value = 1;
    return;
  }
  await loadTablePreview(table.name);
}

async function loadTablePreview(tableName) {
  if (!selectedSource.value || !tableName) return;
  isTableDetailLoading.value = true;
  tableDetailError.value = "";
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/data-sources/${encodeURIComponent(selectedSource.value.id)}/tables/${encodeURIComponent(tableName)}`,
      {
        params: { page: tablePreviewPage.value, page_size: tablePageSize },
        headers: headers(),
      },
    );
    selectedTable.value = data;
  } catch (error) {
    selectedTable.value = {
      table_name: tableName,
      engine: selectedSource.value.engine,
      database: selectedSource.value.database,
      columns: [],
      rows: [],
      total_rows: 0,
      page: tablePreviewPage.value,
      page_size: tablePageSize,
    };
    tableDetailError.value = error.response?.data?.error || "无法读取字段和数据样例。";
  } finally {
    isTableDetailLoading.value = false;
  }
}

function returnToDatabase() {
  selectedTable.value = null;
  selectedTableName.value = "";
  tableDetailError.value = "";
  tablePreviewPage.value = 1;
}

function openCreateDataset() {
  Object.assign(datasetForm, { id: "", name: "", description: "" });
  editingDataset.value = false;
  showDatasetForm.value = true;
}
function openEditDataset(dataset) {
  Object.assign(datasetForm, {
    id: dataset.id,
    name: dataset.name,
    description: dataset.description,
  });
  editingDataset.value = true;
  showDatasetForm.value = true;
}
function closeDatasetForm() {
  showDatasetForm.value = false;
}

async function saveDataset() {
  resetMessages();
  isBusy.value = true;
  try {
    if (editingDataset.value) {
      await axios.put(
        `${appConfig.API_BASE_URL}/admin/datasets/${encodeURIComponent(datasetForm.id)}`,
        { name: datasetForm.name, description: datasetForm.description },
        { headers: headers() },
      );
      successMessage.value = "应用领域信息已保存。";
    } else {
      await axios.post(
        `${appConfig.API_BASE_URL}/admin/datasets`,
        datasetForm,
        { headers: headers() },
      );
      successMessage.value = "应用领域目录与 dataset.json 已创建。";
    }
    const targetId = datasetForm.id.toUpperCase();
    closeDatasetForm();
    await loadDatasets(targetId);
  } catch (error) {
    pageError.value = error.response?.data?.error || "保存应用领域失败。";
  } finally {
    isBusy.value = false;
  }
}

async function deleteDataset(dataset) {
  if (
    !window.confirm(
      `确定删除应用领域「${dataset.name}」吗？\n会删除 backend/data/${dataset.id} 本地资产；不会删除真实数据库。`,
    )
  )
    return;
  resetMessages();
  isBusy.value = true;
  try {
    const { data } = await axios.delete(
      `${appConfig.API_BASE_URL}/admin/datasets/${encodeURIComponent(dataset.id)}`,
      { headers: headers() },
    );
    successMessage.value = data.message;
    await loadDatasets();
  } catch (error) {
    pageError.value = error.response?.data?.error || "删除应用领域失败。";
  } finally {
    isBusy.value = false;
  }
}

async function loadDatabaseOptions(engine) {
  // 只读请求：后端执行 SHOW DATABASES / SHOW DATABASES / pg_database 查询。
  isDatabaseOptionsLoading.value = true;
  databaseOptionsError.value = "";
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/database-options`,
      { params: { engine }, headers: headers() },
    );
    const options = data.items || [];

    // 编辑旧配置时，保留当前值；同时仍优先展示服务器实际读取到的库名。
    if (databaseForm.database && !options.includes(databaseForm.database)) {
      options.unshift(databaseForm.database);
    }
    databaseOptions.value = options;
    if (!databaseForm.database && options.length) {
      databaseForm.database = options[0];
    }
  } catch (error) {
    databaseOptions.value = [];
    databaseOptionsError.value =
      error.response?.data?.error || "无法读取数据库服务器中的数据库列表。";
  } finally {
    isDatabaseOptionsLoading.value = false;
  }
}

async function handleDatabaseEngineChange() {
  // 用户换了 MySQL / Neo4j / PostgreSQL 后，旧库名可能无效，必须重新选择。
  databaseForm.database = "";
  await loadDatabaseOptions(databaseForm.engine);
}

async function openCreateDatabase() {
  Object.assign(databaseForm, {
    source_key: "",
    engine: "MySQL",
    database: "",
    display_name: "",
  });
  editingDatabase.value = false;
  showDatabaseForm.value = true;
  await loadDatabaseOptions(databaseForm.engine);
}
async function openEditDatabase(database) {
  Object.assign(databaseForm, {
    source_key: database.source_key,
    engine: database.engine,
    database: database.database,
    display_name: database.name,
  });
  editingDatabase.value = true;
  showDatabaseForm.value = true;
  await loadDatabaseOptions(databaseForm.engine);
}
function closeDatabaseForm() {
  showDatabaseForm.value = false;
  databaseOptionsError.value = "";
}

async function saveDatabase() {
  if (!selectedDatasetId.value) return;
  resetMessages();
  isBusy.value = true;
  try {
    const baseUrl = `${appConfig.API_BASE_URL}/admin/datasets/${encodeURIComponent(selectedDatasetId.value)}/databases`;
    if (editingDatabase.value) {
      await axios.put(
        `${baseUrl}/${encodeURIComponent(databaseForm.source_key)}`,
        databaseForm,
        { headers: headers() },
      );
      successMessage.value = "数据库接入信息已保存。";
    } else {
      await axios.post(baseUrl, databaseForm, { headers: headers() });
      successMessage.value = "数据库接入已添加。";
    }
    const sourceKey = databaseForm.source_key;
    closeDatabaseForm();
    await selectDataset(selectedDatasetId.value);
    const target = databases.value.find(
      (item) => item.source_key === sourceKey,
    );
    if (target) await selectDatabase(target);
  } catch (error) {
    pageError.value = error.response?.data?.error || "保存数据库接入失败。";
  } finally {
    isBusy.value = false;
  }
}

async function deleteDatabase(database) {
  if (
    !window.confirm(
      `确定删除数据库接入「${database.name}」吗？\n不会删除真实数据库，只移除 FQMA 接入配置。`,
    )
  )
    return;
  resetMessages();
  isBusy.value = true;
  try {
    const url = `${appConfig.API_BASE_URL}/admin/datasets/${encodeURIComponent(selectedDatasetId.value)}/databases/${encodeURIComponent(database.source_key)}`;
    const { data } = await axios.delete(url, { headers: headers() });
    successMessage.value = data.message;
    await selectDataset(selectedDatasetId.value);
  } catch (error) {
    pageError.value = error.response?.data?.error || "删除数据库接入失败。";
  } finally {
    isBusy.value = false;
  }
}

onMounted(async () => {
  try {
    await loadDatasets(
      route.query.dataset ? String(route.query.dataset) : undefined,
      route.query.source ? String(route.query.source) : "",
      route.query.table ? String(route.query.table) : "",
    );
  } catch (error) {
    pageError.value = error.response?.data?.error || "无法读取应用领域列表。";
  }
});
</script>

<style scoped>
.source-page {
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
.source-workspace {
  display: grid;
  grid-template-columns: 245px 285px minmax(0, 1fr);
  min-height: 610px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 18px;
  background: var(--surface-solid);
  box-shadow: var(--shadow-soft);
}
.side-panel {
  min-width: 0;
  padding: 17px 12px;
  background: var(--surface-soft);
}
.dataset-panel,
.database-panel {
  border-right: 1px solid var(--line);
}
.panel-title {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 0 9px 12px;
  color: var(--text);
}
.panel-title span,
.panel-hint {
  color: var(--muted);
  font-size: 12px;
}
.panel-hint {
  margin: -4px 9px 10px;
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
.database-engine-group {
  margin-top: 12px;
}
.engine-group-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 9px 6px;
  color: #5275bb;
  font-size: 11px;
}
.engine-group-title strong {
  letter-spacing: 0.04em;
}
.engine-group-title span {
  color: var(--muted);
}
.dataset-row-group,
.database-row-group {
  /* 外层为纵向：列表行在上，编辑表单只会出现在它自己的下面。 */
  display: flex;
  flex-direction: column;
}
.list-row {
  /* 内层为横向：数据源名称、编辑、删除按钮排成一行。 */
  display: flex;
  align-items: center;
  gap: 2px;
}
.list-select {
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
.list-select:hover {
  background: rgba(61, 125, 255, 0.08);
}
.list-select.active {
  background: #eaf1ff;
  color: #2465e2;
}
.list-select > span:last-child {
  display: grid;
  min-width: 0;
  gap: 3px;
}
.list-select strong {
  overflow: hidden;
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.list-select small {
  overflow: hidden;
  color: var(--muted);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dataset-icon,
.database-icon {
  padding-top: 2px;
  color: #5e8df0;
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
.add-button,
.add-database {
  min-height: 36px;
}
.add-database {
  width: calc(100% - 18px);
  margin: 0 9px 10px;
}
.inline-form {
  display: grid;
  gap: 7px;
  margin: 0 5px 12px;
  padding: 10px;
  border: 1px solid #cbd8f1;
  border-radius: 10px;
  background: #fff;
}
.inline-form input,
.inline-form textarea,
.inline-form select {
  width: 100%;
  box-sizing: border-box;
  padding: 7px 8px;
  border: 1px solid #cbd8f1;
  border-radius: 7px;
  font: inherit;
  font-size: 12px;
}
.form-field-error {
  margin: -2px 0 0;
  color: #bd4c59;
  font-size: 11px;
  line-height: 1.4;
}
.form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
}
.source-detail-panel {
  min-width: 0;
  background: #fbfdff;
}
.detail-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  padding: 22px;
  border-bottom: 1px solid var(--line);
}
.detail-header p {
  margin: 0 0 5px;
  color: #6680b4;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.08em;
}
.detail-header h2 {
  margin: 0 0 6px;
  font-size: 22px;
}
.detail-header span {
  color: var(--muted);
  font-size: 12px;
}
.detail-actions {
  display: grid;
  flex: 0 0 auto;
  justify-items: end;
  gap: 8px;
}
.detail-actions b,
.detail-actions button {
  white-space: nowrap;
}
.detail-actions button {
  min-width: 92px;
}
.back-button {
  margin: 0 0 9px;
  padding: 0;
  border: 0;
  background: transparent;
  color: #416bc2;
  font: inherit;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.back-button:hover {
  color: #1f56bb;
  text-decoration: underline;
}
.page-badge {
  padding: 3px 8px;
  border-radius: 999px;
  background: #edf3ff;
  color: #416bc2 !important;
  font-size: 11px !important;
  font-weight: 700;
}
.online {
  color: #16815b;
}
.offline {
  color: #bd4c59;
}
.stats {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  padding: 20px 22px;
}
.stats article {
  display: grid;
  gap: 5px;
  padding: 14px;
  border: 1px solid #e1e8f5;
  border-radius: 10px;
  background: #fff;
}
.stats b {
  color: #2d5ea9;
  font-size: 20px;
}
.stats span {
  color: var(--muted);
  font-size: 12px;
}
.table-section {
  padding: 0 22px 22px;
}
.table-section-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.table-section-head h3 {
  font-size: 15px;
}
.table-section-head span {
  color: var(--muted);
  font-size: 12px;
}
.table-list {
  overflow: hidden;
  border: 1px solid #e1e8f5;
  border-radius: 10px;
  background: #fff;
}
.table-list-header,
.table-row {
  display: grid;
  /* 图标 | 表名（占剩余空间） | 类型 | 行数：不能让“类型/行数”漂到最右边。 */
  grid-template-columns: 28px minmax(180px, 1fr) 90px 100px;
  align-items: center;
  gap: 8px;
  padding: 11px 13px;
  font-size: 13px;
}
.table-list-header {
  padding-top: 9px;
  padding-bottom: 9px;
  border-bottom: 1px solid #dce6f5;
  background: #f7faff;
  color: #6e7f9c;
  font-size: 11px;
  font-weight: 700;
}
.table-list-header span:last-child {
  text-align: right;
}
.table-row {
  width: 100%;
  border: 0;
  border-bottom: 1px solid #eef2f8;
  background: #fff;
  color: var(--text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.table-row:hover {
  background: #f5f8ff;
}
.table-row.active {
  background: #eaf1ff;
}
.table-row:last-child {
  border-bottom: 0;
}
.table-icon {
  color: #5e8df0;
}
.table-list em {
  min-width: 0;
  overflow: hidden;
  color: var(--muted);
  font-size: 11px;
  font-style: normal;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.table-row > strong {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.table-list b {
  min-width: 0;
  overflow: hidden;
  color: #416bc2;
  font-size: 12px;
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.preview-summary {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  padding: 20px 22px;
}
.preview-summary article {
  display: grid;
  gap: 5px;
  padding: 14px;
  border: 1px solid #e1e8f5;
  border-radius: 10px;
  background: #fff;
}
.preview-summary b {
  color: #2d5ea9;
  font-size: 20px;
}
.preview-summary span {
  color: var(--muted);
  font-size: 12px;
}
.field-section,
.sample-section {
  padding: 0 22px 22px;
}
.field-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  margin-top: 10px;
}
.field-grid article {
  display: grid;
  gap: 4px;
  padding: 11px;
  border: 1px solid #e1e8f5;
  border-radius: 9px;
  background: #fff;
}
.field-grid strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}
.field-grid span,
.field-grid small {
  color: var(--muted);
  font-size: 11px;
}
.sample-table-wrap {
  max-width: 100%;
  margin-top: 10px;
  overflow: auto;
  border: 1px solid #e1e8f5;
  border-radius: 10px;
  background: #fff;
}
.sample-table {
  width: 100%;
  min-width: 640px;
  border-collapse: collapse;
  font-size: 12px;
}
.sample-table th,
.sample-table td {
  max-width: 260px;
  padding: 10px 12px;
  border-bottom: 1px solid #eef2f8;
  overflow: hidden;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sample-table th {
  position: sticky;
  top: 0;
  background: #f7faff;
  color: #526f9f;
  font-weight: 800;
}
.sample-table tbody tr:last-child td {
  border-bottom: 0;
}
.notice {
  margin: 0 0 14px;
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 13px;
}
.notice.success {
  background: #e7f8f0;
  color: #16815b;
}
.notice.error {
  background: #fff0f0;
  color: #bd4c59;
}
.source-hint {
  margin: -4px 22px 18px;
  padding: 10px 12px;
  border-left: 3px solid #f2a446;
  border-radius: 0 8px 8px 0;
  background: #fff8eb;
  color: #8a5a1e;
  font-size: 12px;
  line-height: 1.6;
}
.empty-state,
.empty-list,
.empty-tables {
  color: var(--muted);
  font-size: 13px;
}
.empty-state {
  display: grid;
  min-height: 100%;
  place-items: center;
}
.empty-list {
  padding: 12px 9px;
}
.empty-tables {
  padding: 26px;
  border: 1px dashed #cbd8f1;
  border-radius: 10px;
  text-align: center;
}
.primary,
.secondary {
  min-height: 32px;
  padding: 0 12px;
  border-radius: 8px;
  font-size: 12px;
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
  background: #fff;
  color: #416bc2;
}
button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
@media (max-width: 980px) {
  .source-page {
    padding: 24px;
  }
  .source-workspace {
    grid-template-columns: 1fr;
  }
  .side-panel {
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
  .detail-header {
    align-items: flex-start;
  }
}
</style>
