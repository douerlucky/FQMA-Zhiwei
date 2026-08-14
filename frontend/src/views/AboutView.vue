<template>
  <section ref="pageRoot" class="demo-page" :class="{ presenting: presentationMode }">
    <header class="demo-toolbar">
      <div class="demo-brand">
        <img src="/fqma-mark.svg" alt="FQMA 标志" />
        <div>
          <strong>项目介绍和快速开始</strong>
          <span>{{ appConfig.APP_NAME_ZH }} · {{ appConfig.APP_NAME_EN }}</span>
        </div>
      </div>

      <nav class="demo-steps" aria-label="项目内容导航">
        <button
          v-for="(step, index) in steps"
          :key="step.id"
          type="button"
          :class="{ active: activeStep === step.id, visited: index < activeIndex }"
          @click="selectStep(step.id)"
        >
          <span>{{ String(index + 1).padStart(2, "0") }}</span>
          {{ step.label }}
        </button>
      </nav>

      <div class="demo-tools">
        <span class="step-counter">{{ activeIndex + 1 }} / {{ steps.length }}</span>
        <button type="button" class="tool-button" @click="togglePresentationMode">
          {{ presentationMode ? "退出全屏" : "全屏浏览" }}
        </button>
      </div>
    </header>

    <Transition :name="transitionName" mode="out-in">
      <main :key="activeStep" class="demo-stage">
        <section v-if="activeStep === 'innovation'" class="demo-slide innovation-slide">
          <div class="slide-heading innovation-hero">
            <h1>{{ appConfig.APP_TITLE_ZH }}</h1>
          </div>

          <div class="innovation-section-heading">
            <h2 class="innovation-section-title">系统创新</h2>
          </div>

          <!-- 系统名称与能力定位各自使用独立卡片，便于答辩时分层讲解。 -->
          <div class="innovation-system-card" aria-label="本体驱动的多源异构数据联合查询多智能体系统">
            <h2>本体驱动的多源异构数据联合查询多智能体系统</h2>
          </div>

          <div
            class="innovation-positioning-card"
            aria-label="本体语义、多智能体协同赋能信息系统"
          >
            <span class="positioning-capability-line"><span class="positioning-shared">本体语义、多智能体协同赋能</span><span class="positioning-information">信息系统</span></span>
          </div>

          <div class="innovation-grid">
            <article v-for="item in innovations" :key="item.title" :class="item.color">
              <span class="innovation-number" aria-hidden="true">{{ item.label }}</span>
              <div class="innovation-copy">
                <h2>{{ item.title }}</h2>
                <p>{{ item.problem }}</p>
              </div>
            </article>
          </div>

        </section>

        <section v-else-if="activeStep === 'architecture'" class="demo-slide figure-slide">
          <figure class="presentation-figure architecture-figure" @click="openFigure(systemArchitecture, '系统总体架构')">
            <img :src="systemArchitecture" alt="FQMA 系统总体架构图" />
          </figure>
        </section>

        <section v-else-if="activeStep === 'workflow'" class="demo-slide workflow-slide figure-slide">
          <div class="workflow-switch" role="tablist" aria-label="工作流程展示内容">
            <button type="button" :class="{ active: workflowView === 'overview' }" @click="workflowView = 'overview'">整体流程图</button>
            <button type="button" :class="{ active: workflowView === 'example' }" @click="workflowView = 'example'">案例结构图</button>
          </div>

          <figure
            v-if="workflowView === 'overview'"
            class="presentation-figure workflow-figure"
            @click="openFigure(overallWorkflow, 'FQMA 系统整体流程图')"
          >
            <img :src="overallWorkflow" alt="FQMA 系统整体流程图" />
          </figure>

          <figure
            v-else
            class="presentation-figure workflow-figure"
            @click="openFigure(knowledgeArchitecture, 'GMQA #29 案例结构图')"
          >
            <img :src="knowledgeArchitecture" alt="GMQA #29 案例结构图" />
          </figure>
        </section>

        <section v-else-if="activeStep === 'demo'" class="demo-slide live-demo-slide">
          <div class="slide-heading compact">
            <p>04 · 快速开始</p>
            <h1>选择知识库管理或联邦智能查询</h1>
            <span>根据使用目标进入对应工作台，完成知识资产管理或自然语言跨库查询。</span>
          </div>

          <div class="role-demo-grid">
            <article class="role-demo admin-demo">
              <header>
                <span>Offline · 知识构建</span>
                <h2>管理员：构建与管理知识库</h2>
                <p>负责构建和维护领域本体、数据源、映射文件、规则与智能体配置。</p>
              </header>
              <ol class="demo-checklist">
                <li><button type="button" @click="openRolePage('admin', '/admin/ontology?domain=GMQA')"><b>1</b><span><strong>本体</strong><small>查看 Class、DP 和 OP 组成的统一语义层</small></span></button></li>
                <li class="paired-checkpoint">
                  <button type="button" @click="openRolePage('admin', '/admin/data?domain=GMQA')"><b>2A</b><span><strong>数据源</strong><small>查看 Neo4j / MySQL / PostgreSQL 的真实表、字段和样例数据</small></span></button>
                  <button type="button" @click="openRolePage('admin', '/admin/import?domain=GMQA')"><b>2B</b><span><strong>数据导入</strong><small>向已接入的目标数据库导入结构化数据并完成字段配置</small></span></button>
                </li>
                <li><button type="button" @click="openRolePage('admin', '/admin/mappings?domain=GMQA')"><b>3</b><span><strong>智能化映射与缓存</strong><small>核验本体概念、属性与表字段的对应，并复用已验证映射</small></span></button></li>
                <li><button type="button" @click="openRolePage('admin', '/admin/rules')"><b>4</b><span><strong>规则与智能体</strong><small>管理一阶逻辑规则库和四智能体协作拓扑</small></span></button></li>
              </ol>
            </article>

            <article class="role-demo user-demo">
              <header>
                <span>在线查询</span>
                <h2>普通用户：只提问，由系统完成跨库执行</h2>
                <p>选择“拟杆菌关联分析”，查看四个智能体的流式交接、查询转换和聚合结果。</p>
              </header>
              <div class="query-demo-question">
                <span>GMQA 推荐问题</span>
                <p>{{ quickStartQuestion }}</p>
              </div>
              <ol class="user-demo-flow">
                <li><b>1</b><span>点击示例问题</span></li>
                <li><b>2</b><span>观察四个智能体流式执行</span></li>
                <li><b>3</b><span>展开 Cypher / SQL 与真实返回值</span></li>
                <li><b>4</b><span>查看跨库聚合结果</span></li>
              </ol>
              <button type="button" class="start-query-button" @click="startUserQuery('GMQA', quickStartQuestion, 'gmqa-29')">
                运行 GMQA 示例 →
              </button>
              <div class="query-demo-question rodi-question">
                <span>RODI 可运行示例</span>
                <p>{{ rodiQuickStartQuestion }}</p>
              </div>
              <button type="button" class="start-query-button rodi-button" @click="startUserQuery('RODI', rodiQuickStartQuestion, 'rodi-cross3-2')">
                运行 RODI 示例 →
              </button>
              <p v-if="roleActionError" class="role-error">{{ roleActionError }}</p>
            </article>
          </div>
        </section>

      </main>
    </Transition>

    <footer class="demo-footer">
      <button type="button" :disabled="activeIndex === 0" @click="previousStep">← 上一页</button>
      <div>
        <span v-for="step in steps" :key="step.id" :class="{ active: activeStep === step.id }"></span>
      </div>
      <button type="button" :disabled="activeIndex === steps.length - 1" @click="nextStep">下一页 →</button>
    </footer>

    <Transition name="modal-fade">
      <div v-if="figureViewer.open" class="figure-viewer" role="dialog" aria-modal="true" :aria-label="figureViewer.title" @click.self="closeFigure">
        <header>
          <div><strong>{{ figureViewer.title }}</strong><span>滚轮或按钮缩放，拖动滚动条查看细节</span></div>
          <div class="viewer-controls">
            <button type="button" @click="changeFigureZoom(-10)">−</button>
            <span>{{ figureViewer.zoom }}%</span>
            <button type="button" @click="changeFigureZoom(10)">＋</button>
            <button type="button" @click="figureViewer.zoom = 100">适合屏幕</button>
            <button type="button" @click="closeFigure">关闭</button>
          </div>
        </header>
        <div class="viewer-canvas">
          <img :src="figureViewer.src" :alt="figureViewer.title" :style="{ width: `${figureViewer.zoom}%` }" />
        </div>
      </div>
    </Transition>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import axios from "axios";
