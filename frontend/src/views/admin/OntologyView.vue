<template>
  <section class="ontology-page">
    <header class="page-header">
      <div>
        <h1>本体管理</h1>
        <p>
          导入、查看和维护领域本体；保存前必须通过 RDF/XML 或 Turtle 语法校验。
        </p>
      </div>
      <div class="header-actions">
        <button type="button" class="create-button" @click="openCreateOntology">
          ＋ 新建本体
        </button>
        <label class="import-button" :class="{ disabled: isUploading }">
          <input
            ref="fileInput"
            type="file"
            accept=".owl,.rdf,.xml,.ttl"
            @change="uploadOntology"
          />
          {{ isUploading ? "导入中…" : "⇧ 导入本体" }}
        </label>
      </div>
    </header>

    <div v-if="pageError" class="notice error">{{ pageError }}</div>
    <div v-if="deleteMessage" class="notice success">
      {{ deleteMessage }}
    </div>
    <div v-if="!pageError" class="ontology-workspace">
      <aside class="ontology-list-panel">
        <div class="panel-title">
          <strong>本体列表</strong><span>{{ ontologies.length }} 个</span>
        </div>
        <div class="search-bar">
          <input
            v-model.trim="ontologySearch"
            placeholder="搜索本体名称…"
            aria-label="搜索本体"
          />
          <select v-model="ontologyFilterType" aria-label="类型过滤">
            <option value="">全部类型</option>
            <option value="built_in">系统主本体</option>
            <option value="custom">自定义导入</option>
          </select>
          <select v-model="ontologyFilterDataset" aria-label="数据源过滤">
            <option value="">全部数据源</option>
            <option
              v-for="dataset in datasets"
              :key="dataset.id"
              :value="dataset.id"
            >
              {{ dataset.name }}
            </option>
          </select>
        </div>
        <!-- 新建本体时，先选择名称和所属数据源。 -->
        <div v-if="showOntologyForm && !editingOntology" class="inline-form">
          <input v-model="ontologyForm.name" placeholder="本体名称" />
          <select v-model="ontologyForm.dataset_id">
            <option
              v-for="dataset in datasets"
              :key="dataset.id"
              :value="dataset.id"
            >
              {{ dataset.name }}
            </option>
          </select>
          <div class="form-actions">
            <button type="button" class="secondary" @click="closeOntologyForm">
              取消
            </button>
            <button
              type="button"
              class="primary"
              :disabled="isBusy"
              @click="saveOntologyMetadata"
            >
              创建
            </button>
          </div>
        </div>
        <section
          v-for="group in filteredOntologyGroups"
          :key="group.datasetId"
          class="ontology-group"
        >
          <p>{{ group.datasetName }}</p>
          <div
            v-for="ontology in group.items"
            :key="ontology.id"
            class="ontology-row-group"
          >
            <div class="ontology-row">
              <button
                class="ontology-item"
                :class="{ active: selectedId === ontology.id }"
                type="button"
                @click="selectOntology(ontology.id)"
              >
                <span class="ontology-icon">◈</span>
                <span class="ontology-item-copy">
                  <strong>{{ ontology.name }}</strong>
                  <small>
                    {{
                      ontology.kind === "built_in" ? "系统主本体" : "自定义导入"
                    }}
                    · {{ formatSize(ontology.size) }}
                    <em v-if="ontology.active" class="active-label"
                      >当前生效</em
                    >
                  </small>
                </span>
              </button>
              <button
                type="button"
                class="runtime-toggle"
                :class="{ enabled: ontology.active }"
                role="switch"
                :aria-checked="ontology.active"
                :aria-label="ontology.active ? '停用本体' : '启用本体'"
                :title="
                  ontology.active
                    ? '停用并回退系统主本体'
                    : '启用为当前运行时本体'
                "
                :disabled="
                  isBusy ||
                  isDirty ||
                  (ontology.kind === 'built_in' && ontology.active)
                "
                @click="toggleOntologyActive(ontology)"
              >
                <span></span>
              </button>
              <button
                class="row-action"
                type="button"
                title="编辑本体信息"
                @click="openEditOntology(ontology)"
              >
                ✎
              </button>
              <button
                class="row-action danger"
                type="button"
                title="删除本体"
                :disabled="ontology.kind === 'built_in' || ontology.active"
                @click="deleteOntology(ontology.id)"
              >
                ×
              </button>
            </div>
            <!-- 编辑表单只显示在当前本体下方。 -->
            <div
              v-if="
                showOntologyForm &&
                editingOntology &&
                ontologyForm.id === ontology.id
              "
              class="inline-form"
            >
              <input v-model="ontologyForm.name" placeholder="本体名称" />
              <select
                v-model="ontologyForm.dataset_id"
                :disabled="ontology.kind === 'built_in'"
              >
                <option
                  v-for="dataset in datasets"
                  :key="dataset.id"
                  :value="dataset.id"
                >
                  {{ dataset.name }}
                </option>
              </select>
              <div class="form-actions">
                <button
                  type="button"
                  class="secondary"
                  @click="closeOntologyForm"
                >
                  取消
                </button>
                <button
                  type="button"
                  class="primary"
                  :disabled="isBusy"
                  @click="saveOntologyMetadata"
                >
                  保存
                </button>
              </div>
            </div>
          </div>
        </section>
        <p v-if="!ontologies.length" class="empty-list">暂无本体文件。</p>
        <p
          v-else-if="ontologies.length && !filteredOntologyGroups.length"
          class="empty-list"
        >
          没有匹配的本体。
        </p>
      </aside>

      <main class="editor-panel">
        <template v-if="selectedOntology">
          <div class="editor-header">
            <div>
              <h2>{{ selectedOntology.name }}</h2>
              <p>{{ selectedOntology.description }}</p>
            </div>
            <span class="file-badge">{{ selectedOntology.filename }}</span>
          </div>
          <div class="editor-toolbar">
            <span>{{
              selectedOntology.kind === "built_in"
                ? "RDF/XML · 系统本体"
                : "已导入本体"
            }}</span>
            <!-- 自定义本体可移动到其他数据源；系统主本体必须固定在自己的数据源。 -->
            <label
              v-if="selectedOntology.kind === 'custom'"
              class="dataset-assignment"
            >
              <span>所属数据源</span>
              <select
                :value="selectedOntology.dataset_id"
                :disabled="isBusy || isDirty"
                @change="assignOntology($event.target.value)"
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
            <span v-else class="builtin-dataset">
              所属数据源：{{ selectedOntology.dataset_name }}
            </span>
            <span v-if="isDirty" class="dirty-dot">● 有未保存修改</span>
            <span v-else
              >最后更新：{{ formatTime(selectedOntology.updated_at) }}</span
            >
            <div class="toolbar-actions">
              <button
                type="button"
                class="secondary"
                :class="{ selected: viewMode === 'editor' }"
                @click="viewMode = 'editor'"
              >
                ✎ 代码编辑
              </button>
              <button
                type="button"
                class="secondary"
                :class="{ selected: viewMode === 'graph' }"
                :disabled="isDirty"
                title="图谱展示读取已经保存到文件的版本"
                @click="viewMode = 'graph'"
              >
                ◉ 本体图谱
              </button>
              <button
                type="button"
                class="secondary"
                :disabled="isBusy"
                @click="checkSyntax"
              >
                检查语法</button
              ><button
                type="button"
                class="primary"
                :disabled="isBusy || !isDirty"
                @click="saveOntology"
              >
                保存本体
              </button>
            </div>
          </div>
          <p v-if="isDirty && viewMode === 'editor'" class="graph-hint">
            请先保存本体后再打开图谱，避免图谱与编辑器内容不一致。
          </p>
          <textarea
            v-if="viewMode === 'editor'"
            v-model="editorContent"
            class="ontology-editor"
            spellcheck="false"
            aria-label="本体编辑器"
          ></textarea>
          <OntologyWebVowl v-else :ontology-id="selectedId" />
          <div
            v-if="validationMessage"
            class="notice"
            :class="validationOk ? 'success' : 'error'"
          >
            {{ validationMessage }}
          </div>
        </template>
        <div v-else class="editor-empty">正在加载本体列表…</div>
      </main>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from "vue";
