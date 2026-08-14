<template>
  <section class="mapping-graph">
    <header class="graph-head">
      <div>
        <strong>数据库到本体的语义映射图</strong>
        <small>{{ summary || "正在解析 R2RML 语义映射…" }}</small>
      </div>
      <div class="graph-actions">
        <button type="button" title="放大" @click="zoom(1.2)">＋</button>
        <button type="button" title="缩小" @click="zoom(0.83)">－</button>
        <button type="button" title="适配画布" @click="fit">⌖</button>
      </div>
    </header>

    <div v-if="rules.length" class="rule-switcher">
      <div class="rule-current">
        <span>当前映射规则</span>
        <strong>
          {{ currentRule?.source?.name }} →
          {{ currentRule?.ontology?.class?.name }}
        </strong>
      </div>
      <div class="rule-controls">
        <button
          type="button"
          title="上一条映射规则"
          :disabled="activeRuleIndex === 0"
          @click="changeRule(-1)"
        >
          ‹
        </button>
        <select v-model.number="activeRuleIndex" aria-label="选择映射规则">
          <option v-for="(rule, index) in rules" :key="rule.id" :value="index">
            {{ String(index + 1).padStart(2, "0") }} · {{ rule.name }} ·
            {{ rule.source.name }} → {{ rule.ontology.class.name }}
          </option>
        </select>
        <span>{{ activeRuleIndex + 1 }} / {{ rules.length }}</span>
        <button
          type="button"
          title="下一条映射规则"
          :disabled="activeRuleIndex === rules.length - 1"
          @click="changeRule(1)"
        >
          ›
        </button>
      </div>
    </div>

    <div class="graph-legend">
      <span><i class="dot ontology"></i>本体层：Class / DP / OP</span>
      <span><i class="dot mapping"></i>智能化映射层</span>
      <span><i class="dot data"></i>数据层：数据库 / 表 / 字段</span>
      <span class="legend-hint"
        >线路方向：数据库字段 ↑ 映射规则 ↑ 本体术语</span
      >
    </div>

    <p v-if="error" class="graph-error">{{ error }}</p>
    <div
      ref="container"
      class="cy-container"
      role="img"
      aria-label="数据库字段通过智能化映射对齐到本体类和属性的三层结构图"
    ></div>
    <footer class="graph-foot">
      <span>每条线只表示一项可核对的字段映射。</span>
      <span v-if="selectedDetail" class="selected-detail">
        {{ selectedDetail }}
      </span>
      <span v-else>可点击节点查看来源。</span>
    </footer>
  </section>
</template>

<script setup>
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
} from "vue";
import axios from "axios";
import cytoscape from "cytoscape";
import appConfig from "../../config.js";

const props = defineProps({
  mappingId: { type: String, required: true },
});

const container = ref(null);
const summary = ref("");
const error = ref("");
const rules = ref([]);
const activeRuleIndex = ref(0);
const selectedDetail = ref("");
const currentRule = computed(() => rules.value[activeRuleIndex.value] || null);
let cy = null;
let resizeObserver = null;

const headers = () => ({
  Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
});

const ontologyDisplayName = (name) =>
  name === "MicrobiotaName" ? "Microbiota" : name || "未声明本体类";

function nodeWidth(element) {
  const kind = element.data("kind");
  if (kind === "ontology-class" || kind === "data-table") return 176;
  if (kind?.startsWith("mapping-")) return 168;
  return 154;
}

function nodeHeight(element) {
  const label = String(element.data("label") || "");
  return Math.min(84, Math.max(48, Math.ceil(label.length / 20) * 18 + 25));
}

