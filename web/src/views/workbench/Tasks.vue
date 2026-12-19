<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="pid" placeholder="选择项目" style="width: 260px" filterable @change="onProjectChange">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
        <el-button type="primary" :disabled="!pid" :loading="genLoading" @click="generate">同步任务</el-button>
        <el-button :disabled="!pid" @click="load">刷新</el-button>
        <span class="hint">自查完成后自动生成/更新任务；手动修改后不再被自动覆盖</span>
      </div>
    </el-card>

    <el-row :gutter="12" style="margin-top: 12px">
      <el-col v-for="col in COLUMNS" :key="col.key" :span="8">
        <el-card>
          <template #header>
            <span :class="['col-title', col.key]">{{ col.label }}</span>
            <el-tag size="small" style="margin-left: 8px">{{ grouped[col.key].length }}</el-tag>
          </template>
          <div class="cards">
            <el-card v-for="t in grouped[col.key]" :key="t.id" shadow="hover" class="task-card">
              <div class="task-title">
                {{ t.title }}
                <el-tag v-if="t.source === 'auto'" size="small" type="info" effect="plain" class="src-tag">自动</el-tag>
                <el-tag v-if="t.manual_override" size="small" type="warning" effect="plain" class="src-tag">人工调整</el-tag>
              </div>
              <div class="task-foot">
                <el-input
                  v-model="t.assignee"
                  size="small"
                  placeholder="负责人"
                  style="width: 120px"
                  @change="(v) => updateTask(t, { assignee: v })"
                />
                <el-button v-if="col.next" size="small" type="primary" @click="advance(t, col.next)">
                  {{ col.next === 'doing' ? '开始' : '完成' }}
                </el-button>
              </div>
              <div v-if="t.due_date" class="due">截止：{{ t.due_date }}</div>
            </el-card>
            <div v-if="!grouped[col.key].length" class="empty">暂无任务</div>
          </div>
        </el-card>
      </el-col>
    </el-row>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../../api/request'

const projects = ref([])
const pid = ref(null)
const tasks = ref([])
const genLoading = ref(false)
let refreshTimer = null

const COLUMNS = [
  { key: 'todo', label: '待办', next: 'doing' },
  { key: 'doing', label: '进行中', next: 'done' },
  { key: 'done', label: '已完成', next: null },
]

const grouped = computed(() => {
  const g = { todo: [], doing: [], done: [] }
  tasks.value.forEach((t) => {
    const s = COLUMNS.some((c) => c.key === t.status) ? t.status : 'todo'
    g[s].push(t)
  })
  return g
})

async function loadProjects() {
  // 任务看板基于已抽取的要求：仅显示有招标文档且已抽到要求的项目
  const data = await request.get('/projects', { params: { page_size: 100, has_tender_doc: true, has_requirements: true } })
  projects.value = data.items
}

function onProjectChange() {
  tasks.value = []
  load()
}

async function load() {
  if (!pid.value) return
  const data = await request.get('/tasks', { params: { project_id: pid.value } })
  tasks.value = Array.isArray(data) ? data : data.items || []
}

async function generate() {
  genLoading.value = true
  try {
    await request.post(`/projects/${pid.value}/tasks/generate`)
    ElMessage.success('任务生成完成')
    load()
  } finally {
    genLoading.value = false
  }
}

async function updateTask(t, patch) {
  await request.patch(`/tasks/${t.id}`, patch)
  ElMessage.success('已更新')
  load()
}

function advance(t, next) {
  updateTask(t, { status: next })
}

onMounted(() => {
  loadProjects()
  // 自查在后台完成任务后，看板自动刷新
  refreshTimer = setInterval(() => {
    if (pid.value && !genLoading.value) load()
  }, 10000)
})
onUnmounted(() => clearInterval(refreshTimer))
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 0; align-items: center; }
.hint { color: #909399; font-size: 12px; }
.src-tag { margin-left: 6px; }
.col-title { font-weight: 600; }
.col-title.todo { color: #909399; }
.col-title.doing { color: #e6a23c; }
.col-title.done { color: #67c23a; }
.cards { display: flex; flex-direction: column; gap: 10px; min-height: 120px; }
.task-card :deep(.el-card__body) { padding: 12px; }
.task-title { font-weight: 600; margin-bottom: 8px; }
.task-foot { display: flex; gap: 8px; align-items: center; justify-content: space-between; }
.due { color: #909399; font-size: 12px; margin-top: 6px; }
.empty { color: #c0c4cc; text-align: center; padding: 24px 0; }
</style>
