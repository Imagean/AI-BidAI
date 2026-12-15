<template>
  <el-card>
    <div class="toolbar">
      <el-input v-model="keyword" placeholder="搜索项目名称/编号" style="width: 240px" clearable @keyup.enter="load" />
      <el-button type="primary" @click="load">查询</el-button>
      <el-button type="success" @click="dialog = true">新建项目</el-button>
      <el-radio-group v-model="view" size="small" @change="onViewChange">
        <el-radio-button value="list">列表</el-radio-button>
        <el-radio-button value="kanban">看板</el-radio-button>
      </el-radio-group>
    </div>
    <el-table v-if="view === 'list'" :data="items" v-loading="loading">
      <el-table-column prop="name" label="项目名称" min-width="200" />
      <el-table-column prop="tender_no" label="招标编号" width="140" />
      <el-table-column prop="region" label="地区" width="90" />
      <el-table-column prop="budget" label="预算" width="110" />
      <el-table-column prop="status" label="状态" width="110">
        <template #default="{ row }"><el-tag>{{ statusText(row.status) }}</el-tag></template>
      </el-table-column>
      <el-table-column prop="stage" label="阶段" width="110">
        <template #default="{ row }"><el-tag type="info">{{ stageText(row.stage) }}</el-tag></template>
      </el-table-column>
      <el-table-column prop="submit_deadline" label="递交截止" width="120" />
    </el-table>
    <el-pagination
      v-if="view === 'list'"
      style="margin-top: 12px; justify-content: flex-end"
      layout="total, prev, pager, next"
      :total="total"
      :page-size="pageSize"
      v-model:current-page="page"
      @current-change="load"
    />
    <div v-else class="board" v-loading="loading">
      <div v-for="col in STAGES" :key="col.key" class="col" @dragover.prevent @drop="onDrop(col.key)">
        <div class="col-head">
          <span>{{ col.label }}</span>
          <el-tag size="small">{{ grouped[col.key].length }}</el-tag>
        </div>
        <div
          v-for="p in grouped[col.key]"
          :key="p.id"
          class="project-card"
          draggable="true"
          @dragstart="onDragStart(p)"
        >
          <div class="card-title">{{ p.name }}</div>
          <div class="card-meta">{{ p.region || '地区未定' }} · {{ p.budget || '预算未定' }}</div>
          <div class="card-meta">截止 {{ p.submit_deadline || '-' }}</div>
        </div>
        <div v-if="!grouped[col.key].length" class="empty">拖拽项目到此</div>
      </div>
    </div>
  </el-card>

  <el-dialog v-model="dialog" title="新建招标项目" width="520px">
    <el-form :model="form" label-width="90px">
      <el-form-item label="项目名称" required><el-input v-model="form.name" /></el-form-item>
      <el-form-item label="招标编号"><el-input v-model="form.tender_no" /></el-form-item>
      <el-form-item label="招标人"><el-input v-model="form.tenderer" /></el-form-item>
      <el-form-item label="地区"><el-input v-model="form.region" /></el-form-item>
      <el-form-item label="预算"><el-input v-model="form.budget" placeholder="如 500万元" /></el-form-item>
      <el-form-item label="递交截止"><el-date-picker v-model="form.submit_deadline" type="date" value-format="YYYY-MM-DD" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="dialog = false">取消</el-button>
      <el-button type="primary" @click="onCreate">创建</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const items = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = 20
const keyword = ref('')
const loading = ref(false)
const dialog = ref(false)
const view = ref('list')
const draggedId = ref(null)
const form = reactive({ name: '', tender_no: '', tenderer: '', region: '', budget: '', submit_deadline: null })

const STATUS = { opportunity: '候选', following: '跟进中', decided: '已投标', abandoned: '已放弃' }
const STAGES = [
  { key: 'parse_pending', label: '待解析' },
  { key: 'parsing', label: '解析中' },
  { key: 'analyzed', label: '已抽取' },
  { key: 'checking', label: '自查中' },
  { key: 'drafting', label: '编制中' },
  { key: 'ready', label: '待递交' },
  { key: 'submitted', label: '已递交' },
]
const STAGE = Object.fromEntries(STAGES.map((s) => [s.key, s.label]))
const grouped = computed(() => {
  const g = Object.fromEntries(STAGES.map((s) => [s.key, []]))
  items.value.forEach((p) => {
    const key = g[p.stage] ? p.stage : 'parse_pending'
    g[key].push(p)
  })
  return g
})
const statusText = (s) => STATUS[s] || s
const stageText = (s) => STAGE[s] || s

async function load() {
  loading.value = true
  try {
    const data = await request.get('/projects', { params: { keyword: keyword.value, page: page.value, page_size: pageSize } })
    items.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

async function onCreate() {
  if (!form.name) return ElMessage.warning('请填写项目名称')
  await request.post('/projects', form)
  ElMessage.success('创建成功')
  dialog.value = false
  Object.assign(form, { name: '', tender_no: '', tenderer: '', region: '', budget: '', submit_deadline: null })
  load()
}

async function loadBoard() {
  loading.value = true
  try {
    const data = await request.get('/projects', { params: { keyword: keyword.value, page: 1, page_size: 200 } })
    items.value = data.items
    total.value = data.total
  } finally {
    loading.value = false
  }
}

function onViewChange(value) {
  if (value === 'kanban') loadBoard()
  else load()
}

function onDragStart(project) {
  draggedId.value = project.id
}

async function onDrop(stage) {
  if (!draggedId.value) return
  const project = items.value.find((p) => p.id === draggedId.value)
  draggedId.value = null
  if (!project || project.stage === stage) return
  if (stage === 'ready' || stage === 'submitted') {
    ElMessage.warning('「待递交/已递交」需在自查页通过废标检查确认与递交门禁流转，不能直接拖拽')
    return
  }
  await request.put(`/projects/${project.id}`, { stage })
  project.stage = stage
  ElMessage.success(`「${project.name}」已移动到${stageText(stage)}`)
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; align-items: center; }
.board { display: flex; gap: 10px; overflow-x: auto; padding-bottom: 8px; }
.col { flex: 1 0 180px; background: #f5f7fa; border-radius: 6px; padding: 10px; min-height: 320px; }
.col-head { display: flex; justify-content: space-between; align-items: center; font-weight: 600; margin-bottom: 8px; }
.project-card { background: #fff; border: 1px solid #ebeef5; border-radius: 6px; padding: 10px; margin-bottom: 8px; cursor: grab; }
.project-card:active { cursor: grabbing; }
.card-title { font-weight: 600; font-size: 13px; line-height: 1.4; margin-bottom: 6px; }
.card-meta { color: #909399; font-size: 12px; }
.empty { color: #c0c4cc; text-align: center; font-size: 12px; padding: 20px 0; }
</style>