function initGraph() {
  if (!container.value || cy) return;

  cy = cytoscape({
    container: container.value,
    elements: [],
    minZoom: 0.38,
    maxZoom: 2.4,
    wheelSensitivity: 0.18,
    boxSelectionEnabled: false,
    style: [
      {
        selector: "node",
        style: {
          label: "data(label)",
          color: "#233657",
          "font-size": 11,
          "font-weight": 700,
          "text-wrap": "wrap",
          "text-max-width": 145,
          "text-valign": "center",
          "text-halign": "center",
          width: nodeWidth,
          height: nodeHeight,
          shape: "round-rectangle",
          "background-color": "#ffffff",
          "border-width": 1.6,
          "border-color": "#a9bad4",
        },
      },
      {
        selector: 'node[role = "layer"]',
        style: {
          shape: "round-rectangle",
          "background-opacity": 1,
          "border-width": 1.5,
          padding: 34,
          label: "data(label)",
          "font-size": 13,
          "font-weight": 800,
          "text-valign": "top",
          "text-halign": "left",
          "text-margin-x": 8,
          "text-margin-y": 10,
          "text-events": "no",
        },
      },
      {
        selector: 'node[kind = "layer-ontology"]',
        style: {
          "background-color": "#f1f6ff",
          "border-color": "#7ea8ef",
          color: "#3569c6",
        },
      },
      {
        selector: 'node[kind = "layer-mapping"]',
        style: {
          "background-color": "#fff9ee",
          "border-color": "#e8a64d",
          color: "#a76208",
        },
      },
      {
        selector: 'node[kind = "layer-data"]',
        style: {
          "background-color": "#f1fbf6",
          "border-color": "#66b58f",
          color: "#2d815a",
        },
      },
      {
        selector: 'node[kind = "ontology-class"]',
        style: {
          "background-color": "#dceaff",
          "border-color": "#4d84e8",
          "border-width": 2,
          color: "#2457b4",
        },
      },
      {
        selector: 'node[kind = "ontology-dp"]',
        style: {
          "background-color": "#ffffff",
          "border-color": "#73a1ed",
          color: "#315f9f",
        },
      },
      {
        selector: 'node[kind = "ontology-op"]',
        style: {
          "background-color": "#f7efff",
          "border-color": "#a979d2",
          color: "#76509b",
        },
      },
      {
        selector: 'node[kind = "mapping-class"]',
        style: {
          "background-color": "#fff1cf",
          "border-color": "#de9328",
          color: "#8c570b",
        },
      },
      {
        selector: 'node[kind = "mapping-dp"]',
        style: {
          "background-color": "#fff8e9",
          "border-color": "#e0a550",
          color: "#8c5d18",
        },
      },
      {
        selector: 'node[kind = "mapping-op"]',
        style: {
          "background-color": "#fbf0ff",
          "border-color": "#ae76cf",
          color: "#775094",
        },
      },
      {
        selector: 'node[kind = "data-field"]',
        style: {
          "background-color": "#ffffff",
          "border-color": "#72b596",
          color: "#316c52",
          "font-family": "ui-monospace, SFMono-Regular, Menlo, monospace",
          "font-size": 10,
        },
      },
      {
        selector: 'node[kind = "data-table"]',
        style: {
          "background-color": "#dff5e9",
          "border-color": "#3c9e70",
          "border-width": 2,
          color: "#226b49",
        },
      },
      {
        selector: "edge",
        style: {
          width: 1.8,
          "curve-style": "straight",
          "line-color": "#91a9cd",
          "target-arrow-color": "#91a9cd",
          "target-arrow-shape": "triangle",
          "arrow-scale": 0.9,
        },
      },
      {
        selector: 'edge[kind = "data-containment"]',
        style: {
          width: 1.2,
          "line-color": "#91c6aa",
          "target-arrow-shape": "none",
          "curve-style": "bezier",
          "line-style": "dashed",
        },
      },
      {
        selector: 'edge[kind = "source-to-mapping"]',
        style: {
          "line-color": "#e0a34b",
          "target-arrow-color": "#e0a34b",
        },
      },
      {
        selector: 'edge[kind = "mapping-to-ontology"]',
        style: {
          "line-color": "#5f8ddd",
          "target-arrow-color": "#5f8ddd",
        },
      },
      {
        selector: 'edge[mappingKind = "op"]',
        style: {
          "line-style": "dashed",
          "line-color": "#a979d2",
          "target-arrow-color": "#a979d2",
        },
      },
      {
        selector: ":selected",
        style: {
          "overlay-color": "#4d84e8",
          "overlay-opacity": 0.12,
          "overlay-padding": 7,
        },
      },
    ],
    layout: { name: "preset", fit: false },
  });

  cy.on("tap", "node, edge", (event) => {
    if (event.target.data("role") === "layer") return;
    selectedDetail.value = event.target.data("detail") || "";
  });
  cy.on("tap", (event) => {
    if (event.target === cy) selectedDetail.value = "";
  });

  resizeObserver = new ResizeObserver(() => cy?.resize());
  resizeObserver.observe(container.value);
}

