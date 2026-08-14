<template>
  <section class="admin-page">
    <header class="hero-header">
      <div>
        <h1>知识库构建工作台</h1>
        <p class="intro">
          欢迎回来，{{ username }}。在这里管理知识库，对数据源和本体层进行构建、管理。
        </p>
      </div>
      <div class="hero-status" aria-label="当前工作状态">
        <span class="offline-badge"><i></i> Offline · 管理员知识构建</span>
        <img
          class="dashboard-emblem"
          src="/hzau-emblem.svg"
          alt="华中农业大学校徽"
        />
      </div>
    </header>

    <div class="stats" aria-label="知识库资产统计">
      <RouterLink to="/admin/qa-pairs" class="stat-link">
        <span>应用领域</span>
        <b>{{ isLoading ? "…" : stats.domainCount }}</b>
        <small>GMQA、RODI 应用领域 →</small>
      </RouterLink>

      <RouterLink to="/admin/data" class="stat-link">
        <span>已接入数据库</span>
        <b>{{ isLoading ? "…" : stats.databaseCount }}</b>
        <small>查看数据库、表与真实数据 →</small>
      </RouterLink>

      <RouterLink to="/admin/ontology" class="stat-link">
        <span>领域本体</span>
        <b>{{ isLoading ? "…" : stats.ontologyCount }}</b>
        <small>构建统一语义层 →</small>
      </RouterLink>

      <RouterLink to="/admin/mappings" class="stat-link">
        <span>有效映射</span>
        <b>{{ isLoading ? "…" : stats.mappingCount }}</b>
        <small>核验本体与表字段关系 →</small>
      </RouterLink>
    </div>
    <p v-if="statsError" class="stats-error">{{ statsError }}</p>

    <DataAssetFlow />

    <section class="construction-flow" aria-labelledby="construction-title">
      <div class="section-heading">
        <div>
          <h2 id="construction-title">管理员知识库构建流程</h2>
        </div>
        <p>本体与数据源准备完成后，通过智能化映射形成可供用户查询的虚拟知识图谱。</p>
      </div>

      <ol class="flow-steps">
        <li v-for="step in constructionSteps" :key="step.no">
          <RouterLink :to="step.route">
            <span>{{ step.no }}</span>
            <div>
              <strong>{{ step.title }}</strong>
              <small>{{ step.description }}</small>
            </div>
          </RouterLink>
        </li>
      </ol>
    </section>

    <section class="quick-section" aria-labelledby="quick-title">
      <div class="section-heading">
        <div>
          <h2 id="quick-title">知识库管理入口</h2>
        </div>
      </div>

      <div class="action-grid">
        <RouterLink v-for="action in quickActions" :key="action.route" :to="action.route">
          <span>{{ action.no }}</span>
          <h3>{{ action.title }}</h3>
          <p>{{ action.description }}</p>
          <small>进入管理 →</small>
        </RouterLink>
      </div>
    </section>
  </section>
</template>

<script setup>
import { onMounted, reactive, ref } from "vue";
import axios from "axios";
import DataAssetFlow from "../../components/admin/DataAssetFlow.vue";
import appConfig from "../../config.js";

const username = localStorage.getItem("fqma-username") || "admin";

const stats = reactive({
  domainCount: 0,
  databaseCount: 0,
  ontologyCount: 0,
  mappingCount: 0,
});
const isLoading = ref(true);
const statsError = ref("");

const constructionSteps = [
  {
    no: "01",
    title: "构建领域本体",
    description: "由领域专家定义概念、属性与关系，形成统一语义层。",
    route: "/admin/ontology",
  },
  {
    no: "02",
    title: "接入异构数据源",
    description: "先接入 Neo4j、MySQL、PostgreSQL，再向目标库导入并核验真实数据。",
    route: "/admin/data",
  },
  {
    no: "03",
    title: "完成智能化映射",
    description: "将数据库表和字段映射到本体概念与属性。",
    route: "/admin/mappings",
  },
  {
    no: "04",
    title: "维护规则与智能体",
    description: "配置一阶逻辑规则、全局模型、温度、路由候选 Top-K 与修复迭代上限。",
    route: "/admin/rules",
  },
  {
    no: "05",
    title: "验证知识服务",
    description: "通过问题回答对与查询日志核验跨库执行结果。",
    route: "/admin/qa-pairs",
  },
];

