<template>
  <main class="login-page">
    <img
      class="login-page-emblem"
      src="/hzau-emblem.svg"
      alt="华中农业大学校徽"
    />
    <section class="login-shell">
      <section class="brand-panel">
        <div class="brand-mark">
          <img src="/fqma-mark.svg" alt="" />
        </div>
        <p class="eyebrow">{{ appConfig.APP_NAME_EN }}: {{ appConfig.APP_TITLE_EN }}</p>
        <h1 class="title-zh">{{ appConfig.APP_NAME_ZH }}</h1>
        <p class="brand-desc">{{ appConfig.APP_TITLE_ZH }}</p>
        <div class="feature-list">
          <span>本体驱动</span><span>多智能体协同</span><span>多源异构数据联合查询</span>
        </div>
      </section>

      <section class="auth-card">
        <div class="card-heading">
          <h3>{{ activeTab === "login" ? "登录系统" : "创建账户" }}</h3>
          <span>{{
            activeTab === "login"
              ? "请使用您的账户继续访问系统"
              : "注册后将以普通用户身份使用查询功能"
          }}</span>
        </div>

        <div class="tabs" :class="{ single: !registrationEnabled }" role="tablist">
          <button
            :class="{ active: activeTab === 'login' }"
            type="button"
            @click="switchTab('login')"
          >
            登录
          </button>
          <button
            v-if="registrationEnabled"
            :class="{ active: activeTab === 'register' }"
            type="button"
            @click="switchTab('register')"
          >
            注册
          </button>
        </div>

        <form @submit.prevent="submitForm">
          <fieldset v-if="activeTab === 'login'" class="role-selection">
            <legend>选择登录身份</legend>
            <div class="role-options">
              <button
                v-for="option in roleOptions"
                :key="option.value"
                type="button"
                class="role-option"
                :class="{ active: selectedRole === option.value }"
                :aria-pressed="selectedRole === option.value"
                @click="selectedRole = option.value"
              >
                <strong>{{ option.label }}</strong>
                <small>{{ option.description }}</small>
              </button>
            </div>
          </fieldset>

          <label for="username">用户名</label>
          <div class="input-wrap">
            <span>◉</span
            ><input
              id="username"
              v-model.trim="form.username"
              autocomplete="username"
              maxlength="50"
              placeholder="请输入用户名"
            />
          </div>
          <label for="password">密码</label>
          <div class="input-wrap">
            <span>⌁</span
            ><input
              id="password"
              v-model="form.password"
              :type="showPassword ? 'text' : 'password'"
              autocomplete="current-password"
              placeholder="请输入密码"
            /><button
              class="password-toggle"
              type="button"
              @click="showPassword = !showPassword"
            >
              {{ showPassword ? "隐藏" : "显示" }}
            </button>
          </div>

          <p v-if="errorMessage" class="form-message error">
            {{ errorMessage }}
          </p>
          <p v-else-if="successMessage" class="form-message success">
            {{ successMessage }}
          </p>

          <button class="submit-button" type="submit" :disabled="loading">
            {{
              loading
                ? "处理中…"
                : activeTab === "login"
                  ? `以${selectedRole === "admin" ? "管理员" : "普通用户"}身份登录`
                  : "注册普通用户账户"
            }}
            <span>→</span>
          </button>
        </form>

        <div class="demo-note">
          <strong>账户说明</strong>
          <p v-if="registrationEnabled">可自助注册普通用户；管理员请使用已分配账户。</p>
          <p v-else>请使用已分配的管理员或普通用户账户登录。</p>
        </div>
      </section>
    </section>
  </main>
</template>