function addEdge(elements, id, source, target, kind, mappingKind, detail) {
  elements.push({
    data: { id, source, target, kind, mappingKind, detail },
  });
}

function buildRuleElements(rule) {
  const elements = [];
  const allItems = rule?.items || [];
  const classItem = allItems.find((item) => item.kind === "class");
  const propertyItems = allItems.filter((item) => item.kind !== "class");
  const laneCount = Math.max(1, propertyItems.length + 1);
  const laneGap = 184;
  const startX = 118;
  const classX = startX;
  const tableX = startX + ((laneCount - 1) * laneGap) / 2;
  const ontologyClass = ontologyDisplayName(rule?.ontology?.class?.name);
  const rawOntologyClass = rule?.ontology?.class?.raw_name || ontologyClass;
  const sourceName = rule?.source?.name || "未声明数据表";
  const databaseName = rule?.source?.database || "未声明数据库";
  const engineName = rule?.source?.engine ? `${rule.source.engine} · ` : "";

  elements.push(
    {
      data: {
        id: "layer-ontology",
        label: `本体层 · ${rule?.ontology?.name || "领域本体"}`,
        kind: "layer-ontology",
        role: "layer",
      },
    },
    {
      data: {
        id: "layer-mapping",
        label: "智能化映射层 · R2RML 语义对齐",
        kind: "layer-mapping",
        role: "layer",
      },
    },
    {
      data: {
        id: "layer-data",
        label: `数据层 · ${databaseName}`,
        kind: "layer-data",
        role: "layer",
      },
    },
  );

  elements.push({
    data: {
      id: "ontology-class",
      parent: "layer-ontology",
      label: `Class · 本体类\n${ontologyClass}`,
      kind: "ontology-class",
      detail:
        ontologyClass === rawOntologyClass
          ? rule?.ontology?.class?.iri
          : `图示术语：${ontologyClass}；TTL 中真实类名：${rawOntologyClass}\n${rule?.ontology?.class?.iri || ""}`,
    },
    position: { x: classX, y: 94 },
  });

  elements.push({
    data: {
      id: "class-mapping",
      parent: "layer-mapping",
      label: `Class 映射\n${classItem?.source_label || "表记录"} → ${ontologyClass}`,
      kind: "mapping-class",
      detail: `${databaseName}.${sourceName} → ${rule?.ontology?.class?.iri || ontologyClass}`,
    },
    position: { x: classX, y: 342 },
  });

  elements.push({
    data: {
      id: "data-table",
      parent: "layer-data",
      label: `${engineName}${databaseName}\n表 · ${sourceName}`,
      kind: "data-table",
      detail: rule?.source?.detail || `${databaseName}.${sourceName}`,
    },
    position: { x: tableX, y: 638 },
  });

  addEdge(
    elements,
    "edge-table-class-map",
    "data-table",
    "class-mapping",
    "source-to-mapping",
    "class",
    `${sourceName} 的记录按主体模板映射为本体类 ${ontologyClass}`,
  );
  addEdge(
    elements,
    "edge-class-map-class",
    "class-mapping",
    "ontology-class",
    "mapping-to-ontology",
    "class",
    `类映射目标：${ontologyClass}`,
  );

  propertyItems.forEach((item, index) => {
    const x = startX + (index + 1) * laneGap;
    const targetId = `ontology-term-${index}`;
    const mappingId = `mapping-item-${index}`;
    const sourceId = `data-field-${index}`;
    const isObjectProperty = item.kind === "op";
    const sourceField =
      item.source_label || item.source_columns?.join(" + ") || "关系字段";
    const targetLabel = isObjectProperty
      ? `OP · 对象属性\n${item.source_class || ontologyClass} → ${item.target_class}\n${item.target_term}`
      : `DP · 数据属性\n${ontologyClass}.${item.target_term}`;
    const mappingLabel = `${isObjectProperty ? "OP" : "DP"} 映射\n${sourceField} → ${item.target_term}`;

    elements.push(
      {
        data: {
          id: targetId,
          parent: "layer-ontology",
          label: targetLabel,
          kind: isObjectProperty ? "ontology-op" : "ontology-dp",
          detail: item.target_iri || `${ontologyClass}.${item.target_term}`,
        },
        position: { x, y: 160 },
      },
      {
        data: {
          id: mappingId,
          parent: "layer-mapping",
          label: mappingLabel,
          kind: isObjectProperty ? "mapping-op" : "mapping-dp",
          detail: `${databaseName}.${sourceName}.${sourceField} → ${item.target_iri || item.target_term}`,
        },
        position: { x, y: 342 },
      },
      {
        data: {
          id: sourceId,
          parent: "layer-data",
          label: `字段\n${sourceField}`,
          kind: "data-field",
          detail: `${databaseName}.${sourceName}.${sourceField}`,
        },
        position: { x, y: 530 },
      },
    );

    addEdge(
      elements,
      `edge-table-field-${index}`,
      "data-table",
      sourceId,
      "data-containment",
      item.kind,
      `${sourceName} 表的 ${sourceField} 字段`,
    );
    addEdge(
      elements,
      `edge-source-map-${index}`,
      sourceId,
      mappingId,
      "source-to-mapping",
      item.kind,
      `${sourceField} 进入该语义映射规则`,
    );
    addEdge(
      elements,
      `edge-map-target-${index}`,
      mappingId,
      targetId,
      "mapping-to-ontology",
      item.kind,
      `${sourceField} 映射到本体术语 ${item.target_term}`,
    );
  });

  return elements;
}