import axios from "axios";
import appConfig from "../../config.js";
import OntologyWebVowl from "../../components/admin/OntologyWebVowl.vue";

// 页面状态：左侧本体列表、右侧当前本体、编辑器内容及各种提示信息。
const ontologies = ref([]);
const datasets = ref([]);
const selectedId = ref("");
const selectedOntology = ref(null);
const editorContent = ref("");
const savedContent = ref("");
const pageError = ref("");
const validationMessage = ref("");
const validationOk = ref(false);
const isBusy = ref(false);
const isUploading = ref(false);
const fileInput = ref(null);
const deleteMessage = ref("");
const showOntologyForm = ref(false);
const editingOntology = ref(false);
// 编辑器和 WebVOWL 图谱共用同一份当前本体。
const viewMode = ref("editor");
const ontologyForm = reactive({ id: "", name: "", dataset_id: "" });

// 编辑内容与上次保存内容不同，说明用户修改过本体但尚未保存。
const isDirty = computed(() => editorContent.value !== savedContent.value);

// ── 搜索过滤 ──
const ontologySearch = ref("");
const ontologyFilterType = ref("");
const ontologyFilterDataset = ref("");

// 先过滤再按数据源分组
const filteredOntologies = computed(() => {
  let items = ontologies.value;
  if (ontologySearch.value) {
    const q = ontologySearch.value.toLowerCase();
    items = items.filter(
      (item) =>
        item.name?.toLowerCase().includes(q) ||
        item.filename?.toLowerCase().includes(q),
    );
  }
  if (ontologyFilterType.value) {
    items = items.filter((item) => item.kind === ontologyFilterType.value);
  }
  if (ontologyFilterDataset.value) {
    items = items.filter(
      (item) => item.dataset_id === ontologyFilterDataset.value,
    );
  }
  return items;
});

