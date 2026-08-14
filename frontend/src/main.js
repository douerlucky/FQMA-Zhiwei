import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { io } from 'socket.io-client'
import axios from 'axios'

import App from './App.vue'
import appConfig from './config'
import router from './router'
import { getQueryRuntimeGuard } from './utils/queryRuntimeGuard.js'

// 浏览器标签也复用产品名称配置，避免登录页、应用内标题和标签页出现不同表述。
document.title = `${appConfig.APP_NAME_ZH} | ${appConfig.APP_TITLE_ZH} | ${appConfig.APP_NAME_EN}: ${appConfig.APP_TITLE_EN}`

// 开发时经 Vite 代理到本机 Python；正式部署时使用当前页面的同源通道。
const socketBaseUrl = appConfig.SOCKET_BASE_URL || window.location.origin
const queryRuntimeGuard = getQueryRuntimeGuard(window.location, {
  deploymentMode: appConfig.DEPLOYMENT_MODE,
  localWorkspaceUrl: appConfig.LOCAL_QUERY_WORKSPACE_URL,
  apiBaseUrl: appConfig.API_BASE_URL,
  socketBaseUrl,
})

// local 模式只连本机；server 模式只连当前正式页面的同源通道。
const socket = queryRuntimeGuard.allowed
  ? io(socketBaseUrl, {
      transports: queryRuntimeGuard.isServerMode
        ? ['polling']
        : ['websocket', 'polling'],
      upgrade: !queryRuntimeGuard.isServerMode,
      withCredentials: false,
    })
  : null

const app = createApp(App)

function clearLoginState() {
  localStorage.removeItem('fqma-token')
  localStorage.removeItem('fqma-role')
  localStorage.removeItem('fqma-roles')
  localStorage.removeItem('fqma-username')
}

// 任何受保护接口返回 401，说明 token 无效：立即回到登录页，不能停留在管理页面。
axios.interceptors.response.use(
  (response) => response,
  (error) => {
    if (error.response?.status === 401) {
      clearLoginState()
      if (router.currentRoute.value.path !== '/login') router.replace('/login')
    }
    return Promise.reject(error)
  }
)

// 查询与管理接口统一携带当前会话令牌；后端据此隔离管理员工作台和用户查询台。
axios.interceptors.request.use((requestConfig) => {
  const token = localStorage.getItem('fqma-token')
  if (token && String(requestConfig.url || '').includes('/api/')) {
    requestConfig.headers = requestConfig.headers || {}
    if (!requestConfig.headers.Authorization) {
      requestConfig.headers.Authorization = `Bearer ${token}`
    }
  }
  return requestConfig
})

// 每次页面加载时拿一次健康信息，确认后端可用；不再因 instance_id 变化而
// 清除登录状态 —— 401 拦截器会处理 token 真正失效的情况。
async function checkBackendHealth() {
  if (!queryRuntimeGuard.allowed) return
  try {
    await axios.get(`${appConfig.API_BASE_URL}/health`)
  } catch {
    // 后端尚未启动时不阻断页面，真正请求接口时会显示对应错误。
  }
}

app.config.globalProperties.$socket = socket;
app.use(createPinia())
app.use(router)

app.mount('#app')
checkBackendHealth()
