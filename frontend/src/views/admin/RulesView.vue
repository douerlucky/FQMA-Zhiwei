<template>
  <section class="admin-feature-page">
    <header class="page-header">
      <div>
        <h1>规则库</h1>
        <p>维护语义修复智能体使用的一阶逻辑规则、领域版本和启用状态。</p>
      </div>
      <button type="button" class="primary" @click="createRule">＋ 新建规则</button>
    </header>

    <section class="repair-reference" aria-labelledby="repair-algorithm-title">
      <button
        type="button"
        class="algorithm-thumbnail"
        aria-label="查看语义查询修复算法大图"
        @click="showAlgorithmPreview = true"
      >
        <img
          src="/diagrams/fqma-semantic-query-repair-algorithm.png"
          alt="语义查询修复算法缩略图"
        />
        <span>查看算法图</span>
      </button>

      <div class="repair-reference-content">
        <header>
          <div>
            <span>语义修复算法</span>
            <h2 id="repair-algorithm-title">基于一阶逻辑规则的语义修复</h2>
          </div>
          <div class="repair-gain">
            <span>GMQA 数据集上</span>
            <div class="repair-gain-chain" aria-label="GMQA 数据集联合查询完全正确率消融结果">
              <div class="repair-gain-stage no-ontology">
                <strong>{{ benchmark.noOntologyAccuracy }}%</strong>
                <small>（无本体，无修复）</small>
              </div>
              <i>→</i>
              <div class="repair-gain-stage ontology-only">
                <strong>{{ benchmark.baselineAccuracy }}%</strong>
                <small>（有本体，无修复）</small>
              </div>
              <i>→</i>
              <div class="repair-gain-stage repaired">
                <strong>{{ benchmark.accuracy }}%</strong>
                <small>（有本体，有修复）</small>
              </div>
            </div>
          </div>
        </header>
        <ol class="repair-steps">
          <li><b>1</b><span>检查 SPARQL 语法</span></li>
          <li><b>2</b><span>依据本体与一阶逻辑规则检查语义</span></li>
          <li><b>3</b><span>发现冲突时由大模型定向修复</span></li>
          <li><b>4</b><span>重新检查，最多迭代两轮</span></li>
        </ol>
      </div>
    </section>

    <div class="rules-workspace">
      <aside class="rule-list">
        <div class="panel-heading">
          <strong>规则文件</strong>
        </div>
        <input v-model.trim="search" class="search" placeholder="搜索规则名称或谓词…" />
        <button
          v-for="rule in filteredRules"
          :key="rule.id"
          type="button"
          class="rule-item"
          :class="{ active: selectedRule.id === rule.id }"
          @click="selectedRule = rule"
        >
          <span class="rule-index">{{ rule.id }}</span>
          <span>
            <strong>{{ rule.name }}</strong>
            <small>{{ rule.predicate }}</small>
          </span>
          <i :class="{ enabled: rule.enabled }"></i>
        </button>
      </aside>

      <main class="rule-editor">
        <div class="editor-heading">
          <div>
            <span>规则 {{ selectedRule.id }} · {{ selectedRule.domain }}</span>
            <h2>{{ selectedRule.name }}</h2>
          </div>
          <label class="switch-control">
            <input v-model="selectedRule.enabled" type="checkbox" />
            <span></span>
            {{ selectedRule.enabled ? "已启用" : "已停用" }}
          </label>
        </div>

        <label class="field-label" for="rule-expression">一阶逻辑表达式</label>
        <textarea id="rule-expression" v-model="selectedRule.expression" rows="5"></textarea>

        <label class="field-label repair-field-label" for="rule-repair">修复</label>
        <textarea
          id="rule-repair"
          v-model="selectedRule.repair"
          class="repair-operation"
          rows="4"
        ></textarea>

        <div class="rule-info-grid">
          <article>
            <span>规则说明</span>
            <p>{{ selectedRule.description }}</p>
          </article>
          <article>
            <span>绑定智能体</span>
            <p>语义查询修复智能体</p>
          </article>
          <article>
            <span>最后更新</span>
            <p>{{ selectedRule.updatedAt }}</p>
          </article>
        </div>

        <div class="editor-actions">
          <span v-if="saveMessage">{{ saveMessage }}</span>
          <button type="button" class="secondary" @click="resetRule">恢复</button>
          <button type="button" class="primary" @click="saveRule">保存并发布</button>
        </div>
      </main>
    </div>

    <div
      v-if="showAlgorithmPreview"
      class="algorithm-preview"
      role="dialog"
      aria-modal="true"
      aria-label="语义查询修复算法"
      @click.self="showAlgorithmPreview = false"
    >
      <div class="algorithm-preview-panel">
        <button type="button" class="preview-close" aria-label="关闭" @click="showAlgorithmPreview = false">×</button>
        <img
          src="/diagrams/fqma-semantic-query-repair-algorithm.png"
          alt="语义查询修复算法：检查 SPARQL 语法与语义，结合本体、六条规则和大模型迭代修复，最多执行两轮"
        />
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, ref } from "vue";
import appConfig from "../../config.js";

