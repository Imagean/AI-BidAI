<template>
  <el-container class="layout">
    <div v-if="isMobile && drawerOpen" class="mask" @click="drawerOpen = false" />
    <el-aside width="220px" class="aside" :class="{ open: drawerOpen }">
      <div class="logo">智标 BidAI</div>
      <el-menu :default-active="$route.path" router background-color="#1d2530" text-color="#a7b1c2" active-text-color="#ffffff">
        <el-menu-item index="/dashboard">工作台</el-menu-item>
        <div class="menu-group">投标工作台</div>
        <el-menu-item index="/projects">招标项目</el-menu-item>
        <el-menu-item index="/workbench/extract">文档抽取</el-menu-item>
        <el-menu-item index="/workbench/check">符合性自查</el-menu-item>
        <el-menu-item index="/workbench/scoring">评分测算</el-menu-item>
        <el-menu-item index="/workbench/drafts">标书编制</el-menu-item>
        <el-menu-item index="/workbench/contractor">企业资料库</el-menu-item>
        <el-menu-item index="/workbench/agent">投标助手</el-menu-item>
        <el-menu-item index="/workbench/tasks">任务看板</el-menu-item>
        <div class="menu-group">商机情报</div>
        <el-menu-item index="/announcements">商机公告</el-menu-item>
        <el-menu-item index="/winrate">中标率看板</el-menu-item>
        <el-menu-item index="/crawler">数据采集</el-menu-item>
        <el-menu-item index="/calendar">投标日历</el-menu-item>
        <el-menu-item index="/notices">通知中心</el-menu-item>
        <div class="menu-group">系统管理</div>
        <el-menu-item index="/admin/users">用户管理</el-menu-item>
        <el-menu-item index="/admin/logs">审计日志</el-menu-item>
        <el-menu-item index="/laws">法规库</el-menu-item>
        <el-menu-item index="/competitors">竞对分析</el-menu-item>
        <template v-if="auth.isAdmin">
          <el-menu-item index="/admin/jobs">任务队列</el-menu-item>
          <el-menu-item index="/admin/config">配置中心</el-menu-item>
          <el-menu-item index="/admin/routes">模型路由</el-menu-item>
          <el-menu-item index="/admin/eval">评测中台</el-menu-item>
          <el-menu-item index="/admin/realeval">真实评测标注</el-menu-item>
          <el-menu-item index="/admin/datastats">数据看板</el-menu-item>
        </template>
      </el-menu>
    </el-aside>
    <el-container>
      <el-header class="header">
        <div class="header-left">
          <el-button v-if="isMobile" text class="menu-btn" @click="drawerOpen = !drawerOpen">☰</el-button>
          <span>{{ $route.meta.title || '' }}</span>
        </div>
        <el-dropdown @command="onCommand">
          <span class="user">{{ auth.displayName || auth.username }}（{{ auth.roles.join('/') }}）</span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="logout">退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </el-header>
      <el-main class="main">
        <router-view v-slot="{ Component }">
          <keep-alive>
            <component :is="Component" />
          </keep-alive>
        </router-view>
      </el-main>
    </el-container>
  </el-container>
</template>

<script setup>
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()

const isMobile = ref(false)
const drawerOpen = ref(false)

function onResize() {
  isMobile.value = window.innerWidth <= 768
  if (!isMobile.value) drawerOpen.value = false
}

watch(() => route.path, () => {
  drawerOpen.value = false
})

onMounted(() => {
  onResize()
  window.addEventListener('resize', onResize)
})

onUnmounted(() => window.removeEventListener('resize', onResize))

function onCommand(cmd) {
  if (cmd === 'logout') {
    auth.logout()
    router.push('/login')
  }
}
</script>

<style scoped>
.layout { height: 100%; }
.aside { background: #1d2530; transition: transform .25s ease; }
.logo { color: #fff; font-size: 20px; font-weight: 700; padding: 20px 16px; letter-spacing: 1px; }
.menu-group { color: #5b6b84; font-size: 12px; padding: 14px 20px 6px; }
.aside :deep(.el-menu) { border-right: none; }
.header { background: #fff; display: flex; align-items: center; justify-content: space-between; box-shadow: 0 1px 4px rgba(0,0,0,.08); }
.header-left { display: flex; align-items: center; }
.menu-btn { font-size: 20px; margin-right: 6px; }
.user { cursor: pointer; color: #409eff; }
.main { padding: 16px; }

.mask { position: fixed; inset: 0; background: rgba(0, 0, 0, .45); z-index: 2000; }

@media (max-width: 768px) {
  .aside { position: fixed; top: 0; left: 0; bottom: 0; z-index: 2001; transform: translateX(-100%); }
  .aside.open { transform: translateX(0); }
  .logo { padding: 16px; font-size: 18px; }
  .header { padding: 0 10px; }
  .main { padding: 10px; overflow-x: auto; }
  .main :deep(.el-row > .el-col) { flex: 0 0 100%; max-width: 100%; }
  .main :deep(.el-row > .el-col + .el-col) { margin-top: 10px; }
}
</style>