<script setup>
import { onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import axios from "axios";
import appConfig from "../config.js";

defineOptions({ name: "LoginView" });

// router 用于登录成功后跳转到管理员页或普通用户查询页。
const router = useRouter();

// ref 是“会变化的数据”；修改 .value 后，Vue 会自动刷新使用它的页面部分。
const activeTab = ref("login");
const loading = ref(false);
const showPassword = ref(false);
const errorMessage = ref("");
const successMessage = ref("");
// 注册开关默认关闭；只有后端公开配置明确返回 true 才显示注册入口。
const registrationEnabled = ref(false);
const selectedRole = ref("user");
const roleOptions = [
  { value: "user", label: "普通用户", description: "进入联邦智能查询工作台" },
  { value: "admin", label: "管理员", description: "进入本体、数据源与映射管理台" },
];
const AUTH_REQUEST_TIMEOUT_MS = 15000;
// reactive 适合表单对象；v-model 会直接修改 form.username / form.password。
const form = reactive({ username: "", password: "" });

function switchTab(tab) {
  // 登录/注册共用一个表单，切换时清空上一次的提示信息。
  if (tab === "register" && !registrationEnabled.value) return;
  activeTab.value = tab;
  errorMessage.value = "";
  successMessage.value = "";
}

async function submitForm() {
  // 1. 前端先做基础校验，减少无效请求。
  errorMessage.value = "";
  successMessage.value = "";
  if (activeTab.value === "register" && !registrationEnabled.value) {
    activeTab.value = "login";
    errorMessage.value = "当前未开放自助注册，请使用已分配账户登录。";
    return;
  }
  if (!form.username || !form.password) {
    errorMessage.value = "请输入用户名和密码。";
    return;
  }
  if (activeTab.value === "register" && form.password.length < 6) {
    errorMessage.value = "注册密码至少需要 6 个字符。";
    return;
  }

  // 2. 请求期间禁用提交按钮，避免用户连续点击造成重复请求。
  loading.value = true;
  try {
    if (activeTab.value === "register") {
      // 注册：前端把 form 作为 JSON 发送到 Flask 的 POST /api/register。
      const { data } = await axios.post(
        `${appConfig.API_BASE_URL}/register`,
        form,
        { timeout: AUTH_REQUEST_TIMEOUT_MS },
      );
      successMessage.value = data.message || "注册成功，请登录。";
      activeTab.value = "login";
      form.password = "";
      return;
    }

    // 登录身份会交给后端校验；管理员令牌和普通用户令牌彼此隔离。
    const { data } = await axios.post(
      `${appConfig.API_BASE_URL}/login`,
      {
        ...form,
        requested_role: selectedRole.value,
      },
      { timeout: AUTH_REQUEST_TIMEOUT_MS },
    );

    // 3. 同一浏览器可能先后登录不同账号。查询历史必须按用户隔离，
    // 不能让后一个账号看到前一个账号的问题和执行轨迹。
    const historyOwner = localStorage.getItem("geneti-history-owner");
    if (historyOwner !== data.username) {
      [
        "geneti-session-id",
        "geneti-history-cache",
        "geneti-deleted-queries",
      ].forEach((key) => localStorage.removeItem(key));
    }
    localStorage.setItem("geneti-history-owner", data.username);

    // 4. 浏览器本地保存登录状态，刷新页面后仍可读取。
    localStorage.setItem("fqma-token", data.token);
    localStorage.setItem("fqma-username", data.username);
    localStorage.setItem("fqma-role", data.role);
    // 保留账号拥有的全部身份，用于工作台中决定是否展示双向切换按钮。
    localStorage.setItem("fqma-roles", (data.roles || [data.role]).join(","));
    // 5. 管理员只进入管理端，普通用户只进入查询工作台。
    router.replace(data.role === "admin" ? "/admin/dashboard" : "/user/query");
  } catch (error) {
    // Axios 把后端的 4xx/5xx 响应放在 error.response 中。
    errorMessage.value = error.response?.data?.error ||
      (error.code === "ECONNABORTED"
        ? "连接超时，请检查 VPN/网络后重试。"
        : "操作失败，请稍后重试。");
  } finally {
    // 无论成功还是失败，都恢复页面可操作状态。
    loading.value = false;
  }
}

async function loadAuthConfig() {
  try {
    const { data } = await axios.get(`${appConfig.API_BASE_URL}/auth-config`, {
      timeout: 10000,
    });
    registrationEnabled.value = data?.registration_enabled === true;
  } catch (error) {
    // 公开配置不可用时必须失败关闭，不能把注册入口意外暴露到演示站。
    registrationEnabled.value = false;
    console.warn("未能读取注册开关，已默认关闭自助注册。", error);
  }
  if (!registrationEnabled.value && activeTab.value === "register") {
    activeTab.value = "login";
  }
}

onMounted(loadAuthConfig);
</script>

<style scoped>
.login-page {
  position: fixed;
  inset: 0;
  z-index: 10;
  width: 100vw;
  min-height: 100vh;
  min-height: 100dvh;
  overflow-y: auto;
  display: grid;
  place-items: center;
  padding: 32px;
  color: #26324d;
  background:
    radial-gradient(
      circle at 15% 18%,
      rgba(105, 139, 255, 0.26),
      transparent 28%
    ),
    radial-gradient(
      circle at 86% 78%,
      rgba(94, 214, 183, 0.2),
      transparent 31%
    ),
    linear-gradient(135deg, #edf3ff, #f7faff 52%, #edf9f5);
}
.login-page-emblem {
  position: absolute;
  top: 22px;
  right: 30px;
  z-index: 1;
  width: 86px;
  height: 86px;
  object-fit: contain;
  pointer-events: none;
  filter: drop-shadow(0 8px 16px rgba(30, 47, 79, 0.16));
}
.login-shell {
  width: min(1030px, 100%);
  min-height: 600px;
  display: grid;
  grid-template-columns: 1.15fr 0.85fr;
  overflow: hidden;
  border: 1px solid rgba(137, 157, 204, 0.24);
  border-radius: 28px;
  background: rgba(255, 255, 255, 0.75);
  box-shadow: 0 28px 80px rgba(50, 74, 140, 0.18);
  backdrop-filter: blur(16px);
}
.brand-panel {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 66px;
  overflow: hidden;
  background: linear-gradient(145deg, #24396f, #345ca8 62%, #3e82bb);
  color: #fff;
}
.brand-panel::after {
  content: "";
  position: absolute;
  width: 430px;
  height: 430px;
  right: -190px;
  bottom: -215px;
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 50%;
  box-shadow:
    0 0 0 44px rgba(255, 255, 255, 0.05),
    0 0 0 102px rgba(255, 255, 255, 0.035);
}
.brand-mark {
  width: 62px;
  height: 62px;
  margin-bottom: 34px;
}
.brand-mark img {
  display: block;
  width: 100%;
  height: 100%;
  filter: drop-shadow(0 14px 20px rgba(6, 28, 81, 0.3));
}
.eyebrow {
  margin: 0 0 16px;
  color: #a9c8ff;
  font-size: 11px;
  font-weight: 800;
  line-height: 1.45;
  letter-spacing: 0.16em;
}
.title-zh {
  max-width: 640px;
  margin: 0;
  font-size: clamp(44px, 4.4vw, 62px);
  font-weight: 900;
  line-height: 1.12;
  letter-spacing: 0.02em;
}
.brand-desc {
  max-width: 540px;
  margin: 24px 0 0;
  color: #e5efff;
  font-size: clamp(19px, 1.65vw, 24px);
  font-weight: 750;
  line-height: 1.65;
  letter-spacing: 0.01em;
}
.feature-list {
  display: flex;
  flex-wrap: wrap;
  gap: 9px;
  margin-top: 30px;
}
.feature-list span {
  padding: 7px 11px;
  border: 1px solid rgba(255, 255, 255, 0.2);
  border-radius: 99px;
  background: rgba(255, 255, 255, 0.1);
  color: #e7f2ff;
  font-size: 12px;
}
.auth-card {
  align-self: center;
  padding: 46px 44px;
}
.card-heading p {
  margin: 0;
  color: #6a85c8;
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.13em;
}
.card-heading h3 {
  margin: 11px 0 8px;
  color: #1b2b4b;
  font-size: 29px;
}
.card-heading span {
  color: #748197;
  font-size: 13px;
}
.tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  margin: 32px 0 28px;
  border-bottom: 1px solid #e4eaf5;
}
.tabs.single {
  grid-template-columns: 1fr;
}
.tabs button {
  padding: 0 0 12px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: #8792a5;
  font-weight: 700;
  cursor: pointer;
}
.tabs button.active {
  border-color: #477cf3;
  color: #315fbf;
}
form {
  display: grid;
  gap: 9px;
}
.role-selection {
  min-width: 0;
  margin: 2px 0 6px;
  padding: 0;
  border: 0;
}
.role-selection legend {
  padding: 0;
  color: #526077;
  font-size: 13px;
  font-weight: 700;
}
.role-options {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 9px;
  margin-top: 8px;
}
.role-option {
  min-height: 72px;
  padding: 10px 11px;
  text-align: left;
  color: #526077;
  background: #fafeff;
  border: 1px solid #dbe3f0;
  border-radius: 12px;
  cursor: pointer;
  transition: 0.18s ease;
}
.role-option strong,
.role-option small {
  display: block;
}
.role-option strong {
  color: #26324d;
  font-size: 13px;
}
.role-option small {
  margin-top: 5px;
  color: #78869c;
  font-size: 11px;
  line-height: 1.45;
}
.role-option:hover {
  border-color: #8eaff2;
}
.role-option.active {
  background: #edf4ff;
  border-color: #477cf3;
  box-shadow: 0 0 0 3px rgba(71, 124, 243, 0.11);
}
.role-option.active strong {
  color: #315fbf;
}
label {
  margin-top: 5px;
  color: #526077;
  font-size: 13px;
  font-weight: 700;
}
.input-wrap {
  display: flex;
  align-items: center;
  height: 48px;
  padding: 0 13px;
  border: 1px solid #dbe3f0;
  border-radius: 12px;
  background: #fafeff;
  transition: 0.2s;
}
.input-wrap:focus-within {
  border-color: #5788f4;
  box-shadow: 0 0 0 3px rgba(87, 136, 244, 0.12);
}
.input-wrap > span {
  margin-right: 9px;
  color: #7192d6;
}
.input-wrap input {
  min-width: 0;
  flex: 1;
  border: 0;
  outline: 0;
  background: transparent;
  color: #26324d;
  font: inherit;
}
.password-toggle {
  border: 0;
  background: transparent;
  color: #5276c8;
  font-size: 12px;
  cursor: pointer;
}
.form-message {
  min-height: 19px;
  margin: 3px 0;
  font-size: 12px;
}
.error {
  color: #c75362;
}
.success {
  color: #26976f;
}
.submit-button {
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: 49px;
  margin-top: 8px;
  padding: 0 18px;
  border: 0;
  border-radius: 12px;
  background: linear-gradient(100deg, #386ce2, #4b8cf0);
  color: #fff;
  font-weight: 700;
  box-shadow: 0 10px 20px rgba(59, 111, 226, 0.24);
  cursor: pointer;
}
.submit-button:disabled {
  opacity: 0.65;
  cursor: wait;
}
.submit-button span {
  font-size: 22px;
}
.demo-note {
  margin-top: 28px;
  padding: 13px 15px;
  border-radius: 12px;
  background: #f2f6ff;
  color: #6f7f99;
  font-size: 12px;
  line-height: 1.65;
}
.demo-note strong {
  color: #516890;
}
.demo-note p {
  margin: 1px 0;
}
@media (max-width: 780px) {
  .login-page-emblem {
    top: 16px;
    right: 18px;
    width: 58px;
    height: 58px;
  }

  .login-page {
    padding: 20px;
  }
  .login-shell {
    grid-template-columns: 1fr;
  }
  .brand-panel {
    min-height: 290px;
    padding: 38px;
  }
  .title-zh {
    font-size: 38px;
  }
  .brand-desc {
    margin-top: 16px;
    font-size: 16px;
    line-height: 1.55;
  }
  .auth-card {
    padding: 36px 30px;
  }
}
</style>
