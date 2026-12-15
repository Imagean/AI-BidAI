<template>
  <el-alert v-if="summaryText" :title="summaryText" type="info" :closable="false" show-icon style="margin-bottom: 12px" />
  <el-card>
    <div class="toolbar">
      <el-button type="success" @click="dialog = true">导入中标数据</el-button>
      <el-button @click="load">刷新</el-button>
    </div>
    <el-table :data="items" v-loading="loading">
      <el-table-column label="中标单位" min-width="220" show-overflow-tooltip>
        <template #default="{ row }">
          <el-button link type="primary" @click="openProfile(row.winner)">{{ row.winner }}</el-button>
        </template>
      </el-table-column>
      <el-table-column prop="count" label="中标次数" width="110" />
      <el-table-column label="标注" width="100">
        <template #default="{ row }">
          <el-tag v-if="row.is_demo" type="warning" size="small">演示数据</el-tag>
          <span v-else>-</span>
        </template>
      </el-table-column>
      <el-table-column label="中标金额" min-width="300">
        <template #default="{ row }">
          <el-tag v-for="(a, i) in row.amounts || []" :key="i" size="small" type="warning" effect="plain" style="margin-right: 6px">{{ a }}</el-tag>
          <span v-if="!row.amounts?.length">-</span>
        </template>
      </el-table-column>
    </el-table>
  </el-card>

  <el-row :gutter="16" style="margin-top: 16px">
    <el-col :span="8"><el-card><el-statistic title="中标记录总量" :value="win.total_records || 0" /></el-card></el-col>
    <el-col :span="8"><el-card><el-statistic title="覆盖行业数" :value="(win.by_industry || []).length" /></el-card></el-col>
    <el-col :span="8"><el-card><el-statistic title="头部单位集中度（Top1 份额）" :value="topShare" suffix="%" /></el-card></el-col>
  </el-row>

  <el-card style="margin-top: 16px" header="行业分布（中标结构）" v-loading="winLoading">
    <el-table :data="win.by_industry || []" size="small">
      <el-table-column prop="industry" label="行业" min-width="160" />
      <el-table-column prop="count" label="中标记录" width="110" />
      <el-table-column label="份额" min-width="220">
        <template #default="{ row }">
          <el-progress :percentage="Math.round((row.share || 0) * 100)" :stroke-width="12" />
        </template>
      </el-table-column>
      <el-table-column prop="winner_count" label="涉及单位" width="110" />
      <el-table-column prop="amount_sum_wan" label="中标金额合计(万元)" width="170" />
    </el-table>
  </el-card>

  <el-row :gutter="16" style="margin-top: 16px">
    <el-col :span="12">
      <el-card header="金额区间分布">
        <el-table :data="win.by_amount_band || []" size="small">
          <el-table-column prop="band" label="金额区间" min-width="130" />
          <el-table-column prop="count" label="记录" width="80" />
          <el-table-column label="份额" min-width="160">
            <template #default="{ row }">
              <el-progress :percentage="Math.round((row.share || 0) * 100)" :stroke-width="10" />
            </template>
          </el-table-column>
          <el-table-column prop="winner_count" label="单位数" width="90" />
        </el-table>
      </el-card>
    </el-col>
    <el-col :span="12">
      <el-card header="头部中标单位（Top10）">
        <el-table :data="win.top_winners || []" size="small">
          <el-table-column prop="winner" label="单位" min-width="200" show-overflow-tooltip />
          <el-table-column prop="count" label="中标次数" width="100" />
          <el-table-column label="份额" width="90">
            <template #default="{ row }">{{ Math.round((row.share || 0) * 100) }}%</template>
          </el-table-column>
        </el-table>
      </el-card>
    </el-col>
  </el-row>

  <el-card style="margin-top: 16px" header="本次项目竞情简报">
    <div class="toolbar">
      <el-select v-model="briefPid" placeholder="选择项目" style="width: 280px" filterable>
        <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
      </el-select>
      <el-button type="primary" :disabled="!briefPid" :loading="briefLoading" @click="loadBrief">生成简报</el-button>
    </div>
    <template v-if="brief">
      <el-alert :title="brief.summary" type="warning" :closable="false" show-icon style="margin-bottom: 10px" />
      <el-row :gutter="12">
        <el-col :span="12">
          <div class="sub-title">同行业主要对手</div>
          <el-table :data="brief.peer_winners || []" size="small" max-height="220">
            <el-table-column prop="winner" label="单位" min-width="180" show-overflow-tooltip />
            <el-table-column prop="count" label="中标次数" width="100" />
            <el-table-column label="平均报价(万元)" width="140">
              <template #default="{ row }">{{ row.avg_amount_wan ?? '-' }}</template>
            </el-table-column>
          </el-table>
        </el-col>
        <el-col :span="12">
          <div class="sub-title">同行业报价区间分布</div>
          <el-table :data="brief.peer_amount_bands || []" size="small">
            <el-table-column prop="band" label="金额区间" min-width="140" />
            <el-table-column prop="count" label="记录数" width="100" />
          </el-table>
        </el-col>
      </el-row>
    </template>
  </el-card>

  <el-dialog v-model="profileDialog" :title="profile ? `竞对画像：${profile.winner}` : '竞对画像'" width="820px">
    <div v-if="profile" v-loading="profileLoading">
      <el-alert :title="profile.summary" type="info" :closable="false" show-icon style="margin-bottom: 12px" />
      <el-row :gutter="12" style="margin-bottom: 12px">
        <el-col :span="6"><el-statistic title="中标次数" :value="profile.count || 0" /></el-col>
        <el-col :span="6"><el-statistic title="平均报价(万元)" :value="profile.amount_avg_wan || 0" :precision="1" /></el-col>
        <el-col :span="6"><el-statistic title="最低报价(万元)" :value="profile.amount_min_wan || 0" :precision="1" /></el-col>
        <el-col :span="6"><el-statistic title="最高报价(万元)" :value="profile.amount_max_wan || 0" :precision="1" /></el-col>
      </el-row>
      <el-table :data="profile.awards || []" size="small" max-height="300">
        <el-table-column prop="project_name" label="项目" min-width="240" show-overflow-tooltip />
        <el-table-column prop="amount" label="金额" width="130" />
        <el-table-column prop="industry" label="行业" width="110" />
        <el-table-column prop="region" label="地区" width="100" />
        <el-table-column label="标注" width="100">
          <template #default="{ row }">
            <el-tag v-if="row.is_demo" type="warning" size="small">演示数据</el-tag>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column prop="award_date" label="中标日期" width="120" />
      </el-table>
    </div>
  </el-dialog>

  <el-dialog v-model="dialog" title="导入中标数据（JSON数组）" width="560px">
    <el-alert
      title='粘贴JSON数组，元素字段示例：{"winner":"某公司","project":"某项目","amount":"320万元","date":"2025-06-01"}'
      type="info"
      :closable="false"
      style="margin-bottom: 10px"
    />
    <el-input v-model="jsonText" type="textarea" :rows="10" placeholder='[{"winner":"...","project":"...","amount":"..."}]' />
    <template #footer>
      <el-button @click="dialog = false">取消</el-button>
      <el-button type="primary" :loading="importing" @click="doImport">导入</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const items = ref([])
