<template>
  <div>
    <el-alert
      title="评测运行说明"
      type="info"
      description="评测执行由后端脚本触发：POST /eval/extract/run {dataset_id, predicted} 返回 precision/recall/f1 等指标。本页面提供数据集与评测历史的管理视图，并展示 Agent 工具调用与 AI 成本的真实运行指标。"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
    />
    <el-card>
      <div class="toolbar">
        <el-button type="primary" @click="load">刷新</el-button>
        <el-button type="success" @click="dialog = true">创建数据集</el-button>
      </div>
      <el-table :data="datasets" v-loading="loading">
        <el-table-column prop="id" label="ID" width="80" />
        <el-table-column prop="name" label="数据集名称" min-width="200" />
        <el-table-column label="指标类型" width="140">
          <template #default="{ row }"><el-tag size="small">{{ METRICS[row.metric_type] || row.metric_type }}</el-tag></template>
        </el-table-column>
        <el-table-column label="样本数" width="100">
          <template #default="{ row }">{{ Array.isArray(row.items) ? row.items.length : row.item_count ?? '-' }}</template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="180">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 12px" header="评测历史">
      <el-table :data="runs" v-loading="runsLoading">
        <el-table-column prop="id" label="ID" width="80" />
        <el-table-column prop="dataset_id" label="数据集ID" width="100" />
        <el-table-column label="评测指标" min-width="320">
          <template #default="{ row }">
            <el-tooltip :content="fmtMetrics(row.metrics)" placement="top">
              <span class="metrics">{{ fmtMetrics(row.metrics) }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="运行时间" width="180">
          <template #default="{ row }">{{ fmtTime(row.created_at || row.run_at) }}</template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 12px" header="扩展评测指标（后端 API）">
      <div class="ext-tags">
        <el-tag v-for="item in EXT_METRICS" :key="item.type" size="small">{{ item.label }}</el-tag>
      </div>
      <div class="ext-help">
        商机 `/eval/opportunity/run`、评分 `/eval/score/run`、问答 `/eval/qa/run`、性能 `/eval/performance/run`、
        人工 `/eval/human/run`、Prompt A/B `/eval/ab/run`、模型对比 `/eval/model-compare/run`
      </div>
    </el-card>

    <el-card style="margin-top: 12px" header="内置标注集（一键运行）">
      <el-table :data="benchmarks" v-loading="benchLoading" size="small">
        <el-table-column prop="title" label="标注集" min-width="220" />
        <el-table-column label="指标类型" width="130">
          <template #default="{ row }"><el-tag size="small">{{ METRIC_LABELS[row.metric_type] || row.metric_type }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="record_count" label="标注条数" width="100" />
        <el-table-column prop="source" label="来源" width="130" />
        <el-table-column label="操作" width="120">
          <template #default="{ row }">
            <el-button link type="primary" :loading="benchRunning === row.name" @click="runBenchmark(row)">运行评测</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-alert
        v-if="lastBench"
        :title="`${lastBench.title} 运行完成（run_id=${lastBench.run_id}）`"
        :description="fmtBenchMetrics(lastBench.metrics)"
        type="success"
        :closable="false"
        show-icon
        style="margin-top: 10px"
      />
    </el-card>

    <el-card style="margin-top: 12px" header="Agent 运行指标（真实调用数据）">
      <el-row :gutter="16" v-loading="agentLoading">
        <el-col :span="6"><el-statistic title="工具调用总次数" :value="agent.total_calls || 0" /></el-col>
        <el-col :span="6"><el-statistic title="工具调用成功率" :value="pct(agent.success_rate)" suffix="%" /></el-col>
        <el-col :span="6"><el-statistic title="平均工具耗时" :value="agent.avg_latency_ms || 0" suffix="ms" /></el-col>
        <el-col :span="6"><el-statistic title="任务完成率" :value="pct(agent.tasks?.completion_rate)" :suffix="`%（${agent.tasks?.done || 0}/${agent.tasks?.total || 0}）`" /></el-col>
      </el-row>
      <el-table :data="agent.by_tool || []" size="small" style="margin-top: 10px">
        <el-table-column prop="server" label="MCP Server" width="150" />
        <el-table-column prop="tool" label="工具" min-width="240" />
        <el-table-column prop="calls" label="调用次数" width="100" />
        <el-table-column label="成功率" width="100">
          <template #default="{ row }">{{ pct(row.success_rate) }}%</template>
        </el-table-column>
        <el-table-column prop="avg_latency_ms" label="平均耗时(ms)" width="120" />
      </el-table>
    </el-card>

    <el-card style="margin-top: 12px" header="AI 调用成本报表（model-gateway）">
      <el-row :gutter="16" v-loading="costLoading">
        <el-col :span="8"><el-statistic title="调用总次数" :value="cost.total || 0" /></el-col>
        <el-col :span="8"><el-statistic title="消耗 Token（估算）" :value="cost.total_tokens || 0" /></el-col>
        <el-col :span="8"><el-statistic title="预估成本（元）" :value="cost.total_cost || 0" :precision="4" /></el-col>
      </el-row>
      <el-table :data="cost.groups || []" size="small" style="margin-top: 10px">
        <el-table-column prop="scene" label="场景" width="130" />
        <el-table-column prop="model" label="模型" min-width="150" />
        <el-table-column prop="calls" label="调用" width="80" />
        <el-table-column label="成功率" width="90">
          <template #default="{ row }">{{ pct(row.success_rate) }}%</template>
        </el-table-column>
        <el-table-column prop="avg_latency_ms" label="平均耗时(ms)" width="120" />
        <el-table-column prop="prompt_tokens" label="输入Token" width="110" />
        <el-table-column prop="completion_tokens" label="输出Token" width="110" />
        <el-table-column prop="estimated_cost" label="成本(元)" width="100" />
      </el-table>
    </el-card>
  </div>

  <el-dialog v-model="dialog" title="创建评测数据集" width="560px">
    <el-form :model="form" label-width="90px">
      <el-form-item label="名称" required><el-input v-model="form.name" placeholder="如 抽取评测集-第一批" /></el-form-item>
      <el-form-item label="指标类型">
        <el-select v-model="form.metric_type" style="width: 200px">
          <el-option v-for="(label, key) in METRICS" :key="key" :label="label" :value="key" />
        </el-select>
      </el-form-item>
      <el-form-item label="样本数据">
        <el-input v-model="form.itemsText" type="textarea" :rows="6" placeholder='JSON数组，如 [{"input":"...","expected":...}]（留空创建空数据集）' />
      </el-form-item>
      <el-form-item label="说明"><el-input v-model="form.description" type="textarea" :rows="2" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="dialog = false">取消</el-button>
      <el-button type="primary" :loading="creating" @click="create">创建</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { evRequest, gwRequest } from '../../api/extra'
import request from '../../api/request'

const datasets = ref([])
const runs = ref([])
const loading = ref(false)
const runsLoading = ref(false)
const dialog = ref(false)
const creating = ref(false)
const agent = ref({ total_calls: 0, success_rate: 0, avg_latency_ms: 0, by_tool: [], tasks: {} })
const agentLoading = ref(false)
const cost = ref({ total: 0, total_tokens: 0, total_cost: 0, groups: [] })
const costLoading = ref(false)
const benchmarks = ref([])
const benchLoading = ref(false)
const benchRunning = ref('')
const lastBench = ref(null)
const form = reactive({ name: '', metric_type: 'extract', itemsText: '', description: '' })

const pct = (v) => Math.round((Number(v) || 0) * 100)

const METRICS = { extract: '信息抽取', check: '符合性判定', score: '评分测算' }
const METRIC_LABELS = {
  extract: '信息抽取',
  judge: '符合性判定',
  agent: 'Agent 评测',
  opportunity: '商机 Top-K',
  score: '评分误差',
  qa: '问答 Hit@5',
  performance: '性能耗时',
  human: '人工评分',
  ab: 'Prompt A/B',
  model_compare: '模型对比',
}
const EXT_METRICS = [
  { type: 'opportunity', label: '商机 Top-K' },
  { type: 'score', label: '评分误差' },
  { type: 'qa', label: '问答 Hit@5' },
  { type: 'performance', label: '性能耗时' },
  { type: 'human', label: '人工评分' },
  { type: 'ab', label: 'Prompt A/B' },
  { type: 'model_compare', label: '模型对比' },
]

const fmtMetrics = (m) => (m == null ? '-' : typeof m === 'object' ? JSON.stringify(m) : String(m))
const fmtTime = (t) => (t ? new Date(t).toLocaleString('zh-CN') : '-')

async function load() {
  loading.value = true
  try {
    const data = await evRequest.get('/datasets')
    datasets.value = Array.isArray(data) ? data : data.items || []
  } finally {
    loading.value = false
  }
}

async function loadRuns() {
  runsLoading.value = true
  try {
    const data = await evRequest.get('/eval/runs')
    runs.value = Array.isArray(data) ? data : data.items || []
  } finally {
    runsLoading.value = false
  }
}

async function create() {
  if (!form.name) return ElMessage.warning('请填写数据集名称')
  let items = []
  if (form.itemsText.trim()) {
    try {
      items = JSON.parse(form.itemsText)
    } catch {
      return ElMessage.warning('样本数据JSON格式不正确')
    }
    if (!Array.isArray(items)) return ElMessage.warning('样本数据必须是JSON数组')
  }
  creating.value = true
  try {
    await evRequest.post('/datasets', { name: form.name, metric_type: form.metric_type, items, description: form.description })
    ElMessage.success('数据集创建成功')
    dialog.value = false
    Object.assign(form, { name: '', metric_type: 'extract', itemsText: '', description: '' })
    load()
  } finally {
    creating.value = false
  }
}

onMounted(() => {
  load()
  loadRuns()
  loadBenchmarks()
  loadAgentStats()
  loadCost()
})

async function loadBenchmarks() {
  benchLoading.value = true
  try {
    const data = await evRequest.get('/eval/benchmarks')
    benchmarks.value = Array.isArray(data) ? data : data.items || []
  } catch {
    /* 评测中台未启动时静默 */
  } finally {
    benchLoading.value = false
  }
}

async function runBenchmark(row) {
  benchRunning.value = row.name
  try {
    const data = await evRequest.post(`/eval/benchmarks/${row.name}/run`)
    lastBench.value = { title: row.title, run_id: data.run_id, metrics: data.metrics }
    ElMessage.success(`${row.title} 运行完成`)
    loadRuns()
  } catch (e) {
    ElMessage.error(e?.detail || '运行失败')
  } finally {
    benchRunning.value = ''
  }
}

function fmtBenchMetrics(metrics) {
  if (!metrics) return ''
  return Object.entries(metrics)
    .filter(([key]) => key !== 'metric_type')
    .map(([key, value]) => `${key}=${typeof value === 'object' ? JSON.stringify(value) : value}`)
    .join('，')
}

async function loadAgentStats() {
  agentLoading.value = true
  try {
    agent.value = await request.get('/agent/stats')
  } catch {
    /* 指标不可用时不阻塞页面 */
  } finally {
    agentLoading.value = false
  }
}

async function loadCost() {
  costLoading.value = true
  try {
    cost.value = await gwRequest.get('/calls/stats')
  } catch {
    /* 网关未启动时静默 */
  } finally {
    costLoading.value = false
  }
}
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; }
.metrics { display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ext-tags { display: flex; gap: 8px; flex-wrap: wrap; }
.ext-help { color: #909399; font-size: 12px; margin-top: 8px; }
</style>
