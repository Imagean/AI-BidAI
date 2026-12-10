<template>
  <el-card>
    <template #header>
      <div class="head">
        <span>未来 {{ days }} 天投标节点</span>
        <div class="actions">
          <el-select v-model="days" size="small" style="width: 110px" @change="load">
            <el-option label="30 天" :value="30" />
            <el-option label="60 天" :value="60" />
            <el-option label="90 天" :value="90" />
          </el-select>
          <el-button size="small" type="primary" @click="openCreate">新增节点</el-button>
        </div>
      </div>
    </template>
    <el-empty v-if="!events.length" description="近期没有截止节点" />
    <el-timeline v-else>
      <el-timeline-item
        v-for="e in events"
        :key="e.id"
        :timestamp="fmtTime(e.event_time)"
        :type="TYPE[e.event_type]?.type || 'primary'"
      >
        <div class="event-line">
          <el-tag size="small" :type="TYPE[e.event_type]?.type || 'info'">{{ TYPE[e.event_type]?.label || e.event_type }}</el-tag>
          <span class="name">{{ e.event_name }}</span>
          <el-tag v-if="countdown(e.event_time)" size="small" :type="countdown(e.event_time).urgent ? 'danger' : 'warning'" effect="plain">
            {{ countdown(e.event_time).text }}
          </el-tag>
          <el-button link type="danger" size="small" @click="remove(e)">删除</el-button>
        </div>
      </el-timeline-item>
    </el-timeline>
  </el-card>

  <el-dialog v-model="dialog" title="新增投标节点" width="500px">
    <el-form label-width="90px">
      <el-form-item label="项目" required>
        <el-select v-model="form.project_id" filterable style="width: 100%">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
      </el-form-item>
      <el-form-item label="节点类型">
        <el-select v-model="form.event_type" style="width: 160px">
          <el-option v-for="(cfg, key) in TYPE" :key="key" :label="cfg.label" :value="key" />
        </el-select>
      </el-form-item>
      <el-form-item label="节点名称" required>
        <el-input v-model="form.event_name" placeholder="如 答疑截止、开标" />
      </el-form-item>
      <el-form-item label="时间" required>
        <el-date-picker v-model="form.event_time" type="datetime" value-format="YYYY-MM-DDTHH:mm:ss" style="width: 100%" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="dialog = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="create">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const events = ref([])
const projects = ref([])
const days = ref(60)
const dialog = ref(false)
const saving = ref(false)
const form = reactive({ project_id: null, event_type: 'custom', event_name: '', event_time: '' })

const TYPE = {
  clarify: { label: '答疑截止', type: 'warning' },
  submit: { label: '递交截止', type: 'danger' },
  open: { label: '开标', type: 'primary' },
  custom: { label: '自定义', type: 'info' },
}

const fmtTime = (t) => (t ? new Date(t).toLocaleString('zh-CN') : '-')

function countdown(time) {
  if (!time) return null
  const diff = new Date(time).getTime() - Date.now()
  if (diff <= 0) return { text: '已过期', urgent: true }
  const hours = Math.floor(diff / 3600000)
  const text = hours >= 24 ? `剩 ${Math.floor(hours / 24)} 天 ${hours % 24} 小时` : `剩 ${hours} 小时 ${Math.floor((diff % 3600000) / 60000)} 分`
  return { text, urgent: hours < 72 }
}

async function load() {
  events.value = await request.get('/calendar', { params: { upcoming_days: days.value } })
}

async function loadProjects() {
  const data = await request.get('/projects', { params: { page_size: 100 } })
  projects.value = data.items
}

function openCreate() {
  Object.assign(form, { project_id: projects.value[0]?.id || null, event_type: 'custom', event_name: '', event_time: '' })
  dialog.value = true
}

async function create() {
  if (!form.project_id || !form.event_name || !form.event_time) return ElMessage.warning('请填写项目、名称和时间')
  saving.value = true
  try {
    await request.post('/calendar/events', form)
    ElMessage.success('节点已新增')
    dialog.value = false
    load()
  } finally {
    saving.value = false
  }
}

async function remove(event) {
  await request.delete(`/calendar/${event.id}`)
  ElMessage.success('节点已删除')
  load()
}

onMounted(async () => {
  await loadProjects()
  await load()
})
</script>

<style scoped>
.head { display: flex; justify-content: space-between; align-items: center; }
.actions { display: flex; gap: 8px; }
.event-line { display: flex; align-items: center; gap: 8px; }
.name { flex: 1; }
</style>
