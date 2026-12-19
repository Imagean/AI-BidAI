<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="pid" placeholder="选择项目" style="width: 260px" filterable @change="onProjectChange">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
        <el-input v-model="name" placeholder="评分模型名称" style="width: 220px" />
        <el-button type="primary" :disabled="!pid" @click="saveModel">保存模型</el-button>
        <el-button type="warning" :disabled="!pid" :loading="calcLoading" @click="calc">测算</el-button>
      </div>

      <el-button type="success" size="small" :disabled="!pid" @click="addItem">添加评分项</el-button>
      <el-button type="primary" plain size="small" :disabled="!pid" :loading="extracting" @click="extractModel">
        从招标文件抽取评分项
      </el-button>
      <el-button size="small" :disabled="!pid" :loading="templating" @click="applyTemplate">套用评分模板</el-button>
      <el-table :data="items" style="margin-top: 10px">
        <el-table-column label="评分项名称" min-width="180">
          <template #default="{ row }"><el-input v-model="row.item_name" placeholder="如 技术方案" /></template>
        </el-table-column>
        <el-table-column label="满分" width="130">
          <template #default="{ row }"><el-input-number v-model="row.max_score" :min="0" :max="10000" style="width: 110px" /></template>
        </el-table-column>
        <el-table-column label="类型" width="150">
          <template #default="{ row }">
            <el-select v-model="row.score_type" style="width: 130px">
              <el-option label="客观分" value="objective" />
              <el-option label="主观分" value="subjective" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="规则JSON" min-width="300">
          <template #default="{ row }">
            <el-input v-model="row.rule_json" type="textarea" :rows="2" placeholder='如 {"metric":"performance_count","threshold":3}' />
          </template>
        </el-table-column>
        <el-table-column label="操作" width="80">
          <template #default="{ $index }">
            <el-button size="small" type="danger" @click="items.splice($index, 1)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <template v-if="result">
      <el-card style="margin-top: 12px">
        <div class="score-range">
          <span class="num">{{ result.total ?? '-' }}</span>
          <span class="dash">/</span>
          <span class="num">{{ result.total_max }}</span>
          <span class="unit">分</span>
        </div>
        <div class="hint">预估得分（基于当前评分模型与投标资料测算，主观项为占位估值）</div>
      </el-card>

      <el-card style="margin-top: 12px" header="得分明细">
        <el-table :data="result.detail || []">
          <el-table-column prop="item_name" label="评分项" min-width="160" />
          <el-table-column prop="max_score" label="满分" width="90" />
          <el-table-column label="预计得分" width="130">
            <template #default="{ row }">
              <span v-if="row.est_range">{{ row.est_range[0] }} ~ {{ row.est_range[1] }}</span>
              <span v-else>{{ row.got }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="note" label="说明" min-width="240" show-overflow-tooltip />
        </el-table>
      </el-card>

      <el-card v-if="result.lost_points?.length" style="margin-top: 12px" header="失分与提分建议">
        <el-alert v-for="(lp, i) in result.lost_points" :key="i" :title="lp.suggestion || lp" type="warning" :closable="false" style="margin-bottom: 8px" show-icon />
      </el-card>

      <el-card style="margin-top: 12px" header="策略方案对比（不同报价/联合体策略下的得分模拟）">
        <div class="toolbar">
          <el-input v-model="scenarioName" placeholder="方案名称（如 联合体策略）" style="width: 200px" :disabled="!result" />
          <el-button type="primary" size="small" :disabled="!result || !scenarioName" :loading="scenarioSaving" @click="saveScenario">
            基于本次测算新建方案
          </el-button>
        </div>
        <el-table :data="result.detail || []" size="small" style="margin-bottom: 10px">
          <el-table-column prop="item_name" label="评分项" min-width="160" />
          <el-table-column label="得分调整 Δ" width="150">
            <template #default="{ row }">
              <el-input-number v-model="row.delta" :min="-100" :max="100" size="small" style="width: 130px" />
            </template>
          </el-table-column>
          <el-table-column prop="got" label="当前得分" width="100" />
        </el-table>
        <el-table v-if="scenarios.length" :data="scenarios" size="small">
          <el-table-column prop="name" label="方案" min-width="140" />
          <el-table-column prop="total" label="方案得分" width="100" />
          <el-table-column prop="total_max" label="满分" width="80" />
          <el-table-column label="相对基准" width="110">
            <template #default="{ row }">
              <span :style="{ color: row.delta >= 0 ? '#67c23a' : '#f56c6c' }">{{ row.delta >= 0 ? '+' : '' }}{{ row.delta }}</span>
            </template>
          </el-table-column>
          <el-table-column label="调整项" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">
              {{ (row.adjustments || []).map((a) => `${a.item_name}${a.delta >= 0 ? '+' : ''}${a.delta}`).join('；') }}
            </template>
          </el-table-column>
        </el-table>
      </el-card>
    </template>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../../api/request'

const projects = ref([])
const pid = ref(null)
const name = ref('')
const items = ref([])
const calcLoading = ref(false)
const extracting = ref(false)
const templating = ref(false)
const result = ref(null)
const scenarioName = ref('')
const scenarioSaving = ref(false)
const scenarios = ref([])

async function loadScenarios() {
  if (!pid.value) return
  try {
    const data = await request.get(`/projects/${pid.value}/score-scenarios`)
    scenarios.value = data.items || []
  } catch {
    scenarios.value = []
  }
}

async function saveScenario() {
  const adjustments = (result.value?.detail || [])
    .filter((d) => d.delta)
    .map((d) => ({ item_name: d.item_name, delta: d.delta }))
  if (!adjustments.length) return ElMessage.warning('请至少为一个评分项设置得分调整')
  scenarioSaving.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/score-scenarios`, { name: scenarioName.value, adjustments })
    ElMessage.success(`方案已保存：${data.total} 分（相对基准 ${data.delta >= 0 ? '+' : ''}${data.delta}）`)
    scenarioName.value = ''
    loadScenarios()
  } finally {
    scenarioSaving.value = false
  }
}

async function loadProjects() {
  // 评分基于已抽取的要求：仅显示有招标文档且已抽到要求的项目
  const data = await request.get('/projects', { params: { page_size: 100, has_tender_doc: true, has_requirements: true } })
  projects.value = data.items
}

function onProjectChange() {
  items.value = []
  result.value = null
  name.value = ''
  loadCalc()
  loadScenarios()
}

async function loadCalc() {
  try {
    result.value = await request.get(`/projects/${pid.value}/score-calc`)
  } catch {
    result.value = null
  }
}

function addItem() {
  items.value.push({ item_name: '', max_score: 10, score_type: 'objective', rule_json: '' })
}

async function extractModel() {
  extracting.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/score-model/extract`, null, { timeout: 200000 })
    items.value = (data.score_items || []).map((it) => ({
      item_name: it.item_name,
      max_score: it.max_score,
      score_type: it.score_type,
      rule_json: it.rule_json,
      score_type_extra: it.score_type_extra,
    }))
    name.value = data.model_name || '评标办法自动抽取'
    ElMessage.success(`已抽取 ${data.items} 个评分项，请核对后测算`)
  } finally {
    extracting.value = false
  }
}

