<template>
  <div>
    <el-row :gutter="16">
      <el-col :span="8"><el-card><el-statistic title="招标项目" :value="stats.projects" /></el-card></el-col>
      <el-col :span="8"><el-card><el-statistic title="商机公告" :value="stats.announcements" /></el-card></el-col>
      <el-col :span="8"><el-card><el-statistic title="30天内截止节点" :value="stats.events" /></el-card></el-col>
    </el-row>
    <el-card style="margin-top: 16px">
      <template #header>近期截止节点</template>
      <el-table :data="events" size="small">
        <el-table-column prop="event_name" label="节点" />
        <el-table-column prop="event_time" label="时间" :formatter="fmtTime" width="200" />
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import request from '../api/request'

const stats = ref({ projects: 0, announcements: 0, events: 0 })
const events = ref([])

function fmtTime(row) {
  return row.event_time ? new Date(row.event_time).toLocaleString('zh-CN') : '-'
}

onMounted(async () => {
  const [projects, announcements, cal] = await Promise.all([
    request.get('/projects', { params: { page_size: 1 } }),
    request.get('/announcements', { params: { page_size: 1 } }),
    request.get('/calendar', { params: { upcoming_days: 30 } }),
  ])
  stats.value.projects = projects.total
  stats.value.announcements = announcements.total
  events.value = cal
  stats.value.events = cal.length
})
</script>
