<template>
  <section class="vowl-viewer">
    <header class="viewer-head">
      <div>
        <strong>本体知识图谱</strong>
        <small>WebVOWL · 拖拽节点、滚轮缩放，可查看类与属性关系</small>
      </div>
      <button type="button" class="fit-button" :disabled="loading" @click="loadOntologyGraph">
        {{ loading ? "加载中…" : "↻ 刷新图谱" }}
      </button>
    </header>
    <p v-if="error" class="viewer-error">{{ error }}</p>
    <iframe
      ref="frame"
      class="vowl-frame"
      src="/webvowl/index.html"
      title="WebVOWL 本体可视化"
      @load="handleFrameLoad"
    ></iframe>
  </section>
</template>

<script setup>
import { onBeforeUnmount, ref, watch } from "vue";
import axios from "axios";
import appConfig from "../../config.js";

const props = defineProps({
  ontologyId: { type: String, required: true },
});

const frame = ref(null);
const frameReady = ref(false);
const loading = ref(false);
const error = ref("");
let pendingOntology = null;

const headers = () => ({
  Authorization: `Bearer ${localStorage.getItem("fqma-token") || ""}`,
});

function sendToWebVowl(ontology) {
  // iframe 未加载完时先缓存，等 WebVOWL 初始化完毕后再发送。
  if (!frameReady.value || !frame.value?.contentWindow) {
    pendingOntology = ontology;
    return;
  }
  frame.value.contentWindow.postMessage(
    { type: "fqma-vowl", ontology },
    window.location.origin,
  );
}

async function loadOntologyGraph() {
  if (!props.ontologyId) return;
  loading.value = true;
  error.value = "";
  try {
    // 后端把 RDF/XML 或 Turtle 转为 WebVOWL 的兼容 JSON，前端不需要理解 RDF 细节。
    const { data } = await axios.get(
      `${appConfig.API_BASE_URL}/admin/ontologies/${encodeURIComponent(props.ontologyId)}/vowl`,
      { headers: headers() },
    );
    sendToWebVowl(data);
  } catch (requestError) {
    error.value = requestError.response?.data?.error || "无法加载本体图谱。";
  } finally {
    loading.value = false;
  }
}

function handleFrameLoad() {
  // iframe 的 load 不代表 WebVOWL 自己的监听器已经注册；等待 ready 回执。
  frameReady.value = false;
}

function handleMessage(event) {
  // 仅接受同源 WebVOWL iframe 的回执，避免其它页面伪造消息。
  if (event.origin !== window.location.origin) return;
  if (event.data?.type === "fqma-vowl-ready") {
    frameReady.value = true;
    if (pendingOntology) {
      sendToWebVowl(pendingOntology);
      pendingOntology = null;
    } else {
      loadOntologyGraph();
    }
  }
  if (event.data?.type === "fqma-vowl-loaded") {
    error.value = "";
  }
}

watch(
  () => props.ontologyId,
  () => loadOntologyGraph(),
);

window.addEventListener("message", handleMessage);
onBeforeUnmount(() => window.removeEventListener("message", handleMessage));
</script>

<style scoped>
.vowl-viewer { display: flex; min-height: 500px; flex: 1; flex-direction: column; background: #fff; }
.viewer-head { display: flex; align-items: center; justify-content: space-between; gap: 14px; padding: 13px 20px; border-bottom: 1px solid var(--line); }
.viewer-head strong { display: block; color: var(--text); font-size: 14px; }
.viewer-head small { color: var(--muted); font-size: 12px; }
.fit-button { height: 31px; padding: 0 10px; border: 1px solid #b9c9e8; border-radius: 7px; background: #fff; color: #416bc2; font-size: 12px; font-weight: 700; cursor: pointer; }
.fit-button:disabled { opacity: .55; cursor: not-allowed; }
.viewer-error { margin: 9px 20px 0; color: #bd4c59; font-size: 13px; }
.vowl-frame { flex: 1; width: 100%; min-height: 500px; border: 0; background: #fff; }
</style>