import appConfig from "../config.js";

const router = useRouter();
const pageRoot = ref(null);
const presentationMode = ref(false);
const activeStep = ref(localStorage.getItem("fqma-about-step") || "innovation");
const workflowView = ref("overview");
const transitionName = ref("slide-next");
const roleActionError = ref("");
const currentRole = ref(localStorage.getItem("fqma-role") || "user");
// 答辩展示统一使用已确认的最终版总体架构图。
const systemArchitecture = "/diagrams/fqma-system-architecture-final2.png?v=20260811-final2";
const knowledgeArchitecture = "/diagrams/fqma-knowledge-architecture.png?v=20260808-2";
const overallWorkflow = "/diagrams/fqma-overall-workflow.png?v=20260808-figure2";

const steps = [
  { id: "innovation", label: "系统创新" },
  { id: "architecture", label: "总体架构" },
  { id: "workflow", label: "工作流程" },
  { id: "demo", label: "快速开始" },
];

const activeIndex = computed(() => Math.max(0, steps.findIndex((step) => step.id === activeStep.value)));

const innovations = [
  {
    label: "一",
    title: "LangGraph 多智能体协同",
    problem: "单一模型难以稳定完成复杂跨库查询。",
    color: "blue",
  },
  {
    label: "二",
    title: "本体语义共享与映射",
    problem: "解决数据孤岛问题，查询路由",
    color: "purple",
  },
  {
    label: "三",
    title: "一阶逻辑迭代修复",
    problem: "减少大模型幻觉，提高查询精度",
    color: "teal",
  },
];

