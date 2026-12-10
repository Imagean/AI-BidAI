<template>
  <el-card>
    <div class="toolbar">
      <el-switch v-model="unreadOnly" active-text="仅看未读" @change="load" />
      <el-button type="primary" @click="load">刷新</el-button>
      <el-button :disabled="!data.unread" @click="readAll">全部标为已读</el-button>
      <el-button type="warning" :loading="scanning" @click="scan">生成到期提醒</el-button>
      <span class="unread">未读 {{ data.unread }} 条</span>
    </div>
    <el-table :data="data.items" v-loading="loading">
      <el-table-column label="级别" width="90">
        <template #default="{ row }">
          <el-tag :type="{ info: 'info', warning: 'warning', danger: 'danger' }[row.level] || 'info'" size="small">
            {{ { info: '提示', warning: '预警', danger: '高危' }[row.level] || row.level }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="title" label="标题" min-width="240" show-overflow-tooltip />
      <el-table-column prop="content" label="内容" min-width="300" show-overflow-tooltip />
      <el-table-column prop="created_at" label="时间" width="170" />
      <el-table-column label="状态" width="100">
        <template #default="{ row }">
          <el-tag :type="row.is_read ? 'info' : 'success'" size="small">{{ row.is_read ? '已读' : '未读' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="110">
        <template #default="{ row }">
          <el-button size="small" :disabled="row.is_read" @click="markRead(row)">标为已读</el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-card>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const loading = ref(false)
const scanning = ref(false)
const unreadOnly = ref(false)
const data = ref({ unread: 0, items: [] })

async function load() {
  loading.value = true
  try {
    data.value = await request.get('/notices', { params: { unread_only: unreadOnly.value } })
  } finally {
    loading.value = false
  }
}

async function markRead(row) {
  await request.patch(`/notices/${row.id}`, { is_read: true })
  load()
}

async function readAll() {
  await request.patch('/notices/read-all')
  ElMessage.success('已全部标为已读')
  load()
}

async function scan() {
  scanning.value = true
  try {
    const res = await request.post('/notices/generate-reminders')
    ElMessage.success(`扫描 ${res.scanned} 个即将截止项目，新生成提醒 ${res.created} 条`)
    load()
  } finally {
    scanning.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; align-items: center; }
.unread { margin-left: auto; color: #f56c6c; font-size: 13px; }
</style>