function legacyRules(payload) {
  const nodeById = new Map(
    (payload.nodes || []).map((node) => [node.data.id, node.data]),
  );
  const result = [];

  (payload.edges || [])
    .filter((edge) => edge.data.kind === "class-map")
    .forEach((classEdge, index) => {
      const first = nodeById.get(classEdge.data.source);
      const second = nodeById.get(classEdge.data.target);
      const ontologyNode = first?.kind === "ontology-class" ? first : second;
      const tableNode = first?.kind === "ontology-class" ? second : first;
      if (!ontologyNode || !tableNode) return;
      const dpEdges = (payload.edges || []).filter(
        (edge) =>
          edge.data.kind === "dp" &&
          (edge.data.source === tableNode.id ||
            edge.data.target === tableNode.id),
      );
      const ontologyName = ontologyDisplayName(ontologyNode.label);

      result.push({
        id: `legacy-${index}`,
        name: classEdge.data.label || `映射规则 ${index + 1}`,
        ontology: {
          name: "领域本体",
          class: {
            name: ontologyName,
            raw_name: ontologyNode.label,
            iri: ontologyNode.detail,
          },
        },
        source: {
          database: tableNode.detail?.split(" · ")[0] || "数据库",
          engine: "",
          name: tableNode.label,
          detail: tableNode.detail,
        },
        items: [
          {
            id: `legacy-${index}-class`,
            kind: "class",
            source_label: "整行记录",
            target_class: ontologyName,
            target_term: ontologyName,
          },
          ...dpEdges.map((edge, dpIndex) => {
            const fieldNode =
              nodeById.get(edge.data.source)?.kind === "column"
                ? nodeById.get(edge.data.source)
                : nodeById.get(edge.data.target);
            return {
              id: `legacy-${index}-dp-${dpIndex}`,
              kind: "dp",
              source_label: fieldNode?.label || "数据库字段",
              target_term: edge.data.label,
              target_class: ontologyName,
            };
          }),
        ],
      });
    });

  return result;
}

function drawCurrentRule() {
  if (!cy || !currentRule.value) return;
  selectedDetail.value = "";
  cy.elements().remove();
  cy.add(buildRuleElements(currentRule.value));
  cy.layout({ name: "preset", fit: false }).run();
  requestAnimationFrame(fit);
}