// 左侧按”数据源 → 本体文件”分组；同一数据源下可有一个系统主本体和多个自定义本体。
const filteredOntologyGroups = computed(() => {
  const groups = new Map();
  for (const ontology of filteredOntologies.value) {
    if (!groups.has(ontology.dataset_id)) {
      groups.set(ontology.dataset_id, {
        datasetId: ontology.dataset_id,
        datasetName: ontology.dataset_name,
        items: [],
      });
    }
    groups.get(ontology.dataset_id).items.push(ontology);
  }
  return [...groups.values()];
});

// 保留原始分组的 computed 以便可能其他位置依赖
const ontologyGroups = computed(() => {
  const groups = new Map();
  for (const ontology of ontologies.value) {
    if (!groups.has(ontology.dataset_id)) {
      groups.set(ontology.dataset_id, {
        datasetId: ontology.dataset_id,
        datasetName: ontology.dataset_name,
        items: [],
      });
    }
    groups.get(ontology.dataset_id).items.push(ontology);
  }
  return [...groups.values()];
});

function headers() {
  // 管理端接口统一从 localStorage 取 token，作为 Authorization 请求头发送。
  return {
    Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
  };
}

function formatSize(size) {
  if (!Number.isFinite(size)) return "未知大小";
  return size < 1024 ? `${size} B` : `${(size / 1024).toFixed(1)} KB`;
}

function formatTime(value) {
  return value
    ? new Date(value).toLocaleString("zh-CN", { hour12: false })
    : "未知";
}

async function loadOntologies(preferredId = selectedId.value) {
  // 1. 请求本体摘要列表，得到名称、大小、类型和更新时间等信息。
  pageError.value = "";
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/ontologies`,
      { headers: headers() },
    );
    // 2. 响应式数组更新后，左侧 v-for 会自动渲染“本体列表”。
    ontologies.value = data.items || [];

    // 3. 尽量保留当前选中项；重新分配后再切到新 ID，避免用户被跳回第一项。
    const targetId = ontologies.value.some((item) => item.id === preferredId)
      ? preferredId
      : ontologies.value[0]?.id;
    if (targetId) await selectOntology(targetId);
  } catch (error) {
    pageError.value =
      error.response?.data?.error || "无法加载本体列表，请检查后端服务。";
  }
}

async function toggleOntologyActive(ontology) {
  if (isDirty.value) {
    validationOk.value = false;
    validationMessage.value = "请先保存当前本体内容，再切换运行时本体。";
    return;
  }
  isBusy.value = true;
  deleteMessage.value = "";
  validationMessage.value = "";
  try {
    // 部分正式部署入口会在请求到达 Flask 前丢弃 PUT；活动状态是
    // 显式赋值而非增量翻转，因此用 POST 仍保持请求幂等。
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(ontology.id)}/active`,
      { active: !ontology.active },
      { headers: headers() },
    );
    await loadOntologies(ontology.id);
    if (selectedId.value === ontology.id && selectedOntology.value) {
      selectedOntology.value = { ...selectedOntology.value, ...data.item };
    }
    validationOk.value = true;
    validationMessage.value = data.message;
  } catch (error) {
    validationOk.value = false;
    validationMessage.value =
      error.response?.data?.error || "切换运行时本体失败。";
  } finally {
    isBusy.value = false;
  }
}

