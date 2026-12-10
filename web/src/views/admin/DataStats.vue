<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="8"><el-card><el-statistic title="公告总量" :value="stats.announcement_total" /></el-card></el-col>
      <el-col :span="8"><el-card><el-statistic title="来源数量" :value="sourceRows.length" /></el-card></el-col>
      <el-col :span="8"><el-card><el-statistic title="招标文件总数" :value="stats.tender_file_total" /></el-card></el-col>
    </el-row>
    <el-card style="margin-top: 16px">
      <template #header>公告来源分布</template>
      <el-table :data="sourceRows" v-loading="loading" size="small">
        <el-table-column prop="source" label="来源" min-width="200" />
        <el-table-column prop="count" label="公告数" width="120" />
        <el-table-column label="占比" min-width="200">
          <template #default="{ row }">
            <el-progress :percentage="pct(row.count)" :stroke-width="12" />
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 16px">
      <template #header>数据质量体检</template>
      <div class="n8n-bar">
        <el-tag type="success">正常 {{ stats.file_ok || 0 }}</el-tag>
        <el-tag type="warning">缺失 {{ stats.file_missing || 0 }}</el-tag>
        <el-tag type="danger">损坏 {{ stats.file_corrupt || 0 }}</el-tag>
        <el-button size="small" :loading="checking" @click="runQualityCheck">运行体检</el-button>
        <span v-if="quality" class="url">扫描 {{ quality.scanned }} 条，重复组 {{ quality.duplicate_groups }}，超长标题 {{ quality.truncated }}</span>
      </div>
    </el-card>

    <el-card style="margin-top: 16px">
      <template #header>数据加工</template>
      <div class="n8n-bar">
        <el-button type="primary" size="small" :loading="exporting" @click="exportDataset">导出公告数据集 JSONL</el-button>
        <el-button size="small" :loading="exportingAnn" @click="exportAnnotations">导出标注集 JSONL</el-button>
        <el-upload :show-file-list="false" accept=".pdf,.docx" :http-request="processDoc">
          <el-button size="small" :loading="processing">解析文档（PDF/DOCX）</el-button>
        </el-upload>
        <span v-if="lastExport" class="url">已导出 {{ lastExport.count }} 条：{{ lastExport.path }}</span>
      </div>
      <el-table v-if="processResult" :data="[processResult]" size="small" style="margin-top: 10px">
        <el-table-column prop="file" label="文件" min-width="220" show-overflow-tooltip />
        <el-table-column label="类型" width="90">
          <template #default="{ row }">{{ row.quality.file_type }}</template>
        </el-table-column>
        <el-table-column label="页数/段落" width="110">
          <template #default="{ row }">{{ row.quality.pages ?? row.quality.paragraphs }}</template>
        </el-table-column>
        <el-table-column label="章节" width="80">
          <template #default="{ row }">{{ row.quality.chapters }}</template>
        </el-table-column>
        <el-table-column label="表格" width="80">
          <template #default="{ row }">{{ row.quality.tables ?? '-' }}</template>
        </el-table-column>
        <el-table-column label="chunks" width="90">
          <template #default="{ row }">{{ row.quality.chunks }}</template>
        </el-table-column>
        <el-table-column label="字符" width="100">
          <template #default="{ row }">{{ row.quality.chars }}</template>
        </el-table-column>
        <el-table-column label="扫描页" width="90">
          <template #default="{ row }">{{ row.quality.scanned_pages ?? '-' }}</template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 16px">
      <template #header>n8n 自动化集成（截止提醒 / 解析完成 / 自查完成 / 周报）</template>
      <div class="n8n-bar">
        <el-tag :type="n8n.configured ? 'success' : 'info'">{{ n8n.configured ? '已配置 Webhook' : '未配置（设置 N8N_WEBHOOK_URL 后生效）' }}</el-tag>
        <span class="url" v-if="n8n.webhook_url">{{ n8n.webhook_url }}</span>
        <el-button size="small" :loading="testing" @click="testN8n">连通性测试</el-button>
        <el-button size="small" type="primary" :loading="weeklyLoading" @click="pushWeekly">生成并推送周报</el-button>
      </div>
      <el-table :data="n8n.recent_logs || []" size="small" style="margin-top: 10px">
        <el-table-column prop="event" label="事件" width="180" />
        <el-table-column prop="status_code" label="状态码" width="90" />
        <el-table-column label="结果" width="90">
          <template #default="{ row }">
            <el-tag :type="row.success ? 'success' : 'danger'" size="small">{{ row.success ? '成功' : '失败' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="elapsed_ms" label="耗时(ms)" width="100" />
        <el-table-column prop="response" label="响应摘要" min-width="220" show-overflow-tooltip />
        <el-table-column prop="created_at" label="时间" width="170" />
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { dpRequest } from '../../api/extra'
import request from '../../api/request'

const stats = ref({ announcement_total: 0, announcement_by_source: {}, tender_file_total: 0 })
const loading = ref(false)
const n8n = ref({ configured: false, webhook_url: '', recent_logs: [] })
const testing = ref(false)
const weeklyLoading = ref(false)
const checking = ref(false)
const quality = ref(null)
const exporting = ref(false)
const exportingAnn = ref(false)
const lastExport = ref(null)
const processing = ref(false)
const processResult = ref(null)

const sourceRows = computed(() =>
  Object.entries(stats.value.announcement_by_source || {}).map(([source, count]) => ({ source, count }))
)

function pct(count) {
  const total = stats.value.announcement_total || 0
  return total ? Math.round((count / total) * 100) : 0
}

onMounted(async () => {
  loading.value = true
  try {
    stats.value = await dpRequest.get('/stats')
  } finally {
    loading.value = false
  }
  loadN8n()
})

async function runQualityCheck() {
  checking.value = true
  try {
    quality.value = await dpRequest.post('/clean/run', { dry_run: true })
    stats.value = await dpRequest.get('/stats')
    ElMessage.success(`体检完成：缺失 ${quality.value.file_missing}、损坏 ${quality.value.file_corrupt}`)
  } finally {
    checking.value = false
  }
}

async function exportDataset() {
  exporting.value = true
  try {
    lastExport.value = await dpRequest.post('/datasets/export', { kind: 'announcement' })
    ElMessage.success(`已导出 ${lastExport.value.count} 条公告`)
  } finally {
    exporting.value = false
  }
}

async function exportAnnotations() {
  exportingAnn.value = true
  try {
    lastExport.value = await dpRequest.post('/datasets/export', { kind: 'annotation' })
    ElMessage.success(`已导出 ${lastExport.value.count} 条标注`)
  } finally {
    exportingAnn.value = false
  }
}

async function processDoc(opt) {
  const fd = new FormData()
  fd.append('file', opt.file)
  processing.value = true
  try {
    processResult.value = await dpRequest.post('/process/file', fd, { timeout: 180000 })
    ElMessage.success('文档解析完成')
  } finally {
    processing.value = false
  }
}

async function loadN8n() {
  try {
    n8n.value = await request.get('/integrations/n8n')
  } catch {
    /* 集成状态不可用时不阻塞看板 */
  }
}

async function testN8n() {
  testing.value = true
  try {
    const res = await request.post('/integrations/n8n/test')
    if (res.sent === false) ElMessage.warning('未配置 N8N_WEBHOOK_URL，跳过推送')
    else ElMessage[res.success ? 'success' : 'error'](res.success ? '推送成功' : `推送失败（HTTP ${res.status_code}）`)
    loadN8n()
  } finally {
    testing.value = false
  }
}

async function pushWeekly() {
  weeklyLoading.value = true
  try {
    const res = await request.post('/integrations/n8n/weekly-report', null, { timeout: 60000 })
    const r = res.report
    ElMessage.success(`周报已生成：新增项目 ${r.new_projects}、未完成任务 ${r.open_tasks}、即将截止 ${r.upcoming_deadlines.length} 个`)
    loadN8n()
  } finally {
    weeklyLoading.value = false
  }
}
</script>

<style scoped>
.n8n-bar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.url { color: #909399; font-size: 12px; }
</style>