const loading = ref(false)
const dialog = ref(false)
const importing = ref(false)
const jsonText = ref('')
const win = ref({ total_records: 0, by_industry: [], by_amount_band: [], top_winners: [] })
const winLoading = ref(false)
const summaryText = ref('')
const profileDialog = ref(false)
const profile = ref(null)
const profileLoading = ref(false)
const projects = ref([])
const briefPid = ref(null)
const brief = ref(null)
const briefLoading = ref(false)

const topShare = computed(() => Math.round(((win.value.top_winners?.[0]?.share) || 0) * 100))

async function loadWinrate() {
  winLoading.value = true
  try {
    win.value = await request.get('/competitors/winrate')
  } finally {
    winLoading.value = false
  }
}

async function load() {
  loading.value = true
  try {
    const data = await request.get('/competitors/summary')
    items.value = data.competitors || []
    summaryText.value = data.summary_text || ''
  } finally {
    loading.value = false
  }
  loadWinrate()
}

async function loadProjects() {
  const data = await request.get('/projects', { params: { page_size: 100 } })
  projects.value = data.items
}

async function openProfile(winner) {
  profileDialog.value = true
  profileLoading.value = true
  try {
    profile.value = await request.get(`/competitors/${encodeURIComponent(winner)}`)
  } finally {
    profileLoading.value = false
  }
}

async function loadBrief() {
  briefLoading.value = true
  try {
    brief.value = await request.get(`/projects/${briefPid.value}/competitor-brief`)
  } finally {
    briefLoading.value = false
  }
}

async function doImport() {
  let list
  try {
    list = JSON.parse(jsonText.value)
  } catch {
    return ElMessage.warning('JSON格式不正确')
  }
  if (!Array.isArray(list) || !list.length) return ElMessage.warning('请粘贴非空的JSON数组')
  importing.value = true
  try {
    await request.post('/awards/import', list)
    ElMessage.success(`已导入 ${list.length} 条中标数据`)
    dialog.value = false
    jsonText.value = ''
    load()
  } finally {
    importing.value = false
  }
}

onMounted(async () => {
  await loadProjects()
  load()
})
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; }
.sub-title { font-weight: 600; margin-bottom: 8px; }
</style>