async function loadDatasets() {
  // “所属数据源”下拉框读取和数据源管理页完全相同的 dataset.json 摘要。
  const { data } = await axios.get(`${appConfig.API_BASE_URL}/admin/datasets`, {
    headers: headers(),
  });
  datasets.value = data.items || [];
}

function openCreateOntology() {
  Object.assign(ontologyForm, {
    id: "",
    name: "",
    dataset_id:
      selectedOntology.value?.dataset_id || datasets.value[0]?.id || "",
  });
  editingOntology.value = false;
  showOntologyForm.value = true;
}

function openEditOntology(ontology) {
  Object.assign(ontologyForm, {
    id: ontology.id,
    name: ontology.name,
    dataset_id: ontology.dataset_id,
  });
  editingOntology.value = true;
  showOntologyForm.value = true;
}

function closeOntologyForm() {
  showOntologyForm.value = false;
}

async function saveOntologyMetadata() {
  isBusy.value = true;
  validationMessage.value = "";
  try {
    let item;
    if (editingOntology.value) {
      const { data } = await axios.put(
        `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(ontologyForm.id)}/metadata`,
        { name: ontologyForm.name, dataset_id: ontologyForm.dataset_id },
        { headers: headers() },
      );
      item = data.item;
    } else {
      const { data } = await axios.post(
        `${appConfig.API_BASE_URL}/admin/ontologies`,
        { name: ontologyForm.name, dataset_id: ontologyForm.dataset_id },
        { headers: headers() },
      );
      item = data.item;
    }
    closeOntologyForm();
    await loadOntologies(item.id);
    validationOk.value = true;
    validationMessage.value = editingOntology.value
      ? "本体信息已保存。"
      : "本体已创建。";
  } catch (error) {
    validationOk.value = false;
    validationMessage.value =
      error.response?.data?.error || "保存本体信息失败。";
  } finally {
    isBusy.value = false;
  }
}

async function selectOntology(id) {
  // 重复点击当前已加载的本体时，不必再次请求后端。
  if (id === selectedId.value && selectedOntology.value) return;
  isBusy.value = true;
  validationMessage.value = "";
  try {
    // GET /admin/ontologies/:id 返回本体元数据和 RDF/OWL 全文。
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(id)}`,
      { headers: headers() },
    );
    selectedId.value = id;
    selectedOntology.value = data;
    // 将文件正文放入 textarea；savedContent 用于判断是否有未保存修改。
    editorContent.value = data.content;
    savedContent.value = data.content;
  } catch (error) {
    pageError.value = error.response?.data?.error || "读取本体内容失败。";
  } finally {
    isBusy.value = false;
  }
}

async function checkSyntax() {
  // “检查语法”只请求后端解析 RDF/OWL 文本，不保存当前修改。
  if (!selectedId.value) return;
  isBusy.value = true;
  validationMessage.value = "";
  try {
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(selectedId.value)}/validate`,
      { content: editorContent.value },
      { headers: headers() },
    );
    validationOk.value = true;
    validationMessage.value = data.message;
  } catch (error) {
    validationOk.value = false;
    validationMessage.value = error.response?.data?.error || "语法检查失败。";
  } finally {
    isBusy.value = false;
  }
}

async function deleteOntology(id) {
  // 1. 从列表中找到用户点击删除的那条本体，而不是依赖当前右侧选中项。
  if (!id) return;
  const target = ontologies.value.find((item) => item.id === id);

  // 2. 前端先拦截内置本体删除；后端也会再次校验，形成双重保护。
  if (target?.kind !== "custom") {
    deleteMessage.value = "系统内置本体不允许删除";
    return;
  }

  // 3. 弹出浏览器确认框，防止误删。
  if (!window.confirm(`确定删除本体「${target.name}」吗？此操作无法恢复。`)) {
    return;
  }

  // 4. POST 删除接口只需要 URL 中的 ID，不需要提交本体正文。
  isBusy.value = true;
  deleteMessage.value = "";
  try {
    await axios.post(
      `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(id)}/delete`,
      {}, // 后端不读取请求体；传空对象仅保持 axios.post 的参数位置。
      { headers: headers() },
    );

    // 5. 删除后重新加载列表，避免前端仍然显示已不存在的本体。
    await loadOntologies();
    deleteMessage.value = "本体已删除";
  } catch (error) {
    deleteMessage.value = error.response?.data?.error || "删除失败";
  } finally {
    isBusy.value = false;
  }
}

