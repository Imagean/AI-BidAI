<template>
  <div>
    <el-alert
      type="info"
      :closable="false"
      show-icon
      title="真实招标评测标注"
      description="对每条真实招标要求填写企业资料面与期望判定（pass/partial/fail/insufficient）。判 pass/partial/fail 必须填写资料面；标注达标后可导出 JSONL，用 eval_model_compare_v4.py 跑真实集。"
    />

    <el-card style="margin-top: 16px">
      <el-row :gutter="16" align="middle">
        <el-col :span="6">
          <el-statistic title="人工已标注 / 总数" :value="progress.labeled" :suffix="` / ${progress.total}`" />
        </el-col>
        <el-col :span="4">
          <el-statistic title="目标" :value="progress.target_total" suffix=" 条" />
        </el-col>
        <el-col :span="4">
          <el-statistic title="AI 草稿待确认" :value="progress.ai_draft || 0" />
        </el-col>
        <el-col :span="10">
          <el-progress :percentage="percent" :stroke-width="16" :status="progress.labeled >= progress.target_total ? 'success' : ''" />
        </el-col>
      </el-row>
      <el-table :data="progress.by_category" size="small" style="margin-top: 12px">
        <el-table-column prop="category" label="类别" width="140">
          <template #default="{ row }">{{ CATEGORY_LABEL[row.category] || row.category }}</template>
        </el-table-column>
        <el-table-column label="已标注 / 总数" width="160">
          <template #default="{ row }">{{ row.labeled }} / {{ row.total }}</template>
        </el-table-column>
        <el-table-column label="达标线" width="100">
          <template #default>≥ {{ progress.target_per_category }}</template>
        </el-table-column>
        <el-table-column label="进度">
          <template #default="{ row }">
            <el-progress :percentage="row.total ? Math.round((row.labeled / row.total) * 100) : 0" :stroke-width="10" />
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 16px">
      <template #header>
        <div class="header-row">
          <span>标注队列</span>
          <span>
            <el-button
              v-if="filters.status === 'ai_draft'"
              size="small"
              :disabled="!selectedDrafts.length"
              :loading="confirming"
              @click="confirmSelected"
            >确认选中（{{ selectedDrafts.length }}）</el-button>
            <el-button
              v-if="filters.status === 'ai_draft'"
              size="small"
              :loading="confirming"
              @click="confirmPage"
            >确认本页 AI 草稿</el-button>
            <el-button type="primary" size="small" :loading="exporting" @click="exportAndDownload">检查达标并下载 JSONL</el-button>
          </span>
        </div>
      </template>

      <el-row :gutter="12" style="margin-bottom: 12px">
        <el-col :span="5">
          <el-select v-model="filters.category" clearable placeholder="全部类别" style="width: 100%" @change="reload">
            <el-option v-for="(label, key) in CATEGORY_LABEL" :key="key" :label="label" :value="key" />
          </el-select>
        </el-col>
        <el-col :span="5">
          <el-select v-model="filters.status" clearable placeholder="全部状态" style="width: 100%" @change="reload">
            <el-option label="待标注" value="pending" />
            <el-option label="已标注" value="labeled" />
            <el-option label="AI 草稿" value="ai_draft" />
            <el-option label="人工标注" value="human" />
          </el-select>
        </el-col>
        <el-col :span="8">
          <el-input v-model="filters.keyword" clearable placeholder="搜索要求内容 / 项目标题" @keyup.enter="reload" />
        </el-col>
        <el-col :span="3">
          <el-button @click="reload">查询</el-button>
        </el-col>
      </el-row>

      <el-table :data="items" v-loading="loading" size="small" border @selection-change="onSelectionChange">
        <el-table-column
          type="selection"
          width="44"
          :selectable="(row) => row.label_status === 'ai_draft' && !!row.expected"
        />
        <el-table-column prop="id" label="ID" width="110" />
        <el-table-column label="类别" width="110">
          <template #default="{ row }">
            <el-tag size="small">{{ CATEGORY_LABEL[row.category] || row.category }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="content" label="要求原文" min-width="300" show-overflow-tooltip />
        <el-table-column label="来源" width="200">
          <template #default="{ row }">
            <el-link v-if="row.source_url" :href="row.source_url" target="_blank" type="primary">
              {{ (row.source_title || '公告原文').slice(0, 24) }}
            </el-link>
            <div class="muted">p{{ row.page_start }}-{{ row.page_end }}</div>
          </template>
        </el-table-column>
        <el-table-column label="期望判定" width="150">
          <template #default="{ row }">
            <el-select v-model="row.expected" clearable placeholder="待判定" style="width: 100%">
              <el-option v-for="v in VERDICTS" :key="v.value" :label="v.label" :value="v.value" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="企业资料面" min-width="260">
          <template #default="{ row }">
            <el-input
              v-model="row.materials"
              type="textarea"
              :autosize="{ minRows: 2, maxRows: 5 }"
              placeholder="判 pass/partial/fail 必填；资料不足可填“未提供相关材料”"
            />
          </template>
        </el-table-column>
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag size="small" :type="row.label_status === 'human' ? 'success' : row.label_status === 'ai_draft' ? 'warning' : 'info'">
              {{ STATUS_LABEL[row.label_status] || row.label_status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link :loading="savingId === row.id" @click="save(row)">保存</el-button>
          </template>
        </el-table-column>
      </el-table>

      <el-pagination
        style="margin-top: 12px; justify-content: flex-end"
        layout="total, prev, pager, next, sizes"
        :total="total"
        :page-size="pageSize"
        :current-page="page"
        :page-sizes="[10, 20, 50, 100]"
        @current-change="onPageChange"
        @size-change="onSizeChange"
      />
    </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import request from '../../api/request'

const CATEGORY_LABEL = {
  qualification: '资格',
  performance: '业绩',
  finance: '财务',
  tech: '技术',
  score: '评分',
  formal: '形式',
}
const STATUS_LABEL = { pending: '待标注', ai_draft: 'AI 草稿', human: '人工标注' }
const VERDICTS = [
  { value: 'pass', label: 'pass 符合' },
  { value: 'partial', label: 'partial 部分符合' },
  { value: 'fail', label: 'fail 不符合' },
  { value: 'insufficient', label: 'insufficient 资料不足' },
]

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const loading = ref(false)
const savingId = ref('')
const exporting = ref(false)
const confirming = ref(false)
const selectedRows = ref([])
const selectedDrafts = computed(() => selectedRows.value.filter((r) => r.label_status === 'ai_draft' && r.expected))
const progress = ref({
  total: 0,
  labeled: 0,
  progress: 0,
  target_total: 100,
  target_per_category: 10,
  by_category: [],
  by_status: {},
})
const filters = reactive({ category: '', status: '', keyword: '' })
const percent = computed(() => Math.round((progress.value.progress || 0) * 100))

async function load() {
  loading.value = true
  try {
    const data = await request.get('/real-eval/items', {
      params: { ...filters, page: page.value, page_size: pageSize.value },
    })
    items.value = data.items
    total.value = data.total
    progress.value = data.progress
    selectedRows.value = []
  } finally {
    loading.value = false
  }
}

function reload() {
  page.value = 1
  load()
}

function onPageChange(p) {
  page.value = p
  load()
}

function onSizeChange(s) {
  pageSize.value = s
  page.value = 1
  load()
}

async function save(row) {
  savingId.value = row.id
  try {
    await request.patch(`/real-eval/items/${row.id}`, {
      expected: row.expected || '',
      materials: row.materials || '',
    })
    ElMessage.success(`已保存 ${row.id}`)
    await load()
  } finally {
    savingId.value = ''
  }
}

function onSelectionChange(rows) {
  selectedRows.value = rows
}

async function confirmSelected() {
  const rows = selectedDrafts.value
  if (!rows.length) return
  try {
    await ElMessageBox.confirm(
      `将选中的 ${rows.length} 条 AI 草稿标记为人工确认？请先抽查资料面与判定是否自洽。`,
      '确认标注',
      { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  confirming.value = true
  try {
    for (const row of rows) {
      await request.patch(`/real-eval/items/${row.id}`, {
        expected: row.expected,
        materials: row.materials || '',
      })
    }
    ElMessage.success(`已确认选中 ${rows.length} 条`)
    await load()
  } finally {
    confirming.value = false
  }
}

async function confirmPage() {
  const rows = items.value.filter((r) => r.expected && r.label_status === 'ai_draft')
  if (!rows.length) {
    ElMessage.warning('本页没有可确认的 AI 草稿')
    return
  }
  try {
    await ElMessageBox.confirm(
      `将本页 ${rows.length} 条 AI 草稿标记为人工确认？请先抽查资料面与判定是否自洽。`,
      '确认标注',
      { type: 'warning', confirmButtonText: '确认', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  confirming.value = true
  try {
    for (const row of rows) {
      await request.patch(`/real-eval/items/${row.id}`, {
        expected: row.expected,
        materials: row.materials || '',
      })
    }
    ElMessage.success(`已确认本页 ${rows.length} 条`)
    await load()
  } finally {
    confirming.value = false
  }
}

async function exportAndDownload() {
  exporting.value = true
  try {
    const data = await request.get('/real-eval/export')
    if (!data.ready) {
      ElMessage.warning(`未达标：${data.missing.join('；')}`)
      return
    }
    const text = data.items.map((i) => JSON.stringify(i)).join('\n') + '\n'
    const blob = new Blob([text], { type: 'application/jsonl;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'real_judge_eval.jsonl'
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success(`已导出 ${data.items.length} 条真实评测集`)
  } finally {
    exporting.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.muted {
  color: #909399;
  font-size: 12px;
}
</style>