const quickStartQuestion = "我正在研究生猪饲养效率相关的肠道微生态变化，想了解拟杆菌（Bacteroides）是否与饲养效率显著相关；若相关，哪些宿主基因会降低其丰度，这些基因分别参与哪些 KEGG 代谢通路？";
const rodiQuickStartQuestion = "查询委员会 ID 1000 的全部成员，并返回成员 ID、邮箱、名字和姓氏。";

const figureViewer = reactive({ open: false, src: "", title: "", zoom: 100 });

function selectStep(stepId) {
  const nextIndex = steps.findIndex((step) => step.id === stepId);
  if (nextIndex < 0) return;
  transitionName.value = nextIndex >= activeIndex.value ? "slide-next" : "slide-prev";
  activeStep.value = stepId;
  localStorage.setItem("fqma-about-step", stepId);
  nextTick(() => document.querySelector(".page-router-view")?.scrollTo({ top: 0, behavior: "smooth" }));
}

function previousStep() {
  if (activeIndex.value > 0) selectStep(steps[activeIndex.value - 1].id);
}

function nextStep() {
  if (activeIndex.value < steps.length - 1) selectStep(steps[activeIndex.value + 1].id);
}

async function togglePresentationMode() {
  if (!presentationMode.value) {
    presentationMode.value = true;
    await nextTick();
    try {
      await pageRoot.value?.requestFullscreen?.();
    } catch (error) {
      console.warn("浏览器未进入原生全屏，已使用页面全屏模式。", error);
    }
    return;
  }
  presentationMode.value = false;
  if (document.fullscreenElement) await document.exitFullscreen?.();
}

function openFigure(src, title) {
  figureViewer.src = src;
  figureViewer.title = title;
  figureViewer.zoom = 100;
  figureViewer.open = true;
}

function closeFigure() {
  figureViewer.open = false;
}

function changeFigureZoom(change) {
  figureViewer.zoom = Math.min(180, Math.max(50, figureViewer.zoom + change));
}

async function ensureRole(targetRole) {
  currentRole.value = localStorage.getItem("fqma-role") || "user";
  if (currentRole.value === targetRole) return true;
  const roles = (localStorage.getItem("fqma-roles") || currentRole.value).split(",").filter(Boolean);
  if (targetRole === "admin" && !roles.includes("admin")) {
    roleActionError.value = "当前账号没有管理员权限，请使用同时具有管理员与普通用户权限的账号。";
    return false;
  }
  try {
    const { data } = await axios.post(`${appConfig.API_BASE_URL}/switch-role`, { requested_role: targetRole });
    localStorage.setItem("fqma-token", data.token);
    localStorage.setItem("fqma-role", data.role);
    localStorage.setItem("fqma-roles", (data.roles || [data.role]).join(","));
    currentRole.value = data.role;
    return true;
  } catch (error) {
    roleActionError.value = error.response?.data?.error || "身份切换失败，请检查后端服务。";
    return false;
  }
}

async function openRolePage(role, path) {
  roleActionError.value = "";
  localStorage.setItem("fqma-about-step", "demo");
  if (!(await ensureRole(role))) return;
  await router.push(path);
}

async function startUserQuery(dataset, question, quickStartId) {
  roleActionError.value = "";
  localStorage.setItem("fqma-about-step", "demo");
  if (!(await ensureRole("user"))) return;
  localStorage.setItem("geneti-dataset", dataset);
  localStorage.setItem("fqma-quick-start-question", question);
  await router.push(`/user/query?quick_start=${quickStartId}`);
}

function handleKeydown(event) {
  if (figureViewer.open) {
    if (event.key === "Escape") closeFigure();
    return;
  }
  if (["INPUT", "TEXTAREA", "SELECT"].includes(event.target?.tagName)) return;
  if (["ArrowRight", "PageDown"].includes(event.key) || event.key === " ") {
    event.preventDefault();
    nextStep();
  }
  if (["ArrowLeft", "PageUp"].includes(event.key)) {
    event.preventDefault();
    previousStep();
  }
  if (event.key === "Escape" && presentationMode.value) togglePresentationMode();
}

