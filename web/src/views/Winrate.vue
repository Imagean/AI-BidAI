<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="6"><el-card><el-statistic title="应答资产总数" :value="win.total || 0" /></el-card></el-col>
      <el-col :span="6"><el-card><el-statistic title="整体中标率" :value="pct(win.win_rate)" suffix="%" /></el-card></el-col>
      <el-col :span="6"><el-card><el-statistic title="已标注归因" :value="win.labeled || 0" /></el-card></el-col>
      <el-col :span="6"><el-card><el-statistic title="平均中标金额(万元)" :value="win.avg_amount_wan || 0" :precision="1" /></el-card></el-col>
    </el-row>

    <el-card style="margin-top: 12px">
      <template #header>
        <div class="card-head">
          <span>历史应答资产（中标标记与归因）</span>
          <div class="toolbar">
            <el-input
              v-model="searchQ"
              placeholder="按要求语义检索历史应答"
              style="width: 260px"
              clearable
              @keyup.enter="searchAssets"
              @clear="resetSearch"
            />
            <el-button size="small" type="primary" plain :loading="searching" @click="searchAssets">语义检索</el-button>
            <el-button size="small" @click="loadAll">刷新</el-button>
            <el-button size="small" type="primary" @click="openCreate">新增资产</el-button>
          </div>
        </div>
      </template>
      <el-table :data="assets" v-loading="loading">
        <el-table-column prop="title" label="资产标题" min-width="180" show-overflow-tooltip />
        <el-table-column prop="requirement_pattern" label="适配要求" min-width="200" show-overflow-tooltip />
        <el-table-column v-if="searchMode" label="匹配度" width="90">
          <template #default="{ row }">{{ row.similarity != null ? Math.round(row.similarity * 100) + '%' : '-' }}</template>
        </el-table-column>
        <el-table-column prop="industry" label="行业" width="110" />
        <el-table-column label="金额(万元)" width="110">
          <template #default="{ row }">{{ row.amount_wan || '-' }}</template>
        </el-table-column>
        <el-table-column prop="qualification" label="资质类型" width="150" show-overflow-tooltip />
        <el-table-column prop="strategy" label="应答策略" width="130" />
        <el-table-column label="中标" width="90">
          <template #default="{ row }">
            <el-tag :type="row.won ? 'success' : 'info'" size="small">{{ row.won ? '中标' : '未中标' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="170">
          <template #default="{ row }">
            <el-button link type="primary" @click="toggleWon(row)">{{ row.won ? '取消中标' : '标记中标' }}</el-button>
            <el-button link type="primary" @click="openEdit(row)">编辑</el-button>
            <el-button link type="danger" @click="remove(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-row :gutter="12" style="margin-top: 12px">
      <el-col v-for="block in BREAKDOWNS" :key="block.key" :span="12">
        <el-card :header="block.title" v-loading="winLoading" style="margin-bottom: 12px">
          <el-table :data="win[block.key] || []" size="small">
            <el-table-column :prop="'key'" :label="block.column" min-width="150" />
            <el-table-column prop="total" label="样本" width="70" />
            <el-table-column prop="won" label="中标" width="70" />
            <el-table-column label="中标率" min-width="170">
              <template #default="{ row }">
                <el-progress
                  :percentage="pct(row.win_rate)"
                  :stroke-width="12"
                  :color="row.win_rate >= 0.5 ? '#67c23a' : '#e6a23c'"
                />
              </template>
            </el-table-column>
            <el-table-column prop="amount_wan" label="金额合计(万元)" width="130" />
          </el-table>
        </el-card>
      </el-col>
    </el-row>

    <el-dialog v-model="dialog" :title="editingId ? '编辑应答资产' : '新增应答资产'" width="680px">
      <el-form :model="form" label-width="100px">
        <el-form-item label="标题" required><el-input v-model="form.title" /></el-form-item>
        <el-form-item label="适配要求"><el-input v-model="form.requirement_pattern" placeholder="如 类似业绩不少于3个" /></el-form-item>
        <el-form-item label="应答内容" required><el-input v-model="form.content" type="textarea" :rows="5" /></el-form-item>
        <el-row>
          <el-col :span="12">
            <el-form-item label="行业"><el-input v-model="form.industry" placeholder="如 政务/医疗" /></el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="金额(万元)"><el-input-number v-model="form.amount_wan" :min="0" :max="1000000" style="width: 100%" /></el-form-item>
          </el-col>
        </el-row>
        <el-row>
          <el-col :span="12">
            <el-form-item label="资质类型"><el-input v-model="form.qualification" placeholder="如 信息系统集成一级" /></el-form-item>
          </el-col>
          <el-col :span="12">
            <el-form-item label="应答策略"><el-input v-model="form.strategy" placeholder="如 技术领先/低价策略" /></el-form-item>
          </el-col>
        </el-row>
        <el-form-item label="标签"><el-input v-model="form.tags" placeholder="逗号分隔" /></el-form-item>
        <el-form-item label="中标结果"><el-switch v-model="form.won" active-text="中标" inactive-text="未中标" /></el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialog = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const assets = ref([])
const win = ref({ total: 0, win_rate: 0, labeled: 0, avg_amount_wan: 0 })
const loading = ref(false)
const winLoading = ref(false)
const saving = ref(false)
const dialog = ref(false)
const editingId = ref(null)
const searchQ = ref('')
const searchMode = ref(false)
const searching = ref(false)

const BREAKDOWNS = [
  { key: 'by_industry', title: '按行业', column: '行业' },
  { key: 'by_amount_band', title: '按金额区间', column: '金额区间' },
  { key: 'by_qualification', title: '按资质类型', column: '资质类型' },
  { key: 'by_strategy', title: '按应答策略', column: '应答策略' },
]

const EMPTY_FORM = {
  title: '',
  requirement_pattern: '',
  content: '',
  industry: '',
  amount_wan: 0,
  qualification: '',
  strategy: '',
  tags: '',
  won: false,
}
const form = reactive({ ...EMPTY_FORM })

const pct = (v) => Math.round((Number(v) || 0) * 100)

async function loadAssets() {
  loading.value = true
  try {
    const data = await request.get('/assets')
    assets.value = Array.isArray(data) ? data : []
  } finally {
    loading.value = false
  }
}

async function loadWinrate() {
  winLoading.value = true
  try {
    win.value = await request.get('/assets/winrate')
  } finally {
    winLoading.value = false
  }
}

function loadAll() {
  searchQ.value = ''
  searchMode.value = false
  loadAssets()
  loadWinrate()
}

async function searchAssets() {
  const q = searchQ.value.trim()
  if (!q) return resetSearch()
  searching.value = true
  try {
    const data = await request.get('/assets/search', { params: { q } })
    assets.value = Array.isArray(data) ? data : []
    searchMode.value = true
  } finally {
    searching.value = false
  }
}

function resetSearch() {
  searchQ.value = ''
  searchMode.value = false
  loadAssets()
}

function openCreate() {
  editingId.value = null
  Object.assign(form, EMPTY_FORM)
  dialog.value = true
}

function openEdit(row) {
  editingId.value = row.id
  Object.assign(form, {
    title: row.title,
    requirement_pattern: row.requirement_pattern,
    content: row.content,
    industry: row.industry,
    amount_wan: row.amount_wan || 0,
    qualification: row.qualification,
    strategy: row.strategy,
    tags: row.tags,
    won: row.won,
  })
  dialog.value = true
}

async function save() {
  if (!form.title || !form.content) return ElMessage.warning('请填写标题与应答内容')
  saving.value = true
  try {
    if (editingId.value) await request.patch(`/assets/${editingId.value}`, form)
    else await request.post('/assets', form)
    ElMessage.success('已保存')
    dialog.value = false
    loadAll()
  } finally {
    saving.value = false
  }
}

async function toggleWon(row) {
  await request.patch(`/assets/${row.id}`, { won: !row.won })
  ElMessage.success(row.won ? '已取消中标标记' : '已标记为中标')
  loadAll()
}

async function remove(row) {
  await request.delete(`/assets/${row.id}`)
  ElMessage.success('已删除')
  loadAll()
}

onMounted(loadAll)
</script>

<style scoped>
.card-head { display: flex; justify-content: space-between; align-items: center; }
.toolbar { display: flex; align-items: center; gap: 8px; }
</style>