async function loadGraph() {
  if (!props.mappingId) return;
  error.value = "";
  try {
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/mappings/${encodeURIComponent(props.mappingId)}/graph`,
      { headers: headers() },
    );
    summary.value = data.summary;
    rules.value = data.rules?.length ? data.rules : legacyRules(data);
    activeRuleIndex.value = 0;
    if (!rules.value.length) {
      error.value = "该映射文件中没有可绘制的规则。";
      return;
    }
    await nextTick();
    initGraph();
    drawCurrentRule();
  } catch (requestError) {
    error.value = requestError.response?.data?.error || "无法解析语义映射图。";
  }
}

function changeRule(offset) {
  const nextIndex = activeRuleIndex.value + offset;
  if (nextIndex < 0 || nextIndex >= rules.value.length) return;
  activeRuleIndex.value = nextIndex;
}

function zoom(multiplier) {
  if (!cy) return;
  cy.zoom({
    level: cy.zoom() * multiplier,
    renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
  });
}

function fit() {
  if (!cy || !cy.elements().length) return;
  cy.resize();
  cy.fit(cy.elements(), 46);
  // 字段较多时保留可读缩放，用户可水平拖动查看剩余字段。
  if (cy.zoom() < 0.56) {
    cy.zoom({
      level: 0.56,
      renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
    });
  }
  if (cy.zoom() > 1.05) {
    cy.zoom({
      level: 1.05,
      renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
    });
  }
}

onMounted(async () => {
  initGraph();
  await loadGraph();
});
watch(() => props.mappingId, loadGraph);
watch(activeRuleIndex, drawCurrentRule);
onBeforeUnmount(() => {
  resizeObserver?.disconnect();
  cy?.destroy();
  cy = null;
});
</script>

<style scoped>
.mapping-graph {
  display: flex;
  min-height: 690px;
  flex: 1;
  flex-direction: column;
  background: #fbfdff;
}

.graph-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 13px 20px;
  border-bottom: 1px solid var(--line);
}

.graph-head strong {
  display: block;
  color: var(--text);
  font-size: 15px;
}

.graph-head small {
  display: block;
  margin-top: 2px;
  color: var(--muted);
  font-size: 12px;
}

.graph-actions,
.rule-controls {
  display: flex;
  align-items: center;
  gap: 6px;
}

.graph-actions button,
.rule-controls button {
  display: grid;
  width: 30px;
  height: 30px;
  place-items: center;
  border: 1px solid #b9c9e8;
  border-radius: 7px;
  background: #fff;
  color: #416bc2;
  font-size: 16px;
  font-weight: 700;
  cursor: pointer;
}

.rule-controls button:disabled {
  opacity: 0.35;
  cursor: not-allowed;
}

.rule-switcher {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 9px 20px;
  border-bottom: 1px solid #dfe7f4;
  background: #f7faff;
}

.rule-current {
  min-width: 160px;
  flex: 1 1 180px;
}

.rule-current span {
  display: block;
  color: var(--muted);
  font-size: 10px;
}

.rule-current strong {
  color: #294d88;
  font-size: 12px;
}

.rule-controls select {
  min-width: 150px;
  width: auto;
  height: 30px;
  flex: 1;
  border: 1px solid #b9c9e8;
  border-radius: 7px;
  background: #fff;
  color: #304568;
  padding: 0 28px 0 9px;
  font-size: 11px;
}

.rule-controls {
  min-width: 0;
  flex: 2 1 350px;
}

.rule-controls > span {
  min-width: 42px;
  color: var(--muted);
  font-size: 11px;
  text-align: center;
}

.graph-error {
  margin: 8px 20px 0;
  color: #bd4c59;
  font-size: 13px;
}

.graph-legend {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  padding: 8px 20px;
  border-bottom: 1px solid var(--line);
  color: var(--muted);
  font-size: 11px;
}

.graph-legend > span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.graph-legend .dot {
  display: inline-block;
  width: 11px;
  height: 11px;
  border: 1.5px solid;
  border-radius: 4px;
}

.graph-legend .dot.ontology {
  border-color: #6d9fea;
  background: #e7f1ff;
}

.graph-legend .dot.mapping {
  border-color: #e0a550;
  background: #fff2d6;
}

.graph-legend .dot.data {
  border-color: #4eae86;
  background: #e5f8f0;
}

.graph-legend .legend-hint {
  margin-left: auto;
  color: #5d7398;
  font-weight: 700;
}

.cy-container {
  flex: 1;
  min-height: 590px;
  background-color: #f8fbff;
  background-image: radial-gradient(#d9e4f5 1px, transparent 1px);
  background-size: 18px 18px;
}

.graph-foot {
  display: flex;
  min-height: 34px;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 7px 20px;
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: 11px;
}

.selected-detail {
  overflow: hidden;
  max-width: 65%;
  color: #3b5f9d;
  font-weight: 650;
  text-overflow: ellipsis;
  white-space: nowrap;
}

@media (max-width: 900px) {
  .rule-switcher,
  .graph-foot {
    align-items: stretch;
    flex-direction: column;
  }

  .rule-controls select {
    flex: 1;
    width: auto;
  }

  .graph-legend .legend-hint {
    width: 100%;
    margin-left: 0;
  }

  .selected-detail {
    max-width: 100%;
  }
}
</style>
