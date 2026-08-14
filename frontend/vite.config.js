import { fileURLToPath, URL } from 'node:url'
import process from 'node:process'

import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import {
  requireDeploymentMode,
  requireLoopbackServiceUrl,
} from './src/utils/queryRuntimeGuard.js'

// auto（默认）按浏览器地址自动选择 local/server；显式模式可覆盖。无论
// 哪种模式，Vite 都只代理到同机 Python，浏览器侧另行校验本机或同源边界。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const deploymentMode = requireDeploymentMode(
    process.env.FQMA_DEPLOYMENT_MODE ||
      process.env.VITE_FQMA_DEPLOYMENT_MODE ||
      env.FQMA_DEPLOYMENT_MODE ||
      env.VITE_FQMA_DEPLOYMENT_MODE,
  )
  const backendTarget = requireLoopbackServiceUrl(
    process.env.FQMA_FRONTEND_BACKEND_URL ||
      env.FQMA_FRONTEND_BACKEND_URL ||
      'http://127.0.0.1:9098',
    'FQMA_FRONTEND_BACKEND_URL',
  )
  const socketTarget = requireLoopbackServiceUrl(
    process.env.FQMA_FRONTEND_SOCKET_URL ||
      env.FQMA_FRONTEND_SOCKET_URL ||
      backendTarget,
    'FQMA_FRONTEND_SOCKET_URL',
  )
  const frontendHost =
    process.env.FQMA_FRONTEND_HOST ||
    env.FQMA_FRONTEND_HOST ||
    (deploymentMode === 'local' ? '127.0.0.1' : '0.0.0.0')
  const allowedHostsValue = String(
    process.env.FQMA_FRONTEND_ALLOWED_HOSTS ||
      env.FQMA_FRONTEND_ALLOWED_HOSTS ||
      '',
  ).trim()
  const configuredAllowedHosts = allowedHostsValue
    ? allowedHostsValue
        .split(',')
        .map((host) => host.trim().toLowerCase())
        .filter(Boolean)
    : []
  if (configuredAllowedHosts.some((host) => /[*/:\s]/.test(host))) {
    throw new Error(
      'FQMA_FRONTEND_ALLOWED_HOSTS 只能填写逗号分隔的精确主机名，禁止通配符、协议与端口',
    )
  }
  // 正式部署的域名由 Nginx/DNS 决定，运行时代码不维护项目专用白名单。
  // 如需收紧临时 Vite 服务，可显式设置 FQMA_FRONTEND_ALLOWED_HOSTS；
  // 生产推荐直接由 Nginx 托管 dist，不经过 Vite dev server。
  const allowedHosts = configuredAllowedHosts.length
    ? configuredAllowedHosts
    : deploymentMode === 'local'
      ? []
      : true
  const serviceProxy = {
    '/api': {
      target: backendTarget,
      changeOrigin: true,
      // 联邦查询由多个 Agent 串联执行，不能沿用开发代理的短超时。
      timeout: 600_000,
      proxyTimeout: 600_000,
    },
    '/socket.io': {
      target: socketTarget,
      ws: true,
      changeOrigin: true,
      timeout: 600_000,
      proxyTimeout: 600_000,
    },
  }

  return {
    plugins: [vue()],
    // 将部署模式显式写入浏览器包；未设置时为 auto。
    define: {
      'import.meta.env.VITE_FQMA_DEPLOYMENT_MODE': JSON.stringify(deploymentMode),
    },
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    server: {
      host: frontendHost,
      allowedHosts,
      port: 9097,
      strictPort: true,
      // 这里只约束 Agent/Python。远程 MySQL、PostgreSQL、Neo4j 与 Ontop
      // 由 Python 后端连接，不经过 Vite，也不会被此守卫阻断。
      proxy: serviceProxy,
    },
    // 公网演示由构建后的 dist 提供。preview 仍保留同源代理，因此无需
    // 改动浏览器端 API/Socket 地址，也不会暴露 /src 与 HMR 开发通道。
    preview: {
      host: frontendHost,
      allowedHosts,
      port: 9097,
      strictPort: true,
      proxy: serviceProxy,
    },
  }
})