const quickActions = [
  {
    no: "01",
    title: "本体管理",
    description: "导入、构建并校验领域本体，查看虚拟知识图谱语义结构。",
    route: "/admin/ontology",
  },
  {
    no: "02",
    title: "数据源管理",
    description: "查看数据库、真实数据表、字段结构与数据样例。",
    route: "/admin/data",
  },
  {
    no: "03",
    title: "数据导入",
    description: "向已配置的数据源导入结构化文件并完成入库准备。",
    route: "/admin/import",
  },
  {
    no: "04",
    title: "智能化映射",
    description: "生成并审核数据库字段到本体概念与属性的映射关系。",
    route: "/admin/mappings",
  },
  {
    no: "05",
    title: "规则库",
    description: "维护语义修复智能体使用的一阶逻辑规则与版本。",
    route: "/admin/rules",
  },
  {
    no: "06",
    title: "智能体管理",
    description: "查看 LangGraph 拓扑，配置全局运行参数与各智能体真实职责。",
    route: "/admin/agents",
  },
  {
    no: "07",
    title: "问题回答对",
    description: "查看 GMQA 364 条及 RODI-C 跨 2 / 3 数据库问答集。",
    route: "/admin/qa-pairs",
  },
  {
    no: "08",
    title: "日志管理",
    description: "追踪 SPARQL、语义路由、SQL/Cypher、修复与聚合过程。",
    route: "/admin/logs",
  },
];

function headers() {
  return {
    Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
  };
}

async function loadStats() {
  isLoading.value = true;
  statsError.value = "";

  try {
    const [datasetResponse, ontologyResponse, mappingResponse] =
      await Promise.all([
        axios.get(`${appConfig.API_BASE_URL}/admin/datasets`, { headers: headers() }),
        axios.get(`${appConfig.API_BASE_URL}/admin/ontologies`, { headers: headers() }),
        axios.get(`${appConfig.API_BASE_URL}/admin/mappings`, { headers: headers() }),
      ]);

    const datasets = datasetResponse.data.items || [];
    // 应用领域按 GMQA、RODI 统计；RODI-C 跨 2 / 3 数据库是领域内问答集，不重复计数。
    stats.domainCount = Object.values(appConfig.DATASETS).filter(
      (dataset) => dataset.visibleInAdmin !== false,
    ).length;
    stats.databaseCount = datasets.reduce(
      (total, dataset) => total + Number(dataset.database_count || 0),
      0,
    );
    stats.ontologyCount = (ontologyResponse.data.items || []).length;
    stats.mappingCount = (mappingResponse.data.items || []).length;
  } catch (error) {
    statsError.value =
      error.response?.data?.error || "知识库统计加载失败，请检查后端服务。";
  } finally {
    isLoading.value = false;
  }
}

onMounted(loadStats);
</script>

<style scoped>
.admin-page {
  padding: 38px;
}

.hero-header,
.section-heading {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 24px;
  max-width: 1280px;
}

.eyebrow {
  margin: 0;
  color: #4c7de5;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.14em;
}

.hero-header h1 {
  margin: 9px 0;
  font-size: 32px;
}

.intro {
  margin: 0;
  color: var(--muted);
  line-height: 1.7;
}

.hero-status {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: flex-end;
  gap: 12px;
}

.offline-badge {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  color: #356a52;
  border: 1px solid #b9dccd;
  border-radius: 999px;
  background: #eefaf5;
  font-size: 12px;
  font-weight: 800;
}

.dashboard-emblem {
  display: block;
  width: 58px;
  height: 58px;
  object-fit: contain;
  pointer-events: none;
  filter: drop-shadow(0 7px 13px rgba(32, 93, 66, 0.16));
}

.offline-badge i {
  width: 8px;
  height: 8px;
  background: #36a875;
  border-radius: 50%;
  box-shadow: 0 0 0 4px rgba(54, 168, 117, 0.14);
}

.stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(160px, 1fr));
  gap: 16px;
  max-width: 1280px;
  margin: 30px 0;
}

.stat-link {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 7px 14px;
  padding: 20px;
  color: inherit;
  border: 1px solid var(--line);
  border-radius: 18px;
  background: var(--surface-solid);
  box-shadow: var(--shadow-soft);
  text-decoration: none;
  transition: transform 0.2s, border-color 0.2s;
}

.stat-link:hover {
  border-color: #89aaff;
  transform: translateY(-3px);
}

.stat-link span {
  color: var(--muted);
  font-size: 13px;
  font-weight: 700;
}

.stat-link b {
  grid-row: span 2;
  color: #3b75eb;
  font-size: 31px;
}

.stat-link small {
  color: #4f7ce0;
  font-size: 11px;
}

.stats-error {
  max-width: 1280px;
  margin: -17px 0 22px;
  color: #bd4c59;
  font-size: 13px;
}

.construction-flow,
.quick-section {
  max-width: 1280px;
  margin-top: 32px;
}

.section-heading h2 {
  margin: 7px 0 0;
  font-size: 24px;
}

.section-heading > p {
  max-width: 520px;
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.flow-steps {
  display: grid;
  grid-template-columns: repeat(5, minmax(150px, 1fr));
  gap: 12px;
  margin: 20px 0 0;
  padding: 0;
  list-style: none;
  counter-reset: none;
}

.flow-steps li {
  position: relative;
}

.flow-steps li:not(:last-child)::after {
  position: absolute;
  top: 28px;
  right: -10px;
  z-index: 2;
  color: #82a3e8;
  content: "→";
  font-weight: 900;
}

.flow-steps a {
  display: grid;
  grid-template-columns: 34px 1fr;
  gap: 11px;
  min-height: 112px;
  padding: 17px;
  color: inherit;
  border: 1px solid var(--line);
  border-radius: 16px;
  background: var(--surface-solid);
  text-decoration: none;
}

.flow-steps a:hover {
  border-color: #89aaff;
  background: #f6f9ff;
}

.flow-steps a > span {
  display: grid;
  width: 34px;
  height: 34px;
  place-items: center;
  color: #fff;
  background: #3d7dff;
  border-radius: 10px;
  font-size: 11px;
  font-weight: 800;
}

.flow-steps strong,
.flow-steps small {
  display: block;
}

.flow-steps strong {
  margin-bottom: 7px;
  font-size: 14px;
}

.flow-steps small {
  color: var(--muted);
  font-size: 11px;
  line-height: 1.55;
}

.quick-section {
  padding-bottom: 24px;
}

.action-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(190px, 1fr));
  gap: 15px;
  margin-top: 20px;
}

.action-grid a {
  display: block;
  padding: 21px;
  color: inherit;
  border: 1px solid var(--line);
  border-radius: 17px;
  background: var(--surface-solid);
  box-shadow: var(--shadow-soft);
  text-decoration: none;
  transition: transform 0.2s, border-color 0.2s;
}

.action-grid a:hover {
  border-color: #89aaff;
  transform: translateY(-3px);
}

.action-grid span {
  color: #5d8bf0;
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 0.08em;
}

.action-grid h3 {
  margin: 13px 0 8px;
  font-size: 17px;
}

.action-grid p {
  min-height: 62px;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.65;
}

.action-grid small {
  display: inline-block;
  margin-top: 13px;
  color: #4f7ce0;
  font-size: 11px;
  font-weight: 800;
}

@media (max-width: 1100px) {
  .stats,
  .action-grid {
    grid-template-columns: repeat(2, minmax(180px, 1fr));
  }

  .flow-steps {
    grid-template-columns: repeat(2, minmax(200px, 1fr));
  }

  .flow-steps li::after {
    display: none;
  }
}

@media (max-width: 650px) {
  .admin-page {
    padding: 24px;
  }

  .hero-header,
  .section-heading {
    display: grid;
  }

  .hero-status {
    justify-content: flex-start;
  }

  .dashboard-emblem {
    width: 50px;
    height: 50px;
  }

  .stats,
  .action-grid,
  .flow-steps {
    grid-template-columns: 1fr;
  }
}
</style>
