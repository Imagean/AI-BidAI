<template>
  <div>
    <el-row :gutter="12">
      <el-col :span="4" v-for="card in cards" :key="card.key">
        <el-card shadow="never" class="stat">
          <div class="stat-label">{{ card.label }}</div>
          <div class="stat-value" :style="{ color: card.color }">{{ stats[card.key] ?? 0 }}</div>
        </el-card>
      </el-col>
      <el-col :span="8">
        <el-card shadow="never" class="stat">
          <div class="stat-label">活跃 worker / 平均耗时</div>
          <div class="stat-value">
            {{ (stats.workers || []).length }} 个
            <span class="stat-sub">
              {{ stats.avg_duration_ms ? `${stats.avg_duration_ms} ms` : '—' }}
            </span>
          </div>
          <div class="stat-sub" v-if="(stats.workers || []).length">{{ stats.workers.join('、') }}</div>
        </el-card>
      </el-col>
    </el-row>

    <el-card style="margin-top: 12px">
      <div class="toolbar">
        <el-select v-model="status" placeholder="全部状态" style="width: 150px" clearable @change="load">
          <el-option v-for="(v, k) in STATUS" :key="k" :label="v.label" :value="k" />
        </el-select>
        <el-select v-model="taskType" placeholder="全部类型" style="width: 190px" clearable @change="load">
          <el-option v-for="(label, k) in TASK_TYPE" :key="k" :label="label" :value="k" />
        </el-select>
        <el-button @click="load" :loading="loading">刷新</el-button>
        <el-switch v-model="autoRefresh" active-text="自动刷新（5s）" @change="toggleAuto" />
        <span class="hint">共 {{ jobs.length }} 条</span>
      </div>

      <el-table :data="jobs" v-loading="loading" style="margin-top: 10px">
        <el-table-column prop="id" label="ID" width="80" />
        <el-table-column label="类型" width="150">
          <template #default="{ row }">{{ TASK_TYPE[row.task_type] || row.task_type }}</template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="STATUS[row.status]?.type || 'info'">
              {{ STATUS[row.status]?.label || row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="尝试" width="90">
          <template #default="{ row }">{{ row.attempts }} / {{ row.max_attempts }}</template>
        </el-table-column>
        <el-table-column prop="worker_id" label="Worker" width="170" show-overflow-tooltip />
        <el-table-column label="结果 / 错误" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">
            <span v-if="row.error" class="err">{{ row.error }}</span>
            <span v-else-if="row.result" class="ok">{{ summarize(row.result) }}</span>
            <span v-else class="hint">—</span>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="90">
          <template #default="{ row }">{{ duration(row) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="180" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openDetail(row)">详情</el-button>
            <el-button
              v-if="row.status === 'pending'"
              link
              type="danger"
              @click="cancel(row)"
            >取消</el-button>
            <el-button
              v-if="row.status === 'failed' || row.status === 'cancelled'"
              link
              type="warning"
              @click="retry(row)"
            >重试</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="detailVisible" :title="`任务 #${detail?.id ?? ''}`" width="720px">
      <template v-if="detail">
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="类型">{{ TASK_TYPE[detail.task_type] || detail.task_type }}</el-descriptions-item>
          <el-descriptions-item label="状态">
            <el-tag size="small" :type="STATUS[detail.status]?.type || 'info'">
              {{ STATUS[detail.status]?.label || detail.status }}
            </el-tag>
          </el-descriptions-item>
          <el-descriptions-item label="Worker">{{ detail.worker_id || '—' }}</el-descriptions-item>
          <el-descriptions-item label="尝试">{{ detail.attempts }} / {{ detail.max_attempts }}</el-descriptions-item>
          <el-descriptions-item label="创建时间">{{ fmtTime(detail.created_at) }}</el-descriptions-item>
          <el-descriptions-item label="完成时间">{{ fmtTime(detail.finished_at) }}</el-descriptions-item>
        </el-descriptions>
        <div class="block-title">参数</div>
        <pre class="json">{{ pretty(detail.payload) }}</pre>
        <div class="block-title">结果</div>
        <pre class="json">{{ pretty(detail.result) }}</pre>
        <div class="block-title" v-if="detail.error">错误</div>
        <pre class="json err" v-if="detail.error">{{ detail.error }}</pre>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../../api/request'

const STATUS = {
  pending: { label: '待执行', type: 'info' },
  running: { label: '执行中', type: 'warning' },
  success: { label: '成功', type: 'success' },
  failed: { label: '失败', type: 'danger' },
  cancelled: { label: '已取消', type: 'info' },
}
const TASK_TYPE = {
  check_run: '符合性自查',
  file_parse: '文件解析',
  requirement_extract: '要求抽取',
  draft_generate: '草稿生成',
}
const cards = [
  { key: 'total', label: '任务总数', color: '#303133' },
  { key: 'pending', label: '待执行', color: '#909399' },
  { key: 'running', label: '执行中', color: '#e6a23c' },
  { key: 'success', label: '成功', color: '#67c23a' },
  { key: 'failed', label: '失败', color: '#f56c6c' },
  { key: 'cancelled', label: '已取消', color: '#909399' },
]

const stats = ref({})
const jobs = ref([])
const loading = ref(false)
const status = ref('')
const taskType = ref('')
const autoRefresh = ref(true)
let timer = null

const detailVisible = ref(false)
const detail = ref(null)

const fmtTime = (t) => (t ? new Date(t).toLocaleString('zh-CN') : '—')
const pretty = (v) => JSON.stringify(v ?? {}, null, 2)
const summarize = (result) => {
  const text = JSON.stringify(result)
  return text.length > 120 ? `${text.slice(0, 120)}…` : text
}

function duration(row) {
  if (!row.started_at || !row.finished_at) return '—'
  const ms = new Date(row.finished_at) - new Date(row.started_at)
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`
}

async function loadStats() {
  stats.value = await request.get('/jobs/stats')
}

async function load() {
  loading.value = true
  try {
    const params = { limit: 100 }
    if (status.value) params.status = status.value
    if (taskType.value) params.task_type = taskType.value
    const [list] = await Promise.all([request.get('/jobs', { params }), loadStats()])
    jobs.value = Array.isArray(list) ? list : []
  } finally {
    loading.value = false
  }
}

function toggleAuto() {
  clearInterval(timer)
  if (autoRefresh.value) timer = setInterval(load, 5000)
}

async function openDetail(row) {
  detail.value = await request.get(`/jobs/${row.id}`)
  detailVisible.value = true
}

async function cancel(row) {
  await request.post(`/jobs/${row.id}/cancel`)
  ElMessage.success(`任务 #${row.id} 已取消`)
  await load()
}

async function retry(row) {
  await request.post(`/jobs/${row.id}/retry`)
  ElMessage.success(`任务 #${row.id} 已重新入队`)
  await load()
}

onMounted(async () => {
  await load()
  if (autoRefresh.value) timer = setInterval(load, 5000)
})

onUnmounted(() => clearInterval(timer))
</script>

<style scoped>
.stat-label { color: #909399; font-size: 12px; }
.stat-value { font-size: 22px; font-weight: 600; margin-top: 6px; }
.stat-sub { color: #909399; font-size: 12px; font-weight: 400; margin-left: 6px; }
.toolbar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.hint { color: #909399; font-size: 12px; }
.err { color: #f56c6c; }
.ok { color: #606266; font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 12px; }
.block-title { margin: 14px 0 6px; font-weight: 600; }
.json {
  background: #f5f7fa;
  border-radius: 4px;
  padding: 10px;
  max-height: 240px;
  overflow: auto;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-all;
  margin: 0;
}
</style>
