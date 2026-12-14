import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const routes = [
  { path: '/login', component: () => import('../views/Login.vue') },
  {
    path: '/',
    component: () => import('../layouts/AdminLayout.vue'),
    redirect: '/dashboard',
    children: [
      { path: 'dashboard', component: () => import('../views/Dashboard.vue'), meta: { title: '工作台' } },
      { path: 'projects', component: () => import('../views/Projects.vue'), meta: { title: '招标项目' } },
      { path: 'announcements', component: () => import('../views/Announcements.vue'), meta: { title: '商机公告' } },
      { path: 'calendar', component: () => import('../views/Calendar.vue'), meta: { title: '投标日历' } },
      { path: 'notices', component: () => import('../views/Notices.vue'), meta: { title: '通知中心' } },
      { path: 'crawler', component: () => import('../views/Crawler.vue'), meta: { title: '数据采集' } },
      { path: 'workbench/extract', component: () => import('../views/workbench/Extract.vue'), meta: { title: '文档抽取' } },
      { path: 'workbench/check', component: () => import('../views/workbench/Check.vue'), meta: { title: '符合性自查' } },
      { path: 'workbench/scoring', component: () => import('../views/workbench/Scoring.vue'), meta: { title: '评分测算' } },
      { path: 'workbench/drafts', component: () => import('../views/workbench/Drafts.vue'), meta: { title: '标书编制' } },
      { path: 'workbench/contractor', component: () => import('../views/workbench/Contractor.vue'), meta: { title: '企业资料库' } },
      { path: 'workbench/agent', component: () => import('../views/workbench/AgentChat.vue'), meta: { title: '投标助手' } },
      { path: 'workbench/tasks', component: () => import('../views/workbench/Tasks.vue'), meta: { title: '任务看板' } },
      { path: 'laws', component: () => import('../views/Laws.vue'), meta: { title: '法规库' } },
      { path: 'competitors', component: () => import('../views/Competitors.vue'), meta: { title: '竞对分析' } },
      { path: 'winrate', component: () => import('../views/Winrate.vue'), meta: { title: '中标率看板' } },
      { path: 'admin/users', component: () => import('../views/admin/Users.vue'), meta: { title: '用户管理', admin: true } },
      { path: 'admin/logs', component: () => import('../views/admin/Logs.vue'), meta: { title: '审计日志', admin: true } },
      { path: 'admin/jobs', component: () => import('../views/admin/Jobs.vue'), meta: { title: '任务队列', admin: true } },
      { path: 'admin/config', component: () => import('../views/admin/ConfigCenter.vue'), meta: { title: '配置中心', admin: true } },
      { path: 'admin/routes', component: () => import('../views/admin/ModelRoutes.vue'), meta: { title: '模型路由', admin: true } },
      { path: 'admin/eval', component: () => import('../views/admin/EvalCenter.vue'), meta: { title: '评测中台', admin: true } },
      { path: 'admin/realeval', component: () => import('../views/admin/RealEval.vue'), meta: { title: '真实评测标注', admin: true } },
      { path: 'admin/datastats', component: () => import('../views/admin/DataStats.vue'), meta: { title: '数据看板', admin: true } },
    ],
  },
]

const router = createRouter({ history: createWebHistory(), routes })

router.beforeEach((to) => {
  const auth = useAuthStore()
  if (to.path !== '/login' && !auth.isLoggedIn) return '/login'
  if (to.meta.admin && !auth.isAdmin) return '/dashboard'
  return true
})

export default router
