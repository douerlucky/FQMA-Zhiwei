import { createRouter, createWebHistory } from 'vue-router'

import LoginView from '../views/Login.vue'
import UserQueryView from '../views/user/QueryView.vue'
import AdminDashboardView from '../views/admin/DashboardView.vue'
import AdminDataView from '../views/admin/DataManagementView.vue'
import AdminImportView from '../views/admin/ImportView.vue'
import AdminOntologyView from '../views/admin/OntologyView.vue'
import AdminMappingView from '../views/admin/MappingView.vue'
import AdminRulesView from '../views/admin/RulesView.vue'
import AdminAgentsView from '../views/admin/AgentsView.vue'
import AdminLogsView from '../views/admin/LogsView.vue'
import GmqaBrowserView from '../views/GmqaBrowser.vue'
import AboutView from '../views/AboutView.vue'

const homeForRole = () => (localStorage.getItem('fqma-role') === 'admin' ? '/admin/dashboard' : '/user/query')

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/', redirect: homeForRole },
    { path: '/login', name: 'login', component: LoginView, meta: { public: true } },
    {
      path: '/about',
      name: 'about',
      component: AboutView,
      meta: { requiresAuth: true, roles: ['admin', 'user'] }
    },
    {
      path: '/user/query',
      name: 'user-query',
      component: UserQueryView,
      meta: { requiresAuth: true, roles: ['user'], queryWorkspace: true }
    },
    {
      path: '/admin/dashboard',
      name: 'admin-dashboard',
      component: AdminDashboardView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/import',
      name: 'admin-import',
      component: AdminImportView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/data',
      name: 'admin-data',
      component: AdminDataView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/ontology',
      name: 'admin-ontology',
      component: AdminOntologyView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/mappings',
      name: 'admin-mappings',
      component: AdminMappingView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/rules',
      name: 'admin-rules',
      component: AdminRulesView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/agents',
      name: 'admin-agents',
      component: AdminAgentsView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/logs',
      name: 'admin-logs',
      component: AdminLogsView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    {
      path: '/admin/qa-pairs',
      name: 'admin-qa-pairs',
      component: GmqaBrowserView,
      meta: { requiresAuth: true, roles: ['admin'] }
    },
    { path: '/query', redirect: '/user/query' },
    { path: '/home', redirect: homeForRole },
    { path: '/import', redirect: '/admin/import' },
    { path: '/data', redirect: '/admin/data' },
    { path: '/gmqa-browser', redirect: '/admin/qa-pairs' },
    { path: '/:pathMatch(.*)*', redirect: homeForRole }
  ]
})

router.beforeEach((to) => {
  const token = localStorage.getItem('fqma-token')
  const role = localStorage.getItem('fqma-role')

  if (to.meta.public && token) return homeForRole()
  if (to.meta.requiresAuth && !token) return '/login'
  if (to.meta.roles && !to.meta.roles.includes(role)) return homeForRole()
  return true
})

export default router