async function assignOntology(targetDatasetId) {
  // 未保存的编辑内容不参与“分配”；先拦住，避免移动后让用户误以为修改也保存了。
  if (
    !selectedOntology.value ||
    targetDatasetId === selectedOntology.value.dataset_id
  )
    return;
  if (isDirty.value) {
    validationOk.value = false;
    validationMessage.value = "请先保存当前本体内容，再重新分配所属数据源。";
    return;
  }

  isBusy.value = true;
  validationMessage.value = "";
  try {
    // 后端仅移动 data/<数据源>/ontology/custom 中的本地文件，不影响真实数据库。
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(selectedId.value)}/assign`,
      { dataset_id: targetDatasetId },
      { headers: headers() },
    );
    await loadOntologies(data.item.id);
    validationOk.value = true;
    validationMessage.value = "本体已重新分配到目标数据源。";
  } catch (error) {
    validationOk.value = false;
    validationMessage.value =
      error.response?.data?.error || "重新分配本体失败。";
  } finally {
    isBusy.value = false;
  }
}

async function saveOntology() {
  // 无选中本体或内容未变化时，不发送保存请求。
  if (!selectedId.value || !isDirty.value) return;
  isBusy.value = true;
  validationMessage.value = "";
  try {
    // PUT 将编辑器全文交给后端；后端先校验 RDF 语法，成功后才覆盖文件。
    const { data } = await axios.put(
      `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(selectedId.value)}`,
      { content: editorContent.value },
      { headers: headers() },
    );
    savedContent.value = editorContent.value;
    selectedOntology.value = { ...selectedOntology.value, ...data };
    // 用后端返回的新元数据更新右侧详情和左侧对应列表项。
    const index = ontologies.value.findIndex(
      (item) => item.id === selectedId.value,
    );
    if (index !== -1)
      ontologies.value[index] = { ...ontologies.value[index], ...data };
    validationOk.value = true;
    validationMessage.value = `保存成功；${data.triples} 条三元组已通过语法校验。`;
  } catch (error) {
    validationOk.value = false;
    validationMessage.value = error.response?.data?.error || "保存失败。";
  } finally {
    isBusy.value = false;
  }
}

async function uploadOntology(event) {
  // 上传 input 触发 change 事件；从 event.target.files 中取用户选择的第一个文件。
  const [file] = event.target.files || [];
  if (!file) return;
  isUploading.value = true;
  pageError.value = "";
  // FormData 用于发送文件，字段名 file 必须与 Flask 的 request.files.get("file") 对应。
  const formData = new FormData();
  formData.append("file", file);
  // 导入本体必须归属当前选中的数据源；后端会保存到 data/<数据源>/ontology/custom。
  formData.append(
    "dataset_id",
    selectedOntology.value?.dataset_id ||
      ontologyGroups.value[0]?.datasetId ||
      "",
  );
  try {
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/admin/ontologies/upload`,
      formData,
      { headers: headers() },
    );
    // 上传成功后无需重新加载整个列表：直接追加新本体并选中它。
    ontologies.value.push(data);
    await selectOntology(data.id);
    validationOk.value = true;
    validationMessage.value = `导入成功；${data.triples} 条三元组已通过语法校验。`;
  } catch (error) {
    pageError.value = error.response?.data?.error || "导入本体失败。";
  } finally {
    isUploading.value = false;
    event.target.value = "";
  }
}

// 页面挂载时同时准备本体列表与“所属数据源”下拉框。
onMounted(async () => {
  try {
    await Promise.all([loadDatasets(), loadOntologies()]);
  } catch (error) {
    pageError.value = error.response?.data?.error || "无法加载本体管理数据。";
  }
});
</script>

