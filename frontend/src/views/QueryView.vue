<template>
  <section class="page-view">
    <p class="eyebrow">{{ appConfig.APP_NAME_EN }}: {{ appConfig.APP_TITLE_EN }}</p>
    <h1>{{ appConfig.APP_NAME_ZH }} | {{ appConfig.APP_TITLE_ZH }}</h1>
    <p>现有聊天查询界面将在下一步迁移到这里。</p>
  </section>
</template>

<script setup>
import appConfig from '../config.js'
</script>

<style scoped>
.page-view {
  padding: 32px;
}
.eyebrow {
  color: #3d7dff;
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0.1em;
  text-transform: uppercase;
}
h1 {
  margin: 8px 0;
}
</style>
