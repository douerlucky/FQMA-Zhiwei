<template>
  <section class="architecture-card" aria-labelledby="architecture-title">
    <header class="architecture-header">
      <div>
        <h2 id="architecture-title">FQMA 系统总体架构</h2>
        <p>展示管理员 Offline 知识构建与普通用户 Online 联邦查询的完整链路。</p>
      </div>
      <div class="diagram-controls" aria-label="架构图缩放控制">
        <button type="button" :disabled="zoom <= minZoom" aria-label="缩小架构图" @click="zoomOut">−</button>
        <span>{{ zoom }}%</span>
        <button type="button" :disabled="zoom >= maxZoom" aria-label="放大架构图" @click="zoomIn">＋</button>
        <button type="button" class="fit-button" @click="fitWidth">适合宽度</button>
        <button type="button" class="fit-button" @click="isExpanded = true">全屏查看</button>
      </div>
    </header>

    <figure class="diagram-figure" title="点击全屏查看" @dblclick="isExpanded = true">
      <div class="diagram-canvas" :style="{ width: `${zoom}%` }">
        <img
          src="/diagrams/fqma-system-architecture-final2.png?v=20260811-final2"
          alt="FQMA 系统总体架构图"
        />
      </div>
    </figure>

    <div v-if="isExpanded" class="diagram-lightbox" role="dialog" aria-modal="true" aria-label="FQMA 系统总体架构大图" @click.self="isExpanded = false">
      <header>
        <div><strong>FQMA 系统总体架构</strong><span>系统分层架构与技术组件</span></div>
        <button type="button" @click="isExpanded = false">关闭</button>
      </header>
      <div><img src="/diagrams/fqma-system-architecture-final2.png?v=20260811-final2" alt="FQMA 系统总体架构图" /></div>
    </div>
  </section>
</template>

<script setup>
import { ref } from "vue";

const minZoom = 50;
const maxZoom = 140;
const zoomStep = 10;
// 管理首页默认紧凑展示，需要查看细节时再进入全屏。
const zoom = ref(72);
const isExpanded = ref(false);

const zoomOut = () => {
  zoom.value = Math.max(minZoom, zoom.value - zoomStep);
};
const zoomIn = () => {
  zoom.value = Math.min(maxZoom, zoom.value + zoomStep);
};
const fitWidth = () => {
  zoom.value = 100;
};
</script>

<style scoped>
.architecture-card {
  max-width: 1680px;
  margin-top: 28px;
  padding: 28px;
  overflow: hidden;
  background: #fff;
  border: 1px solid #e1e6ef;
  border-radius: 24px;
  box-shadow: 0 14px 38px rgb(35 54 87 / 7%);
}

.architecture-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  margin-bottom: 22px;
}

.architecture-header p {
  margin: 7px 0 0;
  color: #6d7a8f;
  font-size: 12px;
  line-height: 1.6;
}

h2 {
  margin: 0;
  color: #17243a;
  font-size: 24px;
  line-height: 1.3;
}

.diagram-figure {
  margin: 0;
  overflow: auto;
  border: 1px solid #e5e9f0;
  border-radius: 18px;
  background: #fbfcfe;
}

.diagram-canvas {
  min-width: min(720px, 100%);
  margin: 0 auto;
  transition: width 0.24s ease;
}

.diagram-canvas img {
  display: block;
  width: 100%;
  height: auto;
}

.diagram-lightbox {
  position: fixed;
  inset: 0;
  z-index: 1200;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  padding: 14px;
  background: rgb(13 19 30 / 90%);
  backdrop-filter: blur(12px);
}

.diagram-lightbox > header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 11px 14px;
  background: #fff;
  border-radius: 14px 14px 0 0;
}

.diagram-lightbox header > div {
  display: grid;
  gap: 3px;
}

.diagram-lightbox header strong { color: #17243a; font-size: 14px; }
.diagram-lightbox header span { color: #6d7a8f; font-size: 10px; }
.diagram-lightbox header button { min-height: 32px; padding: 0 12px; color: #315fbd; font-weight: 800; background: #f2f6fd; border: 1px solid #dce5f2; border-radius: 8px; }
.diagram-lightbox > div:last-child { display: grid; overflow: auto; place-items: center; background: #fff; border-radius: 0 0 14px 14px; }
.diagram-lightbox img { display: block; width: 100%; height: 100%; object-fit: contain; }

.diagram-controls {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
  padding: 5px;
  background: #f4f7fc;
  border: 1px solid #dfe6f2;
  border-radius: 10px;
}

.diagram-controls button {
  min-width: 30px;
  height: 30px;
  padding: 0 9px;
  color: #315fbd;
  font: inherit;
  font-size: 14px;
  font-weight: 800;
  background: #fff;
  border: 1px solid #d7e0ef;
  border-radius: 7px;
  cursor: pointer;
}

.diagram-controls button:disabled {
  cursor: not-allowed;
  opacity: 0.42;
}

.diagram-controls span {
  min-width: 43px;
  color: #53647d;
  text-align: center;
  font-size: 11px;
  font-weight: 800;
}

.diagram-controls .fit-button {
  min-width: 70px;
  font-size: 11px;
}

@media (max-width: 900px) {
  .architecture-card {
    padding: 20px;
    border-radius: 18px;
  }

  .architecture-header {
    flex-direction: column;
  }

  h2 {
    font-size: 21px;
  }
}
</style>