async function applyTemplate() {
  templating.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/score-model/apply-template`)
    items.value = (data.score_items || []).map((it) => ({
      item_name: it.item_name,
      max_score: it.max_score,
      score_type: it.score_type,
      rule_json: it.rule_json,
      score_type_extra: it.score_type_extra,
    }))
    name.value = data.model_name || '评分项模板库'
    ElMessage.success(`已套用 ${data.items} 个评分项模板，可直接测算或调整`)
  } finally {
    templating.value = false
  }
}

async function saveModel() {
  for (const it of items.value) {
    if (!it.item_name) return ElMessage.warning('请填写所有评分项名称')
    if (it.rule_json && it.rule_json.trim()) {
      try {
        JSON.parse(it.rule_json)
      } catch {
        return ElMessage.warning(`评分项「${it.item_name}」的规则JSON格式不正确`)
      }
    }
  }
  await request.put(`/projects/${pid.value}/score-model`, {
    name: name.value || '默认评分模型',
    items: items.value.map((it) => ({ item_name: it.item_name, max_score: it.max_score, score_type: it.score_type, rule_json: it.rule_json || '' })),
  })
  ElMessage.success('评分模型已保存')
}

async function calc() {
  calcLoading.value = true
  try {
    result.value = await request.post(`/projects/${pid.value}/score-calc`, null, { timeout: 300000 })
    ElMessage.success('测算完成')
    loadScenarios()
  } finally {
    calcLoading.value = false
  }
}

onMounted(loadProjects)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; align-items: center; }
.score-range { text-align: center; }
.num { font-size: 44px; font-weight: 700; color: #409eff; }
.dash { font-size: 32px; color: #909399; margin: 0 12px; }
.unit { font-size: 20px; color: #606266; margin-left: 6px; }
.hint { text-align: center; color: #909399; font-size: 13px; margin-top: 6px; }
</style>