const benchmark = appConfig.BENCHMARK_RESULTS.GMQA;

const rules = ref([
  {
    id: "R1",
    name: "变量类型一致性",
    predicate: "Type(x) ∈ C",
    expression: "∀x (x ∈ V → Type(x) ∈ C)",
    description: "检查每个查询变量的推断类型是否属于本体类集合 C。",
    repair: "若 Type(x) ∉ C 或未定义，则根据上下文推断，将 Type(x) 赋值/替换为有效本体类 c ∈ C。",
    domain: "全局规则库",
    enabled: true,
    updatedAt: "2026-07-26",
  },
  {
    id: "R2",
    name: "谓词引用一致性",
    predicate: "p ∈ OP ∨ p ∈ DP",
    expression: "∀p (p ∈ P → (p ∈ OP ∨ p ∈ DP))",
    description: "检查查询引用的每个谓词是否为本体已定义的对象属性 OP 或数据属性 DP。",
    repair: "（1）若 p ∉ (OP ∪ DP)，用有效谓词 p′ ∈ (OP ∪ DP) 替换 p；（2）若不存在有效替换，则删除三元组 (s, p, o)。",
    domain: "全局规则库",
    enabled: true,
    updatedAt: "2026-07-26",
  },
  {
    id: "R3",
    name: "主语与宾语引用一致性",
    predicate: "Type(x) = dom(r) ∧ Type(y) = ran(r)",
    expression: "∀x ∀r ∀y ((x, r, y) ∈ Q ∧ r ∈ OP → Type(x) = dom(r) ∧ Type(y) = ran(r))",
    description: "对对象属性 r，检查主语和宾语变量类型分别满足其定义域 dom(r) 与值域 ran(r)。",
    repair: "（1）若 Type(x) ≠ dom(r)，令 Type(x) ← dom(r)；（2）若 Type(y) ≠ ran(r)，令 Type(y) ← ran(r)。",
    domain: "全局规则库",
    enabled: true,
    updatedAt: "2026-07-26",
  },
  {
    id: "R4",
    name: "关系方向一致性",
    predicate: "R(r, r′)",
    expression: "∀x ∀y ∀r ∀r′ ((x, r, y) ∈ Q ∧ (y, r′, x) ∈ Q ∧ r ∈ OP ∧ r′ ∈ OP ∧ ¬R(r, r′) → ⊥)",
    description: "检查同一实体对的反向关系是否为本体声明的有效逆关系。",
    repair: "（1）若 ¬R(r, r′)，删除 (y, r′, x)；（2）否则，将 (y, r′, x) 替换为 (x, r, y)。",
    domain: "全局规则库",
    enabled: true,
    updatedAt: "2026-07-26",
  },
  {
    id: "R5",
    name: "关系链语义完整性",
    predicate: "∃x ∃p₁ ∃p₂ (s, p₁, x, p₂, o)",
    expression: "∀s, o, p ((s, p, o) ∈ Q ∧ p ∈ OP ∧ ¬(s, p, o) ∧ ∃x ∃p₁ ∃p₂ (s, p₁, x, p₂, o) → ⊥)",
    description: "识别本体不支持的快捷关系：其预期语义只能经本体允许的属性链表达。",
    repair: "用新的桥接变量 x 替换快捷三元组 (s, p, o)：加入 (s, p₁, x) 和 (x, p₂, o)，其中 p₁、p₂ ∈ OP，且满足本体支持的关系链 (s, p₁, x, p₂, o)。",
    domain: "全局规则库",
    enabled: true,
    updatedAt: "2026-07-26",
  },
  {
    id: "R6",
    name: "跨子查询依赖一致性",
    predicate: "Typeᵢ(v) = Typeⱼ(v)",
    expression: "∀i, j, v (D(Qᵢ, Qⱼ) = true ∧ v ∈ Vars(Qᵢ) ∩ Vars(Qⱼ) ∧ Typeᵢ(v) ≠ Typeⱼ(v) → ⊥)",
    description: "检查存在依赖关系的子查询中，共享变量 v 的推断类型是否一致。",
    repair: "若 D(Qᵢ, Qⱼ) = true 且 Typeᵢ(v) ≠ Typeⱼ(v)，将一侧类型替换为另一侧类型，以强制类型一致。",
    domain: "全局规则库",
    enabled: true,
    updatedAt: "2026-07-26",
  },
]);