function handleFullscreenChange() {
  if (!document.fullscreenElement) presentationMode.value = false;
}

onMounted(() => {
  if (!steps.some((step) => step.id === activeStep.value)) activeStep.value = "innovation";
  window.addEventListener("keydown", handleKeydown);
  document.addEventListener("fullscreenchange", handleFullscreenChange);
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", handleKeydown);
  document.removeEventListener("fullscreenchange", handleFullscreenChange);
});
</script>

<style scoped>
.demo-page {
  width: min(1520px, 100%);
  min-height: 100%;
  margin: 0 auto;
  padding: 8px 6px 30px;
  color: var(--text);
}

.demo-toolbar {
  position: sticky;
  top: 0;
  z-index: 20;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 18px;
  min-height: 66px;
  padding: 9px 12px;
  background: color-mix(in srgb, var(--surface-solid) 94%, transparent);
  border: 1px solid var(--line);
  border-radius: 17px;
  box-shadow: 0 10px 30px rgb(34 53 88 / 9%);
  backdrop-filter: blur(18px);
}

.demo-brand { display: flex; align-items: center; gap: 9px; }
.demo-brand img { width: 38px; height: 38px; }
.demo-brand div { display: grid; gap: 2px; }
.demo-brand strong { font-size: 13px; }
.demo-brand span { color: var(--muted); font-size: 9px; }

.demo-steps { display: flex; align-items: center; justify-content: center; gap: 4px; min-width: 0; }
.demo-steps button {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 34px;
  padding: 0 10px;
  color: var(--muted);
  font-size: 11px;
  font-weight: 800;
  white-space: nowrap;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 9px;
}
.demo-steps button span { color: var(--muted-2); font-size: 9px; }
.demo-steps button:hover { color: var(--text); background: var(--surface-soft); }
.demo-steps button.active { color: var(--dataset-accent); background: var(--dataset-accent-soft); border-color: color-mix(in srgb, var(--dataset-accent) 25%, var(--line)); }
.demo-steps button.active span, .demo-steps button.visited span { color: var(--dataset-accent); }

.demo-tools { display: flex; align-items: center; gap: 7px; }
.step-counter { min-width: 42px; color: var(--muted); font-size: 10px; font-weight: 800; text-align: center; }
.tool-button, .demo-footer button, .audit-button {
  min-height: 34px;
  padding: 0 12px;
  color: var(--dataset-accent);
  font-size: 11px;
  font-weight: 800;
  background: var(--surface-solid);
  border: 1px solid color-mix(in srgb, var(--dataset-accent) 25%, var(--line));
  border-radius: 9px;
}

.demo-stage { min-height: 650px; padding: 20px 4px 8px; }
.demo-slide { min-height: 620px; padding: 24px 28px 28px; overflow: hidden; background: var(--surface); border: 1px solid var(--line); border-radius: 24px; box-shadow: var(--shadow-soft); }
.slide-heading { max-width: 1120px; margin-bottom: 30px; }
.slide-heading.compact { margin-bottom: 18px; }
.slide-heading > p { margin: 0 0 8px; color: var(--dataset-accent); font-size: 11px; font-weight: 900; letter-spacing: .08em; }
.slide-heading h1 { margin: 0; color: var(--text); font-size: clamp(28px, 3vw, 43px); line-height: 1.25; letter-spacing: -.045em; }
.slide-heading > span { display: block; max-width: 1050px; margin-top: 12px; color: var(--muted); font-size: 14px; line-height: 1.75; }