<style scoped>
.ontology-page {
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
.create-button {
  height: 40px;
  padding: 0 16px;
  border: 1px solid #b9c9e8;
  border-radius: 10px;
  background: #fff;
  color: #416bc2;
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
}
.import-button {
  display: inline-flex;
  align-items: center;
  height: 40px;
  padding: 0 16px;
  border-radius: 10px;
  background: #3d7dff;
  color: #fff;
  font-size: 14px;
  font-weight: 700;
  cursor: pointer;
  box-shadow: 0 8px 18px rgba(61, 125, 255, 0.22);
}
.import-button input {
  display: none;
}
.import-button.disabled {
  opacity: 0.7;
  pointer-events: none;
}
.ontology-workspace {
  display: grid;
  grid-template-columns: 270px minmax(0, 1fr);
  min-height: 610px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 18px;
  background: var(--surface-solid);
  box-shadow: var(--shadow-soft);
}
.ontology-list-panel {
  padding: 17px 12px;
  border-right: 1px solid var(--line);
  background: var(--surface-soft);
}
.ontology-group {
  margin: 6px 0 16px;
}
.ontology-group > p {
  margin: 0 9px 6px;
  color: #6680b4;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.08em;
}
.ontology-row-group {
  display: flex;
  flex-direction: column;
}
.ontology-row {
  display: flex;
  align-items: center;
  gap: 2px;
}
.panel-title {
  display: flex;
  justify-content: space-between;
  padding: 0 9px 12px;
  color: var(--text);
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
.ontology-item {
  display: flex;
  flex: 1;
  min-width: 0;
  gap: 10px;
  padding: 12px 10px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  color: var(--text);
  text-align: left;
  cursor: pointer;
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
.row-action:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}
.inline-form {
  display: grid;
  gap: 7px;
  margin: 4px 5px 10px;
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
  font-size: 12px;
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
.ontology-item:hover {
  background: rgba(61, 125, 255, 0.08);
}
.ontology-item.active {
  background: #eaf1ff;
  color: #2465e2;
}
.ontology-icon {
  padding-top: 2px;
  color: #5e8df0;
}
.ontology-item-copy {
  display: grid;
  min-width: 0;
  gap: 4px;
}
.ontology-item-copy strong {
  overflow: hidden;
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ontology-item-copy small {
  color: var(--muted);
  font-size: 11px;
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
.empty-list {
  padding: 20px 9px;
  color: var(--muted);
  font-size: 13px;
}
.editor-panel {
  display: flex;
  min-width: 0;
  flex-direction: column;
  background: #fbfdff;
}
.editor-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  padding: 19px 22px 16px;
  border-bottom: 1px solid var(--line);
}
.editor-header h2 {
  margin: 0 0 5px;
  font-size: 18px;
}
.editor-header p {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}
.file-badge {
  max-width: 38%;
  overflow: hidden;
  padding: 5px 8px;
  border-radius: 6px;
  background: #edf3ff;
  color: #5275bb;
  font:
    11px ui-monospace,
    SFMono-Regular,
    Menlo,
    monospace;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.editor-toolbar {
  display: flex;
  align-items: center;
  gap: 14px;
  min-height: 54px;
  padding: 8px 22px;
  border-bottom: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
}
.dataset-assignment {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  white-space: nowrap;
}
.dataset-assignment select {
  max-width: 190px;
  padding: 5px 7px;
  border: 1px solid #b9c9e8;
  border-radius: 7px;
  background: #fff;
  color: #416bc2;
  font: inherit;
  cursor: pointer;
}
.dataset-assignment select:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.builtin-dataset {
  color: #6e7f9c;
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
.graph-hint {
  margin: 8px 22px 0;
  color: #a36b18;
  font-size: 12px;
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
.ontology-editor {
  flex: 1;
  width: 100%;
  min-height: 390px;
  resize: none;
  padding: 20px 22px;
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
  tab-size: 2;
}
.notice {
  margin: 0 22px 17px;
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
.editor-empty {
  display: grid;
  flex: 1;
  place-items: center;
  color: var(--muted);
}
.ontology-delete-icon {
  margin-left: auto;
  padding: 4px 4px;
  border-radius: 12px;
  color: #e05252;
  cursor: pointer;
}

.ontology-delete-icon:hover {
  background: #fff0f0;
}

@media (max-width: 850px) {
  .ontology-page {
    padding: 24px;
  }
  .page-header {
    display: grid;
  }
  .ontology-workspace {
    grid-template-columns: 1fr;
  }
  .ontology-list-panel {
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
  .editor-toolbar {
    align-items: flex-start;
    flex-wrap: wrap;
  }
  .toolbar-actions {
    margin-left: 0;
  }
  .file-badge {
    display: none;
  }
}
</style>
