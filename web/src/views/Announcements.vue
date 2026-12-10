<template>
  <el-card>
    <div class="toolbar">
      <el-input v-model="keyword" placeholder="搜索公告标题" style="width: 220px" clearable @keyup.enter="load" />
      <el-button type="primary" @click="load">查询</el-button>
      <el-button @click="downloadTemplate">下载导入模板</el-button>
      <el-upload :show-file-list="false" accept=".xlsx" :auto-upload="false" :on-change="(f) => importExcel(f.raw)">
        <el-button type="success">Excel批量导入</el-button>
      </el-upload>
      <el-button type="warning" @click="pdfDialog = true">PDF公告登记</el-button>
      <el-button type="danger" :loading="matching" @click="runMatch">AI 商机匹配</el-button>
    </div>
    <el-table :data="items" v-loading="loading">
      <el-table-column prop="title" label="公告标题" min-width="240" show-overflow-tooltip />
      <el-table-column prop="region" label="地区" width="80" />
      <el-table-column prop="budget" label="预算" width="100" />
      <el-table-column prop="deadline" label="截止日期" width="110" />
      <el-table-column label="原文" width="70">
        <template #default="{ row }">
          <el-link v-if="row.source_url" :href="row.source_url" target="_blank" type="primary">查看</el-link>
          <span v-else>-</span>
        </template>
      </el-table-column>
      <el-table-column label="匹配度" width="100">
        <template #default="{ row }">
          <el-tag v-if="row.match_score != null && row.match_score !== 0" :type="row.match_score >= 60 ? 'success' : 'warning'" size="small">
            {{ row.match_score }} 分
          </el-tag>
          <span v-else>-</span>
        </template>
      </el-table-column>
      <el-table-column prop="match_status" label="状态" width="100">
        <template #default="{ row }">
          <el-tag :type="{ matched: 'success', candidate: 'warning', pending: 'info' }[row.match_status] || 'info'">
            {{ { pending: '待匹配', candidate: '候选', matched: '已转项目', dismissed: '已忽略' }[row.match_status] || row.match_status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="商机状态" width="110">
        <template #default="{ row }">
          <el-tooltip v-if="row.opportunity_status === 'abandoned'" :content="row.abandon_reason || '未填写原因'" placement="top">
            <el-tag type="info" size="small">已放弃</el-tag>
          </el-tooltip>
          <el-tag v-else-if="row.opportunity_status" size="small" :type="{ candidate: 'warning', following: 'primary', converted: 'success' }[row.opportunity_status] || 'info'">
            {{ { candidate: '候选', following: '跟进中', converted: '已转项目' }[row.opportunity_status] || row.opportunity_status }}
          </el-tag>
          <span v-else>-</span>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="230">
        <template #default="{ row }">
          <el-button size="small" type="primary" :disabled="row.match_status === 'matched'" @click="toProject(row)">转项目</el-button>
          <el-button size="small" :disabled="row.match_status === 'matched' || row.opportunity_status === 'following'" @click="markFollowing(row)">跟进</el-button>
          <el-button size="small" type="danger" :disabled="row.match_status === 'matched' || row.opportunity_status === 'abandoned'" @click="openAbandon(row)">放弃</el-button>
          <el-button v-if="row.opportunity_status === 'abandoned'" size="small" @click="restoreCandidate(row)">恢复</el-button>
        </template>
      </el-table-column>
    </el-table>
    <el-pagination
      style="margin-top: 12px; justify-content: flex-end"
      layout="total, prev, pager, next"
      :total="total"
      :page-size="pageSize"
      v-model:current-page="page"
      @current-change="load"
    />
  </el-card>

  <el-dialog v-model="pdfDialog" title="PDF公告登记" width="480px">
    <el-form :model="pdfForm" label-width="80px">
      <el-form-item label="标题" required><el-input v-model="pdfForm.title" /></el-form-item>
      <el-form-item label="来源"><el-input v-model="pdfForm.source" /></el-form-item>
      <el-form-item label="地区"><el-input v-model="pdfForm.region" /></el-form-item>
      <el-form-item label="预算"><el-input v-model="pdfForm.budget" /></el-form-item>
      <el-form-item label="截止日期"><el-date-picker v-model="pdfForm.deadline" type="date" value-format="YYYY-MM-DD" /></el-form-item>
      <el-form-item label="公告PDF">
        <el-upload :show-file-list="true" :limit="1" accept=".pdf" :auto-upload="false" :on-change="(f) => (pdfForm.file = f.raw)">
          <el-button>选择PDF文件</el-button>
        </el-upload>
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="pdfDialog = false">取消</el-button>
      <el-button type="primary" @click="importPdf">登记</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="abandonDialog" title="放弃商机" width="480px">
    <el-form label-width="90px">
      <el-form-item label="公告">{{ abandonTarget?.title }}</el-form-item>
      <el-form-item label="放弃原因" required>
        <el-input v-model="abandonReason" type="textarea" :rows="3" placeholder="如：资质不满足、预算过低、交付周期冲突" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="abandonDialog = false">取消</el-button>
      <el-button type="danger" :loading="oppSaving" @click="confirmAbandon">确认放弃</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const keyword = ref('')
const loading = ref(false)
const matching = ref(false)
const pdfDialog = ref(false)
const pdfForm = reactive({ title: '', source: '', region: '', budget: '', deadline: null, file: null })
const abandonDialog = ref(false)
const abandonTarget = ref(null)
const abandonReason = ref('')
const oppSaving = ref(false)

async function load() {
  loading.value = true
  try {
    const data = await request.get('/announcements', { params: { keyword: keyword.value, page: page.value, page_size: pageSize } })
    items.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

async function downloadTemplate() {
  const resp = await fetch('/api/announcements/import-template', { headers: { Authorization: `Bearer ${localStorage.getItem('token')}` } })
  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = 'announcement_template.xlsx'
  a.click()
  URL.revokeObjectURL(url)
}

async function importExcel(file) {
  if (!file) return
  const fd = new FormData()
  fd.append('file', file)
  const data = await request.post('/announcements/import-excel', fd)
  ElMessage.success(`导入 ${data.imported} 条，跳过 ${data.skipped} 条`)
  if (data.errors?.length) console.warn('导入警告', data.errors)
  load()
}

async function importPdf() {
  if (!pdfForm.title || !pdfForm.file) return ElMessage.warning('请填写标题并选择PDF文件')
  const fd = new FormData()
  fd.append('file', pdfForm.file)
  Object.entries(pdfForm).forEach(([k, v]) => {
    if (k !== 'file' && v) fd.append(k, v)
  })
  await request.post('/announcements/import-pdf', fd)
  ElMessage.success('登记成功')
  pdfDialog.value = false
  Object.assign(pdfForm, { title: '', source: '', region: '', budget: '', deadline: null, file: null })
  load()
}

async function toProject(row) {
  const data = await request.post(`/announcements/${row.id}/to-project`)
  ElMessage.success(`已转为项目 #${data.project_id}`)
  load()
}

async function patchOpportunity(row, status, reason = '') {
  oppSaving.value = true
  try {
    await request.patch(`/announcements/${row.id}/opportunity`, { status, abandon_reason: reason })
    ElMessage.success(status === 'abandoned' ? '已记录放弃原因' : '商机状态已更新')
    load()
  } finally {
    oppSaving.value = false
  }
}

function markFollowing(row) {
  patchOpportunity(row, 'following')
}

function openAbandon(row) {
  abandonTarget.value = row
  abandonReason.value = row.abandon_reason || ''
  abandonDialog.value = true
}

async function confirmAbandon() {
  if (!abandonReason.value.trim()) return ElMessage.warning('请填写放弃原因')
  await patchOpportunity(abandonTarget.value, 'abandoned', abandonReason.value.trim())
  abandonDialog.value = false
}

function restoreCandidate(row) {
  patchOpportunity(row, 'candidate')
}

async function runMatch() {
  matching.value = true
  try {
    const data = await request.post('/announcements/match', null, { timeout: 300000 })
    ElMessage.success(`商机匹配完成：${data.matched} 条已评估，Top1「${data.items[0]?.title || '-'}」${data.items[0]?.match_score ?? ''} 分`)
    load()
  } finally {
    matching.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; align-items: center; }
</style>