.innovation-slide { background: linear-gradient(150deg, color-mix(in srgb, var(--dataset-accent) 3%, var(--surface-solid)), var(--surface-solid) 44%); }
.innovation-slide .slide-heading { max-width: 1280px; margin-bottom: 36px; }
.innovation-slide .slide-heading h1 { max-width: 1220px; }
.innovation-system-card {
  position: relative;
  display: grid;
  width: 100%;
  margin: 0 0 14px;
  padding: 20px 30px 22px;
  overflow: hidden;
  text-align: center;
  background: linear-gradient(100deg, #f0f6ff, #fff 54%, #f5fbff);
  border: 1px solid #cbdaf3;
  border-radius: 18px;
  box-shadow: 0 12px 28px rgb(43 67 108 / 7%);
}
.innovation-system-card::before {
  position: absolute;
  inset: 0 0 auto;
  height: 4px;
  content: "";
  background: #3d7dff;
}
.innovation-system-card h2 {
  margin: 0;
  color: var(--text);
  font-size: clamp(28px, 3vw, 43px);
  font-weight: 800;
  line-height: 1.25;
  letter-spacing: -.045em;
}
.innovation-positioning-card {
  position: relative;
  display: grid;
  width: 100%;
  margin: 0 0 22px;
  padding: 23px 30px 25px;
  overflow: hidden;
  text-align: center;
  background: linear-gradient(104deg, #f2f7ff 0%, #fbfdff 50%, #f2fbf8 100%);
  border: 1px solid #d5e1f3;
  border-radius: 18px;
  box-shadow: 0 12px 28px rgb(43 67 108 / 7%);
}
.innovation-positioning-card::before {
  position: absolute;
  inset: 0 0 auto;
  height: 4px;
  content: "";
  background: linear-gradient(90deg, #3d7dff 0%, #3d7dff 56%, #319895 100%);
}
.positioning-capability-line {
  display: block;
  font-size: clamp(22px, 1.75vw, 30px);
  font-weight: 900;
  line-height: 1.25;
  letter-spacing: -.025em;
  white-space: nowrap;
}
.positioning-shared { color: #3574dd; }
.positioning-information { color: #278c85; }
.innovation-section-heading { margin: 0 0 18px; }
.innovation-section-title { margin: 0; font-size: clamp(24px, 2.2vw, 32px); }
.innovation-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
.innovation-grid article { position: relative; display: grid; min-height: 200px; place-items: center; padding: 48px 26px 28px; overflow: hidden; border: 1px solid #dfe7f2; border-radius: 16px; background: rgb(255 255 255 / 94%); box-shadow: 0 10px 28px rgb(43 67 108 / 7%); }
.innovation-grid article::before { position: absolute; inset: 0 0 auto; height: 3px; content: ""; background: #3d7dff; }
.innovation-grid article.purple::before { background: #8a63a7; }
.innovation-grid article.teal::before { background: #319895; }
.innovation-number { position: absolute; top: 17px; left: 19px; color: #3d7dff; font-size: 18px; font-weight: 900; line-height: 1; }
.purple .innovation-number { color: #80559d; }
.teal .innovation-number { color: #287f7d; }
.innovation-copy { width: 100%; text-align: center; }
.innovation-copy h2 { margin: 0; color: #223451; font-size: clamp(22px, 1.8vw, 29px); line-height: 1.35; }
.innovation-copy p { margin: 18px auto 0; max-width: 360px; color: #5c6b82; font-size: clamp(17px, 1.3vw, 22px); font-weight: 700; line-height: 1.62; }

.presentation-figure { position: relative; margin: 0; overflow: hidden; background: #fff; border: 1px solid #dfe5ed; border-radius: 16px; cursor: zoom-in; }
.presentation-figure img { display: block; width: 100%; height: 100%; object-fit: contain; }
.presentation-figure figcaption { position: absolute; right: 10px; bottom: 10px; padding: 6px 9px; color: #4c5d75; font-size: 9px; font-weight: 800; background: rgb(255 255 255 / 88%); border: 1px solid #e2e7ef; border-radius: 7px; backdrop-filter: blur(8px); }
.figure-slide { display: grid; align-items: center; }
.architecture-figure { height: min(70vh, 720px); }

.workflow-slide { align-content: center; gap: 14px; }
.workflow-switch { display: inline-flex; justify-self: start; gap: 4px; padding: 4px; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 11px; }
.workflow-switch button { min-height: 32px; padding: 0 13px; color: var(--muted); font-size: 11px; font-weight: 800; background: transparent; border: 0; border-radius: 8px; }
.workflow-switch button.active { color: var(--dataset-accent); background: var(--surface-solid); box-shadow: 0 5px 12px rgb(44 70 113 / 10%); }
.workflow-figure { width: 100%; height: min(66vh, 700px); padding: 10px; }
.agent-pipeline { position: relative; display: flex; align-items: center; gap: 10px; min-height: 390px; padding: 42px 20px 58px; overflow-x: auto; background: linear-gradient(180deg, color-mix(in srgb, var(--dataset-accent) 6%, var(--surface-solid)), var(--surface-solid)); border: 1px solid var(--line); border-radius: 18px; }
.agent-pipeline article { display: grid; flex: 1 0 210px; min-width: 210px; min-height: 300px; align-content: start; padding: 20px; background: #f4f8ff; border: 1px solid #aec7f4; border-top: 5px solid #3d7dff; border-radius: 16px; box-shadow: 0 14px 28px rgb(61 125 255 / 8%); }
.agent-pipeline article.purple { background: #fcf8ff; border-color: #d0b9df; border-top-color: #8a63a7; }.agent-pipeline article.orange { background: #fff9ef; border-color: #efd09a; border-top-color: #d88d14; }.agent-pipeline article.green { background: #f2faf5; border-color: #b8d9c3; border-top-color: #3e9b64; }
.agent-number { display: grid; width: 38px; height: 38px; place-items: center; color: #fff; font-size: 11px; font-weight: 900; background: #3d7dff; border-radius: 11px; }
.purple .agent-number { background: #8a63a7; }.orange .agent-number { background: #d88d14; }.green .agent-number { background: #3e9b64; }
.agent-pipeline h2 { margin: 18px 0 10px; font-size: 16px; line-height: 1.45; }
.agent-pipeline p { margin: 0; color: #65738a; font-size: 11px; line-height: 1.75; }
.agent-pipeline article > small { margin-top: 20px; color: #42536d; font-size: 10px; font-weight: 800; }
.agent-handoff { display: grid; flex: 0 0 54px; align-content: center; justify-items: center; color: var(--dataset-accent); }
.agent-handoff span { font-size: 28px; }.agent-handoff small { color: var(--muted); font-size: 9px; line-height: 1.4; text-align: center; }
.repair-loop { position: absolute; left: 27%; bottom: 18px; width: 31%; padding: 7px 10px; color: #795192; font-size: 10px; font-weight: 800; text-align: center; border: 1px dashed #b58fc8; border-radius: 999px; background: #fcf7ff; }
.role-demo-grid { display: grid; grid-template-columns: 1.03fr .97fr; gap: 16px; }
.role-demo { padding: 22px; background: var(--surface-solid); border: 1px solid var(--line); border-top: 5px solid #8a63a7; border-radius: 18px; box-shadow: var(--shadow-soft); }
.user-demo { border-top-color: #3d7dff; }
.role-demo header > span { color: #8a63a7; font-size: 10px; font-weight: 900; }.user-demo header > span { color: #3d7dff; }
.role-demo h2 { margin: 8px 0; font-size: 20px; }.role-demo header p { color: var(--muted); font-size: 11px; line-height: 1.7; }
.demo-checklist { display: grid; gap: 8px; margin: 16px 0 0; padding: 0; list-style: none; }
.demo-checklist .paired-checkpoint { display: grid; gap: 8px; }
.demo-checklist button { display: flex; width: 100%; align-items: center; gap: 12px; padding: 10px 12px; text-align: left; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 11px; }
.demo-checklist button:hover { border-color: color-mix(in srgb, var(--dataset-accent) 40%, var(--line)); transform: translateX(3px); }
.demo-checklist button > b { display: grid; flex: 0 0 28px; width: 28px; height: 28px; place-items: center; color: #fff; font-size: 10px; background: #8a63a7; border-radius: 8px; }
.demo-checklist button > span { display: grid; gap: 3px; }.demo-checklist strong { font-size: 11px; }.demo-checklist small { color: var(--muted); font-size: 9px; line-height: 1.5; }
.query-demo-question { margin-top: 15px; padding: 13px; background: #f4f8ff; border: 1px solid #c8d8f6; border-radius: 12px; }.query-demo-question span { color: #3d7dff; font-size: 9px; font-weight: 900; }.query-demo-question p { margin: 6px 0 0; color: #42536d; font-size: 10px; line-height: 1.6; }
.user-demo-flow { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 7px; margin: 12px 0; padding: 0; list-style: none; }.user-demo-flow li { display: flex; align-items: center; gap: 7px; padding: 8px; background: var(--surface-soft); border-radius: 9px; }.user-demo-flow b { color: #3d7dff; font-size: 10px; }.user-demo-flow span { color: var(--muted); font-size: 9px; }
.start-query-button { width: 100%; min-height: 42px; color: #fff; font-size: 12px; font-weight: 900; background: linear-gradient(135deg, #3d7dff, #22b6d3); border: 0; border-radius: 11px; box-shadow: 0 12px 25px rgb(61 125 255 / 20%); }
.role-error { margin: 8px 0 0; color: #b42318; font-size: 10px; }

.demo-footer { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 4px 0; }.demo-footer > div { display: flex; gap: 7px; }.demo-footer > div span { width: 7px; height: 7px; background: var(--line); border-radius: 999px; }.demo-footer > div span.active { width: 24px; background: var(--dataset-accent); }.demo-footer button:disabled { opacity: .35; cursor: not-allowed; }

.figure-viewer { position: fixed; inset: 0; z-index: 1000; display: grid; grid-template-rows: auto minmax(0, 1fr); padding: 14px; color: #172033; background: rgb(12 18 29 / 88%); backdrop-filter: blur(12px); }
.figure-viewer > header { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 10px 14px; background: #fff; border-radius: 13px 13px 0 0; }.figure-viewer header > div:first-child { display: grid; gap: 3px; }.figure-viewer header strong { font-size: 13px; }.figure-viewer header span { color: #718097; font-size: 9px; }
.viewer-controls { display: flex; align-items: center; gap: 5px; }.viewer-controls button { min-height: 30px; padding: 0 10px; color: #315fbd; font-size: 10px; font-weight: 800; background: #f4f7fc; border: 1px solid #dbe3ef; border-radius: 7px; }.viewer-controls span { min-width: 44px; text-align: center; }
.viewer-canvas { overflow: auto; background: #fff; border-radius: 0 0 13px 13px; }.viewer-canvas img { display: block; min-width: 50%; max-width: none; height: auto; margin: 0 auto; transform-origin: top center; }

.demo-page.presenting { position: fixed; inset: 0; z-index: 900; width: 100%; max-width: none; padding: 12px 18px; overflow: auto; color: #172033; background: radial-gradient(circle at 50% -20%, #e8f1ff, transparent 38%), #f7f9fd; --text: #172033; --muted: #687386; --muted-2: #9aa5b8; --line: rgba(35, 50, 82, .11); --surface: rgba(255,255,255,.9); --surface-solid: #fff; --surface-soft: #f3f6fb; --dataset-accent: #3d7dff; --dataset-accent-soft: #eef5ff; --shadow-soft: 0 16px 42px rgb(47 69 105 / 10%); }
.presenting .demo-toolbar { position: sticky; max-width: 1800px; margin: 0 auto; }
.presenting .demo-stage { max-width: 1800px; min-height: calc(100vh - 130px); margin: 0 auto; padding-top: 12px; }
.presenting .demo-slide { min-height: calc(100vh - 158px); padding: clamp(24px, 3vw, 48px); }
.presenting .demo-footer { position: fixed; right: 28px; bottom: 18px; left: 28px; z-index: 25; pointer-events: none; }.presenting .demo-footer button { pointer-events: auto; }.presenting .demo-footer > div { opacity: .55; }
.presenting .architecture-figure { height: calc(100vh - 205px); }.presenting .workflow-figure { height: calc(100vh - 255px); }.presenting .agent-pipeline { min-height: calc(100vh - 330px); }

.slide-next-enter-active, .slide-next-leave-active, .slide-prev-enter-active, .slide-prev-leave-active { transition: opacity .2s ease, transform .24s ease; }.slide-next-enter-from { opacity: 0; transform: translateX(26px); }.slide-next-leave-to { opacity: 0; transform: translateX(-20px); }.slide-prev-enter-from { opacity: 0; transform: translateX(-26px); }.slide-prev-leave-to { opacity: 0; transform: translateX(20px); }
.modal-fade-enter-active, .modal-fade-leave-active { transition: opacity .18s ease; }.modal-fade-enter-from, .modal-fade-leave-to { opacity: 0; }

@media (max-width: 1260px) {
  .demo-toolbar { grid-template-columns: auto 1fr; }.demo-tools { justify-self: end; }.demo-steps { grid-column: 1 / -1; grid-row: 2; overflow-x: auto; justify-content: flex-start; }.demo-stage { padding-top: 12px; }
  .innovation-grid { gap: 10px; }.innovation-grid article { padding: 18px; }.agent-pipeline { padding-right: 12px; padding-left: 12px; }
}

@media (max-width: 980px) {
  .innovation-grid, .role-demo-grid { grid-template-columns: 1fr; }.innovation-grid article { min-height: 0; }.demo-slide { overflow: visible; }.workflow-figure { height: 480px; }
  .innovation-system-card { margin-bottom: 12px; padding: 18px 16px 19px; border-radius: 16px; }
  .innovation-system-card h2 { font-size: clamp(22px, 6.5vw, 30px); }
  .innovation-positioning-card { padding: 18px 16px 19px; border-radius: 16px; }
  .positioning-capability-line { font-size: clamp(19px, 5.7vw, 26px); white-space: normal; }
}

/* 答辩投屏优化：关键文案必须在远距离观看时仍然清晰。 */
.demo-toolbar { min-height: 82px; padding: 12px 16px; }
.demo-brand img { width: 46px; height: 46px; }
.demo-brand strong { font-size: 17px; }
.demo-brand span { font-size: 11px; }
.demo-steps button { min-height: 48px; padding: 0 18px; font-size: 15px; }
.demo-steps button span { font-size: 11px; }
.step-counter { min-width: 50px; font-size: 13px; }
.tool-button, .demo-footer button, .audit-button { min-height: 42px; padding: 0 16px; font-size: 13px; }
.demo-stage { min-height: 720px; }
.demo-slide { min-height: 690px; padding: 30px 34px 34px; overflow: visible; }
.slide-heading > p { font-size: 15px; }
.slide-heading h1 { font-size: clamp(34px, 3.4vw, 52px); }
.slide-heading > span { font-size: 17px; }
  .presenting .innovation-section-title { font-size: 27px; }
  .presenting .innovation-system-card { margin-bottom: 16px; padding: 26px 34px 28px; }
  .presenting .innovation-system-card h2 { font-size: clamp(34px, 3.4vw, 52px); }
  .presenting .innovation-positioning-card { margin-bottom: 30px; padding: 26px 34px 28px; }
  .presenting .positioning-capability-line { font-size: clamp(26px, 2vw, 34px); }
  .presenting .innovation-grid article { min-height: 240px; padding: 52px 28px 30px; }
  .presenting .innovation-number { top: 20px; left: 22px; font-size: 21px; }
  .presenting .innovation-copy h2 { font-size: clamp(27px, 2.2vw, 36px); }
  .presenting .innovation-copy p { font-size: clamp(21px, 1.6vw, 26px); }
.workflow-switch button { min-height: 42px; padding: 0 18px; font-size: 14px; }
.role-demo header > span { font-size: 14px; }
.role-demo h2 { font-size: 24px; }
.role-demo header p { font-size: 14px; }
.demo-checklist strong { font-size: 14px; }
.demo-checklist small { font-size: 12px; }
.query-demo-question span { font-size: 13px; }
.query-demo-question p { font-size: 13px; }
.rodi-question { margin-top: 12px; background: #effaf6; border-color: #a8dbc9; }
.rodi-question span { color: #148b6c; }
.start-query-button { min-height: 48px; font-size: 15px; }
.rodi-button { margin-top: 8px; background: linear-gradient(135deg, #169a75, #38b7a0); }

/* 普通管理页保持紧凑；上方的答辩大字规则仅在“全屏浏览”时保留。 */
@media (min-width: 981px) {
  .demo-page:not(.presenting) .demo-toolbar { min-height: 64px; padding: 9px 12px; }
  .demo-page:not(.presenting) .demo-brand img { width: 38px; height: 38px; }
  .demo-page:not(.presenting) .demo-brand strong { font-size: 14px; }
  .demo-page:not(.presenting) .demo-brand span { font-size: 9px; }
  .demo-page:not(.presenting) .demo-steps button { min-height: 36px; padding: 0 12px; font-size: 12px; }
  .demo-page:not(.presenting) .demo-steps button span { font-size: 9px; }
  .demo-page:not(.presenting) .step-counter { min-width: 42px; font-size: 11px; }
  .demo-page:not(.presenting) .tool-button,
  .demo-page:not(.presenting) .demo-footer button,
  .demo-page:not(.presenting) .audit-button { min-height: 34px; padding: 0 12px; font-size: 11px; }
  .demo-page:not(.presenting) .demo-stage { min-height: 650px; padding-top: 14px; }
  .demo-page:not(.presenting) .demo-slide { min-height: 620px; padding: 22px 26px 26px; }
  .demo-page:not(.presenting) .slide-heading { margin-bottom: 16px; }
  .demo-page:not(.presenting) .slide-heading > p { font-size: 12px; }
  .demo-page:not(.presenting) .slide-heading h1 { font-size: clamp(26px, 2.15vw, 33px); }
  .demo-page:not(.presenting) .slide-heading > span { font-size: 14px; }
  .demo-page:not(.presenting) .innovation-system-card { margin-bottom: 12px; padding: 16px 24px 18px; }
  .demo-page:not(.presenting) .innovation-system-card h2 { font-size: clamp(26px, 2.15vw, 33px); }
  .demo-page:not(.presenting) .innovation-positioning-card { margin-bottom: 20px; padding: 16px 24px 18px; }
  .demo-page:not(.presenting) .positioning-capability-line { font-size: clamp(20px, 1.5vw, 25px); }
  .demo-page:not(.presenting) .innovation-section-title { font-size: 20px; }
  .demo-page:not(.presenting) .innovation-grid article { min-height: 190px; padding: 46px 22px 24px; }
  .demo-page:not(.presenting) .innovation-copy h2 { font-size: clamp(20px, 1.65vw, 26px); }
  .demo-page:not(.presenting) .innovation-copy p { font-size: clamp(16px, 1.18vw, 20px); }
}

/* 宽屏答辩页让首张卡片使用完整内容宽度；字号与另外两张保持一致。 */
@media (min-width: 1261px) {
  .demo-page:not(.presenting) .innovation-grid article.blue .innovation-copy p {
    max-width: none;
    white-space: nowrap;
    letter-spacing: -.02em;
  }
}

</style>