const search = ref("");
const selectedRule = ref(rules.value[0]);
const saveMessage = ref("");
const showAlgorithmPreview = ref(false);

const filteredRules = computed(() => {
  const keyword = search.value.toLowerCase();
  if (!keyword) return rules.value;
  return rules.value.filter((rule) =>
    `${rule.name} ${rule.predicate}`.toLowerCase().includes(keyword),
  );
});

function saveRule() {
  saveMessage.value = `规则 ${selectedRule.value.id} 已保存到当前前端配置。`;
  window.setTimeout(() => {
    saveMessage.value = "";
  }, 2400);
}

function resetRule() {
  const source = rules.value.find((rule) => rule.id === selectedRule.value.id);
  if (source) selectedRule.value = source;
  saveMessage.value = "已恢复当前规则。";
}

function createRule() {
  const id = `R${rules.value.length + 1}`;
  const rule = {
    id,
    name: "未命名规则",
    predicate: "NewPredicate(x)",
    expression: "NewPredicate(x) → Valid(x)",
    description: "请填写规则说明。",
    repair: "请填写触发后的修复动作。",
    domain: "GMQA",
    enabled: false,
    updatedAt: "未发布",
  };
  rules.value.push(rule);
  selectedRule.value = rule;
}
</script>

<style scoped>
.admin-feature-page { padding: 38px; }
.page-header { display: flex; align-items: flex-start; justify-content: space-between; gap: 24px; max-width: 1240px; }
.eyebrow { margin: 0; color: #4c7de5; font-size: 11px; font-weight: 800; letter-spacing: .14em; }
.page-header h1 { margin: 8px 0; font-size: 31px; }
.page-header p:not(.eyebrow) { margin: 0; color: var(--muted); }
.primary, .secondary { min-height: 38px; padding: 0 16px; border-radius: 10px; font: inherit; font-size: 13px; font-weight: 800; cursor: pointer; }
.primary { color: #fff; border: 1px solid #3d7dff; background: #3d7dff; }
.secondary { color: var(--text); border: 1px solid var(--line); background: var(--surface); }
.rules-workspace { display: grid; grid-template-columns: 320px minmax(0, 1fr); gap: 18px; max-width: 1240px; margin-top: 18px; }
.rule-list, .rule-editor { border: 1px solid var(--line); border-radius: 20px; background: var(--surface-solid); box-shadow: var(--shadow-soft); }
.rule-list { padding: 16px; }
.panel-heading, .editor-heading, .editor-actions { display: flex; align-items: center; justify-content: space-between; gap: 16px; }
.panel-heading span { color: #4f7ce0; font-size: 11px; font-weight: 800; }
.search { width: 100%; box-sizing: border-box; margin: 14px 0; padding: 10px 12px; color: var(--text); border: 1px solid var(--line); border-radius: 10px; background: var(--surface); }
.rule-item { display: grid; grid-template-columns: 34px 1fr 8px; align-items: center; gap: 10px; width: 100%; margin-bottom: 7px; padding: 11px; text-align: left; color: inherit; border: 1px solid transparent; border-radius: 12px; background: transparent; cursor: pointer; }
.rule-item:hover, .rule-item.active { border-color: #aac1f4; background: #f2f6ff; }
.rule-index { display: grid; width: 32px; height: 32px; place-items: center; color: #3d7dff; background: #e8f0ff; border-radius: 9px; font-size: 11px; font-weight: 900; }
.rule-item strong, .rule-item small { display: block; }
.rule-item strong { font-size: 12px; }
.rule-item small { margin-top: 3px; overflow: hidden; color: var(--muted); font-size: 10px; text-overflow: ellipsis; white-space: nowrap; }
.rule-item i { width: 7px; height: 7px; background: #b9c2cf; border-radius: 50%; }
.rule-item i.enabled { background: #35ad77; box-shadow: 0 0 0 4px rgba(53,173,119,.12); }
.rule-editor { padding: 24px; }
.editor-heading span { color: #4f7ce0; font-size: 11px; font-weight: 800; }
.editor-heading h2 { margin: 7px 0 0; font-size: 22px; }
.switch-control { display: flex; align-items: center; gap: 8px; color: var(--muted); font-size: 12px; cursor: pointer; }
.switch-control input { position: absolute; opacity: 0; }
.switch-control span { position: relative; width: 38px; height: 21px; background: #c8d0dc; border-radius: 99px; }
.switch-control span::after { position: absolute; top: 3px; left: 3px; width: 15px; height: 15px; background: #fff; border-radius: 50%; content: ""; transition: transform .2s; }
.switch-control input:checked + span { background: #3d7dff; }
.switch-control input:checked + span::after { transform: translateX(17px); }
.field-label { display: block; margin: 26px 0 8px; color: var(--muted); font-size: 12px; font-weight: 800; }
textarea { width: 100%; box-sizing: border-box; padding: 16px; resize: vertical; color: #29364b; border: 1px solid #cfd9e7; border-radius: 13px; background: #f7f9fc; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 13px; line-height: 1.7; }
.repair-field-label { margin-top: 16px; color: #976417; }
textarea.repair-operation { color: #59451f; border-color: #e3c995; background: #fffaf0; }
.rule-info-grid { display: grid; grid-template-columns: repeat(3, minmax(160px, 1fr)); gap: 12px; margin-top: 16px; }
.rule-info-grid article { padding: 16px; border: 1px solid var(--line); border-radius: 13px; background: var(--surface); }
.rule-info-grid span { color: #4f7ce0; font-size: 10px; font-weight: 800; }
.rule-info-grid p { margin: 7px 0 0; color: var(--muted); font-size: 12px; line-height: 1.65; }
.editor-actions { justify-content: flex-end; margin-top: 18px; }
.editor-actions > span { margin-right: auto; color: #32966a; font-size: 12px; }
.repair-reference { display: grid; grid-template-columns: 270px minmax(0, 1fr); gap: 22px; max-width: 1204px; margin-top: 28px; padding: 18px; background: linear-gradient(135deg, #fffaf0, #fbf6ff); border: 1px solid #e7d2ad; border-radius: 18px; box-shadow: var(--shadow-soft); }
.algorithm-thumbnail { position: relative; display: grid; min-height: 166px; padding: 8px; overflow: hidden; border: 1px solid #e5dfd5; border-radius: 13px; background: #fff; cursor: zoom-in; }
.algorithm-thumbnail img { width: 100%; height: 150px; object-fit: contain; }
.algorithm-thumbnail span { position: absolute; right: 9px; bottom: 9px; padding: 5px 9px; color: #fff; background: rgba(34, 45, 65, .78); border-radius: 99px; font-size: 10px; font-weight: 800; }
.repair-reference-content { min-width: 0; }
.repair-reference-content > header { display: flex; align-items: flex-start; justify-content: space-between; gap: 18px; }
.repair-reference-content header > div:first-child { display: grid; gap: 5px; }
.repair-reference-content header span { color: #a46b16; font-size: 10px; font-weight: 900; }
.repair-reference-content h2 { margin: 0; font-size: 18px; }
.repair-gain { display: grid; flex: 0 0 auto; gap: 8px; min-width: 560px; }
.repair-gain > span { color: #76508d !important; text-align: right; font-size: 13px !important; letter-spacing: .04em; }
.repair-gain-chain { display: flex; align-items: center; justify-content: flex-end; gap: 10px; }
.repair-gain-stage { display: grid; gap: 3px; min-width: 132px; text-align: center; }
.repair-gain-stage strong { color: #87609a; font-size: 24px; font-weight: 900; line-height: 1; }
.repair-gain-stage small { color: #6e6277; font-size: 12px; font-weight: 800; white-space: nowrap; }
.repair-gain-stage.no-ontology strong { color: #7f8ba0; }
.repair-gain-stage.repaired strong { color: #249969; font-size: 31px; }
.repair-gain-chain i { color: #9e8154; font-size: 20px; font-style: normal; font-weight: 900; }
.repair-steps { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; margin: 18px 0 0; padding: 0; list-style: none; }
.repair-steps li { display: flex; align-items: center; gap: 8px; min-width: 0; padding: 10px; border: 1px solid rgba(150, 103, 172, .14); border-radius: 11px; background: rgba(255, 255, 255, .64); }
.repair-steps b { display: grid; flex: 0 0 24px; width: 24px; height: 24px; place-items: center; color: #8d5ea2; background: #f0e5f4; border-radius: 8px; font-size: 10px; }
.repair-steps span { color: var(--muted); font-size: 11px; line-height: 1.45; }
.algorithm-preview { position: fixed; z-index: 300; inset: 0; display: grid; place-items: center; padding: 32px; background: rgba(19, 28, 43, .72); backdrop-filter: blur(6px); }
.algorithm-preview-panel { position: relative; display: flex; align-items: center; justify-content: center; width: min(760px, calc(100vw - 64px)); max-height: calc(100vh - 64px); padding: 24px; background: #fff; border-radius: 18px; box-shadow: 0 24px 70px rgba(8, 20, 40, .34); }
.algorithm-preview-panel img { display: block; max-width: 100%; max-height: calc(100vh - 112px); object-fit: contain; }
.preview-close { position: absolute; z-index: 1; top: 12px; right: 12px; display: grid; width: 34px; height: 34px; place-items: center; color: #44516a; border: 1px solid #dbe1ea; border-radius: 50%; background: rgba(255, 255, 255, .94); font-size: 23px; line-height: 1; cursor: pointer; }
@media (max-width: 1100px) { .repair-reference-content > header { align-items: flex-start; flex-direction: column; } .repair-gain { min-width: 0; width: 100%; } .repair-gain > span { text-align: left; } .repair-gain-chain { justify-content: flex-start; } }
@media (max-width: 900px) { .rules-workspace { grid-template-columns: 1fr; } .repair-reference { grid-template-columns: 1fr; } .algorithm-thumbnail { width: 270px; } .repair-steps { grid-template-columns: repeat(2, 1fr); } .rule-info-grid { grid-template-columns: 1fr; } }
@media (max-width: 700px) { .repair-gain-chain { align-items: stretch; flex-direction: column; } .repair-gain-chain i { transform: rotate(90deg); text-align: center; } }
@media (max-width: 560px) { .admin-feature-page { padding: 24px; } .page-header { display: grid; } .rule-info-grid { grid-template-columns: 1fr; } }
</style>
