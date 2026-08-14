<template>
  <div class="gmqa-browser">
    <header class="gmqa-header">
      <h1>{{ datasetConfig.label }} 问题回答对管理</h1>
      <p class="subtitle">
        共 {{ filteredQuestions.length }} / {{ questions.length }} 条问题回答对 ·
        {{ datasetConfig.domain }}
      </p>

      <section v-if="isGmqa" class="benchmark-panel" aria-label="GMQA 联合查询正确率">
        <div class="benchmark-heading">
          <span>GMQA 全量评测</span>
          <strong>{{ benchmark.total }} 道问题回答对 · {{ benchmark.metric }}</strong>
        </div>
        <div class="benchmark-flow">
          <div class="benchmark-stage baseline">
            <b>{{ benchmark.noOntologyAccuracy }}%</b>
            <span>无本体、无修复</span>
          </div>
          <div class="benchmark-arrow" aria-hidden="true">→</div>
          <div class="benchmark-stage ontology">
            <b>{{ benchmark.baselineAccuracy }}%</b>
            <span>有本体、无修复</span>
          </div>
          <div class="benchmark-arrow" aria-hidden="true">→</div>
          <div class="benchmark-stage complete">
            <b>{{ benchmark.accuracy }}%</b>
            <span>有本体、有修复</span>
          </div>
        </div>
      </section>

      <!-- 统计栏 -->
      <div class="stats-bar" :class="{ compact: !isGmqa }">
        <div
          v-for="cat in categories"
          :key="cat.key"
          class="stat-chip"
          :class="{ active: activeCategory === cat.key }"
          @click="activeCategory = cat.key"
        >
          <span class="stat-num">{{ cat.count }}</span>
          <span class="stat-label">{{ cat.label }}</span>
        </div>
      </div>

      <!-- 宿主过滤 -->
      <div class="host-filter" v-if="isGmqa && activeCategory !== 'swine'">
        <button
          v-for="h in hostOptions"
          :key="h.key"
          class="host-btn"
          :class="{ active: hostFilter === h.key }"
          @click="hostFilter = h.key"
        >{{ h.label }}</button>
      </div>

      <!-- 子分类过滤 -->
      <div class="subcat-filter" v-if="isGmqa && activeCategory === 'all'">
        <button
          v-for="sc in subCategories"
          :key="sc.key"
          class="subcat-btn"
          :class="{ active: subCategory === sc.key }"
          @click="subCategory = sc.key"
        >{{ sc.label }} ({{ sc.count }})</button>
      </div>

      <!-- 搜索 -->
      <div class="search-bar">
        <span class="search-icon">🔍</span>
        <input
          v-model="search"
          type="text"
          placeholder="搜索问题、子查询描述、SQL/Cypher、结果…"
          class="search-input"
        />
        <button v-if="search" class="clear-btn" @click="search = ''">✕</button>
      </div>
    </header>

    <div class="card-list">
      <article
        v-for="q in paginatedQuestions"
        :key="q.id"
        class="question-card"
      >
        <div class="card-header">
          <span class="q-id">#{{ q.id }}</span>
          <span class="q-cat-tag" :style="{ background: catColor(q._category) }">{{ catLabel(q._category) }}</span>
          <span class="q-host-tag" v-if="q._host">{{ q._host }}</span>
        </div>
        <h2 class="q-text">{{ q.question }}</h2>

        <div class="sub-queries">
          <details
            v-for="(sq, sqKey) in q.answer"
            :key="sqKey"
            class="sub-query-detail"
          >
            <summary class="sq-summary">
              <span class="sq-label">{{ sqKey.replace('_', ' ').toUpperCase() }}</span>
              <span class="sq-desc">{{ sq.description || '子查询' }}</span>
            </summary>
            <div class="sq-body">
              <div class="query-block">
                <span class="q-type-tag">{{ sq.cypher_query ? 'Cypher' : 'SQL' }}</span>
                <pre><code>{{ sq.cypher_query || sq.sql_query }}</code></pre>
              </div>
              <div class="results-block" v-if="sq.results && sq.results.length">
                <span class="results-label">结果 ({{ sq.results.length }} 行)</span>
                <div class="results-table-wrap">
                  <table class="results-table">
                    <tbody>
                      <tr v-for="(row, ri) in sq.results.slice(0, 20)" :key="ri">
                        <td v-for="(cell, ci) in rowCells(row)" :key="ci">{{ cell }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <span v-if="sq.results.length > 20" class="truncated-hint">
                  仅显示前 20 行，共 {{ sq.results.length }} 行
                </span>
              </div>
            </div>
          </details>
        </div>
      </article>
    </div>

    <nav v-if="totalPages > 1" class="pagination" aria-label="问题回答对分页">
      <button
        type="button"
        :disabled="currentPage === 1"
        @click="currentPage -= 1"
      >上一页</button>
      <span>第 {{ currentPage }} / {{ totalPages }} 页 · 每页 {{ PAGE_SIZE }} 条</span>
      <button
        type="button"
        :disabled="currentPage === totalPages"
        @click="currentPage += 1"
      >下一页</button>
    </nav>

    <div v-if="loadError" class="empty-state">
      <span class="empty-icon">⚠</span>
      <p>{{ loadError }}</p>
    </div>
    <div v-else-if="filteredQuestions.length === 0" class="empty-state">
      <span class="empty-icon">📭</span>
      <p>没有匹配的问题回答对。</p>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import appConfig from '../config.js'

const route = useRoute()
const questions = ref([])
const search = ref('')
const activeCategory = ref('all')
const hostFilter = ref('all')
const subCategory = ref('all')
const loadError = ref('')
const PAGE_SIZE = 20
const currentPage = ref(1)

// 问答对管理页通过路由区分 GMQA、RODI-C 跨 2 数据库和跨 3 数据库。
// 后端物理数据源仍使用 config 中的 backendDataset；这里仅切换前端对应的评测文件。
const selectedDatasetKey = computed(() => {
  const requested = Array.isArray(route.query.dataset)
    ? route.query.dataset[0]
    : route.query.dataset
  const requestedConfig = appConfig.DATASETS[requested]
  // RODI 是应用领域；若只传领域名，默认打开它的第一套问答集。
  if (requestedConfig?.questionSets?.length) {
    return requestedConfig.questionSets[0].key
  }
  return requestedConfig ? requested : appConfig.DEFAULT_DATASET
})
const datasetConfig = computed(() =>
  appConfig.DATASETS[selectedDatasetKey.value] ||
  appConfig.DATASETS[appConfig.DEFAULT_DATASET],
)
const isGmqa = computed(() => selectedDatasetKey.value === 'GMQA')
const benchmark = appConfig.BENCHMARK_RESULTS.GMQA

// ---------- 分类关键词 ----------
const DISEASE_KW = ['disease', 'disorder', 'parkinson', 'colitis', 'cancer', 'diabetes', 'obesity',
  'cirrhosis', 'pancreatitis', 'constipation', 'necrotizing', 'encephalopathy', 'syndrome',
  'anorexia', 'autism', 'allergy', 'depression', 'anxiety', 'alzheimer', 'inflammatory',
  'inflammation', 'enterocolitis', 'stroke', 'schizophrenia', 'preterm', 'bloodstream',
  'necrotising', 'frail', 'cystic fibrosis', 'gastritis', 'epilepsy', 'thyroiditis',
  'hyperthyroidism', 'dysentery', 'rheumatoid', 'acne', 'atopic dermatitis',
  'cholecystitis', 'gastroenteritis', 'hypoglycemia', 'multiple sclerosis',
  'colorectal carcinoma', 'primary sclerosing', 'abdominal dysfunction', 'keratitis',
  'calcium stone', 'henoch-schoenlein', 'hypertension', 'infection', 'clostridium']

const FOOD_KW = ['food', 'diet', 'dietary', 'fiber', 'fat', 'protein', 'probiotic', 'prebiotic',
  'starch', 'polyphenol', 'carbohydrate', 'vitamin', 'omega', 'flavonoid', 'polysaccharide',
  'cranberry', 'milk', 'gluten', 'wine', 'olive', 'mulberry', 'chow', 'phycocyanin',
  'synbiotic', 'sugar', 'fruit', 'vegetable', 'tea', 'coffee', 'cocoa', 'soy',
  'nutrition', 'amino acid', 'mineral', 'phenolic', 'extract', 'grape', 'lingonberry',
  'polydextrose', 'oligofructose', 'maltodextrin', 'epigallocatechin', 'saccharomyces',
  'bifidobacteria', 'boulardii', 'anthocyanin', 'proanthocyanidin', 'glycation', 'ages',
  'molecular hydrogen', 'electrolyzed', 'resveratrol', 'curcumin', 'quercetin',
  'capsaicin', 'berberine', 'lactobacillus', 'inulin', 'propolis', 'cadmium',
  'carbendazim', 'casei', 'danshensu', 'bingpian', 'water', 'ph ']

const DRUG_KW = ['drug', 'metformin', 'medication', 'antibiotic', 'infliximab', 'insulin',
  'propidium', 'aspirin', 'ibuprofen', 'chemotherapy', 'antidepressant', 'statin',
  'ppi', 'methotrexate', 'corticosteroid', 'nsaid', 'opioid', 'laxative',
  'antipsychotic', 'acetaminophen', 'rituximab', 'adalimumab', 'vedolizumab',
  'ustekinumab', 'enrofloxacin', 'rehmannia', 'acarbose', 'cocaine', 'amoxicillin',
  'moutan', 'treated', 'treatment', 'monoazide', 'aspart', 'vancomycin']

const HOST_KW = ['human host', 'in human']
const MOUSE_KW = ['mouse', 'mice', 'murine']
const answerDescription = (question) =>
  Object.values(question.answer || {})
    .map((subquery) => subquery?.description || '')
    .join(' ')

function classify(d) {
  if (d._isSwine) return 'swine'
  const text = `${answerDescription(d)} ${d.question || ''}`.toLowerCase()
  if (DISEASE_KW.some(k => text.includes(k))) return 'disease'
  if (DRUG_KW.some(k => text.includes(k))) return 'drug'
  if (FOOD_KW.some(k => text.includes(k))) return 'food'
  return 'other'
}

function detectHost(d) {
  const text = `${d.question || ''} ${answerDescription(d)}`.toLowerCase()
  if (d._isSwine) return '猪'
  if (MOUSE_KW.some(k => text.includes(k))) return '鼠'
  if (HOST_KW.some(k => text.includes(k))) return '人'
  return ''
}

const categories = computed(() => {
  const all = questions.value
  if (!isGmqa.value) {
    return [{
      key: 'all',
      label: datasetConfig.value.databaseScope || '跨数据库问答对',
      count: all.length,
    }]
  }
  const swine = all.filter(d => d._isSwine).length
  const hm = all.filter(d => !d._isSwine)
  const disease = hm.filter(d => classify(d) === 'disease').length
  const food = hm.filter(d => classify(d) === 'food').length
  const drug = hm.filter(d => classify(d) === 'drug').length
  return [
    { key: 'all', label: '全部', count: all.length },
    { key: 'swine', label: '生猪饲养效率', count: swine },
    { key: 'disease', label: '疾病影响·人/鼠', count: disease },
    { key: 'food', label: '饮食影响·人/鼠', count: food },
    { key: 'drug', label: '药物影响·人/鼠', count: drug },
  ]
})

const hostOptions = [
  { key: 'all', label: '全部宿主' },
  { key: 'human', label: '人' },
  { key: 'mouse', label: '鼠' },
]

const subCategories = computed(() => {
  const hm = questions.value.filter(d => !d._isSwine)
  const all = hm.length
  const disease = hm.filter(d => classify(d) === 'disease').length
  const food = hm.filter(d => classify(d) === 'food').length
  const drug = hm.filter(d => classify(d) === 'drug').length
  return [
    { key: 'all', label: '全部', count: all },
    { key: 'disease', label: '疾病影响', count: disease },
    { key: 'food', label: '饮食影响', count: food },
    { key: 'drug', label: '药物影响', count: drug },
  ]
})

function catColor(cat) {
  const map = { all: '#20b486', swine: '#3D7DFF', disease: '#F96D5D', food: '#4FAE8B', drug: '#7B61FF', other: '#8895a7' }
  return map[cat] || '#8895a7'
}
function catLabel(cat) {
  const map = { all: '全部', swine: '生猪饲养效率', disease: '疾病影响', food: '饮食影响', drug: '药物影响', other: '其他' }
  return isGmqa.value
    ? (map[cat] || '其他')
    : (cat === 'all' ? (datasetConfig.value.databaseScope || '跨数据库') : cat)
}

function rowCells(row) {
  return Array.isArray(row) ? row : Object.values(row || {})
}

async function loadQuestions() {
  loadError.value = ''
  try {
    // 问答集约 4.4 MB，允许浏览器使用 HTTP 缓存，避免演示时每次进页重复下载。
    const res = await fetch(datasetConfig.value.questionSet || '/GMQA.json', { cache: 'default' })
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const raw = await res.json()
    // 只有 GMQA 使用生物医学分类；RODI-C 保留其原始跨库问答结构。
    raw.forEach(d => {
      d.answer = d.answer || {}
      d._isSwine = isGmqa.value && Object.values(d.answer).some(sq => sq?.cypher_query)
      d._category = isGmqa.value ? classify(d) : 'all'
      d._host = isGmqa.value ? detectHost(d) : ''
    })
    questions.value = raw
    currentPage.value = 1
  } catch (e) {
    questions.value = []
    loadError.value = `无法加载 ${datasetConfig.value.label} 问答对（${e.message}）`
    console.error('加载问题回答对失败', e)
  }
}

onMounted(loadQuestions)
watch(selectedDatasetKey, () => {
  activeCategory.value = 'all'
  hostFilter.value = 'all'
  subCategory.value = 'all'
  search.value = ''
  currentPage.value = 1
  loadQuestions()
})

const filteredQuestions = computed(() => {
  let list = questions.value

  if (isGmqa.value) {
    // GMQA 才使用生猪、疾病、饮食、药物与宿主分类。
    if (activeCategory.value === 'swine') {
      list = list.filter(d => d._isSwine)
    } else if (activeCategory.value !== 'all') {
      list = list.filter(d => d._category === activeCategory.value)
    }
    if (activeCategory.value === 'all' && subCategory.value !== 'all') {
      list = list.filter(d => d._category === subCategory.value)
    }
    if (activeCategory.value !== 'swine' && hostFilter.value === 'human') {
      list = list.filter(d => d._host === '人')
    } else if (activeCategory.value !== 'swine' && hostFilter.value === 'mouse') {
      list = list.filter(d => d._host === '鼠')
    }
  }

  // 搜索
  if (search.value.trim()) {
    const kw = search.value.toLowerCase()
    list = list.filter(q => {
      if (String(q.question || '').toLowerCase().includes(kw)) return true
      if (String(q.id || '').toLowerCase().includes(kw)) return true
      for (const sq of Object.values(q.answer || {})) {
        if (String(sq?.description || '').toLowerCase().includes(kw)) return true
        if (String(sq?.cypher_query || '').toLowerCase().includes(kw)) return true
        if (String(sq?.sql_query || '').toLowerCase().includes(kw)) return true
        if (sq.results) {
          for (const row of sq.results) {
            for (const cell of rowCells(row)) {
              if (String(cell).toLowerCase().includes(kw)) return true
            }
          }
        }
      }
      return false
    })
  }
  return list
})

const totalPages = computed(() =>
  Math.max(1, Math.ceil(filteredQuestions.value.length / PAGE_SIZE)),
)
const paginatedQuestions = computed(() => {
  const start = (currentPage.value - 1) * PAGE_SIZE
  return filteredQuestions.value.slice(start, start + PAGE_SIZE)
})

// 任一过滤条件变更后回到第一页，避免旧页码超出新结果范围而显示空白。
watch([activeCategory, hostFilter, subCategory, search], () => {
  currentPage.value = 1
})
watch(totalPages, (pages) => {
  if (currentPage.value > pages) currentPage.value = pages
})
</script>

<style scoped>
.gmqa-browser {
  max-width: 1320px;
  margin: 0 auto;
  padding: 8px 22px 52px;
  font-family: 'Inter', 'PingFang SC', 'Microsoft YaHei', sans-serif;
  color: #1a1a2e;
}

.gmqa-header {
  text-align: center;
  margin-bottom: 12px;
}
.page-eyebrow {
  margin: 0 0 8px;
  color: #4c7de5;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: .14em;
}
.gmqa-header h1 {
  font-size: clamp(25px, 2.2vw, 32px);
  font-weight: 850;
  margin: 0 0 5px;
  color: #102e55;
  letter-spacing: -.025em;
}
.gmqa-header .subtitle {
  font-size: 13px;
  color: #536981;
  margin: 0 0 9px;
  font-weight: 650;
}

.benchmark-panel {
  display: grid;
  grid-template-columns: minmax(220px, 0.78fr) minmax(540px, 1.72fr);
  align-items: stretch;
  gap: 10px;
  max-width: 1160px;
  margin: 0 auto 9px;
  padding: 8px 10px;
  text-align: left;
  background: linear-gradient(120deg, #eef5ff 0%, #f7f4ff 52%, #effbf7 100%);
  border: 1px solid #b8cff7;
  border-radius: 13px;
  box-shadow: 0 10px 26px rgb(47 96 184 / 9%);
}
.benchmark-heading {
  display: grid;
  align-content: center;
  gap: 4px;
  padding: 4px 8px;
}
.benchmark-heading span {
  color: #4778d5;
  font-size: 11px;
  font-weight: 850;
  letter-spacing: .08em;
}
.benchmark-heading strong {
  color: #173f78;
  font-size: clamp(14px, 1.25vw, 17px);
  line-height: 1.35;
}
.benchmark-flow {
  display: grid;
  grid-template-columns: minmax(145px, 1fr) auto minmax(145px, 1fr) auto minmax(145px, 1fr);
  align-items: center;
  gap: 7px;
}
.benchmark-stage {
  display: grid;
  min-height: 58px;
  place-content: center;
  gap: 4px;
  text-align: center;
  background: rgb(255 255 255 / 88%);
  border: 1px solid #d5e1f3;
  border-radius: 10px;
}
.benchmark-stage b {
  color: #204f9d;
  font-size: 22px;
  line-height: 1;
}
.benchmark-stage span {
  color: #566a84;
  font-size: 10px;
  font-weight: 800;
}
.benchmark-stage.ontology { border-color: #c3b2e4; }
.benchmark-stage.complete {
  background: #ecfaf5;
  border-color: #72c7ae;
  box-shadow: 0 10px 22px rgb(17 143 106 / 13%);
}
.benchmark-stage.complete b { color: #078164; }
.benchmark-arrow {
  color: #3d7dff;
  font-size: 18px;
  font-weight: 900;
}

/* 统计栏 */
.stats-bar {
  display: grid;
  grid-template-columns: repeat(5, minmax(150px, 1fr));
  gap: 6px;
  max-width: 1100px;
  margin: 0 auto 7px;
}
.stats-bar.compact {
  display: flex;
  justify-content: center;
}
.stats-bar.compact .stat-chip { min-width: 260px; }
.stat-chip {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 6px 10px;
  border-radius: 10px;
  background: #f1f5fc;
  border: 1px solid #e0e8f5;
  cursor: pointer;
  transition: all .15s;
  min-width: 0;
}
.stat-chip:hover { background: #eaf2ff; box-shadow: 0 8px 20px rgb(61 125 255 / 10%); }
.stat-chip.active { border-color: #3d7dff; background: #eaf2ff; box-shadow: 0 10px 24px rgb(61 125 255 / 14%); }
.stat-num { font-size: 20px; font-weight: 800; color: #2868e8; line-height: 1.15; }
.stat-label { font-size: 11px; color: #4f6178; margin-top: 1px; font-weight: 750; }

/* 宿主 / 子分类过滤 */
.host-filter, .subcat-filter {
  display: flex;
  justify-content: center;
  gap: 6px;
  margin-bottom: 7px;
  flex-wrap: wrap;
}
.host-btn, .subcat-btn {
  border: 1px solid #dde3ef;
  background: #fff;
  padding: 4px 10px;
  border-radius: 20px;
  font-size: 11px;
  font-weight: 700;
  cursor: pointer;
  color: #4a5568;
  transition: all .15s;
}
.host-btn:hover, .subcat-btn:hover { background: #f0f4fb; }
.host-btn.active, .subcat-btn.active { background: #3d7dff; color: #fff; border-color: #3d7dff; }

/* 搜索 */
.search-bar {
  display: flex;
  align-items: center;
  max-width: 900px;
  margin: 0 auto;
  background: #f4f6fb;
  border: 1px solid #e0e6f0;
  border-radius: 10px;
  padding: 0 11px;
  transition: border-color .2s;
}
.search-bar:focus-within { border-color: #3d7dff; }
.search-icon { font-size: 15px; flex-shrink: 0; }
.search-input {
  flex: 1; border: none; background: transparent;
  padding: 9px 8px; font-size: 13px; outline: none; color: #1a1a2e;
}
.search-input::placeholder { color: #aab5c0; }
.clear-btn {
  background: none; border: none; font-size: 16px; color: #8b95a0;
  cursor: pointer; padding: 4px 6px; border-radius: 50%;
}
.clear-btn:hover { color: #333; background: #e0e4ec; }

/* 卡片 */
.card-list { display: flex; flex-direction: column; gap: 10px; margin-top: 12px; }
.question-card {
  background: linear-gradient(145deg, #fff, #fbfdff); border: 1px solid #dbe5f4; border-radius: 14px;
  padding: 14px 16px; box-shadow: 0 6px 18px rgba(47,78,126,.07); transition: box-shadow .15s, border-color .15s, transform .15s;
}
.question-card:hover { border-color: #a9c5f4; box-shadow: 0 16px 38px rgba(47,78,126,.15); transform: translateY(-1px); }

.card-header { display: flex; gap: 6px; align-items: center; margin-bottom: 5px; flex-wrap: wrap; }
.q-id {
  flex-shrink: 0; background: #3d7dff; color: #fff;
  font-size: 11px; font-weight: 800; padding: 3px 8px; border-radius: 6px;
}
.q-cat-tag {
  font-size: 11px; font-weight: 750; color: #fff; padding: 3px 8px; border-radius: 6px;
}
.q-host-tag {
  font-size: 11px; font-weight: 700; background: #edf1f6; color: #536176; padding: 3px 8px; border-radius: 6px;
}
.q-text { font-size: 15px; font-weight: 750; line-height: 1.5; margin: 0; color: #12213b; }

.sub-queries { margin-top: 10px; display: flex; flex-direction: column; gap: 6px; }

.sub-query-detail {
  background: #f6f9fd; border: 1px solid #dfe7f2; border-radius: 9px; padding: 0 13px;
}
.sq-summary {
  display: flex; align-items: center; gap: 8px; padding: 9px 0;
  cursor: pointer; list-style: none; user-select: none; font-size: 13px;
}
.sq-summary::-webkit-details-marker { display: none; }
.sq-summary::before {
  content: '▸'; font-size: 12px; color: #8895a7; transition: transform .15s; flex-shrink: 0;
}
.sub-query-detail[open] .sq-summary::before { transform: rotate(90deg); }
.sq-label {
  font-size: 10px; font-weight: 800; text-transform: uppercase; letter-spacing: .6px;
  color: #2868e8; background: #e7f0ff; padding: 3px 7px; border-radius: 5px; flex-shrink: 0;
}
.sq-desc { color: #35475f; line-height: 1.5; font-weight: 650; }

.sq-body { padding: 0 0 10px; }

.query-block {
  position: relative; background: #1e1e2e; border-radius: 8px;
  padding: 10px 12px; margin-bottom: 9px;
}
.q-type-tag {
  position: absolute; top: -1px; right: 12px; font-size: 10px; font-weight: 700;
  background: #3d7dff; color: #fff; padding: 2px 7px; border-radius: 0 0 5px 5px;
}
.query-block pre { margin: 0; overflow-x: auto; }
.query-block code {
  font-family: 'JetBrains Mono', 'Fira Code', 'Consolas', monospace;
  font-size: 12px; color: #dbe4ff; line-height: 1.6; white-space: pre-wrap; word-break: break-all;
}

.results-block { margin-top: 4px; }
.results-label { font-size: 12px; font-weight: 750; color: #52677f; }
.results-table-wrap {
  margin-top: 6px; max-height: 320px; overflow: auto;
  border: 1px solid #e8ecf4; border-radius: 8px;
}
.results-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.results-table td { padding: 7px 10px; border-bottom: 1px solid #e8edf5; }
.results-table td:nth-child(1) { background: #f5f0ff; color: #4a3f6b; }
.results-table td:nth-child(2) { background: #f0f7fb; color: #3a5670; }
.results-table td:nth-child(3) { background: #f2fbf5; color: #3d5a45; }
.results-table td:nth-child(4) { background: #fef9f0; color: #6b5540; }
.results-table td:nth-child(5) { background: #fff5f5; color: #6b4040; }
.results-table tr:hover td { filter: brightness(0.96); }
.results-table tr:last-child td { border-bottom: none; }
.truncated-hint { display: block; margin-top: 6px; font-size: 12px; color: #a0aec0; font-style: italic; }

.pagination {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  margin: 16px 0 0;
  color: #536981;
  font-size: 12px;
  font-weight: 700;
}
.pagination button {
  min-width: 72px;
  padding: 6px 12px;
  color: #2868e8;
  font-size: 12px;
  font-weight: 750;
  background: #fff;
  border: 1px solid #bfd1ef;
  border-radius: 8px;
  cursor: pointer;
}
.pagination button:hover:not(:disabled) { background: #eaf2ff; }
.pagination button:disabled { color: #aab5c0; cursor: not-allowed; opacity: .7; }

.empty-state { text-align: center; padding: 80px 20px; color: #a0aec0; }
.empty-icon { font-size: 48px; }
.empty-state p { font-size: 16px; margin-top: 12px; }

@media (max-width: 1120px) {
  .benchmark-panel { grid-template-columns: 1fr; }
  .benchmark-heading { text-align: center; }
  .stats-bar { grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); }
}

@media (max-width: 720px) {
  .gmqa-browser { padding: 12px 12px 48px; }
  .gmqa-header h1 { font-size: 27px; }
  .gmqa-header .subtitle { font-size: 13px; }
  .benchmark-panel { padding: 10px; }
  .benchmark-flow { grid-template-columns: 1fr; }
  .benchmark-arrow { transform: rotate(90deg); }
  .question-card { padding: 14px 13px; }
  .q-text { font-size: 15px; }
}
</style>
