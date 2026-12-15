<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="pid" placeholder="选择项目" style="width: 260px" filterable @change="onProjectChange">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
        <el-select v-model="uploadType" style="width: 130px">
          <el-option label="招标文件" value="tender_doc" />
          <el-option label="答疑文件" value="clarification" />
          <el-option label="附件" value="attachment" />
        </el-select>
        <el-upload :show-file-list="false" accept=".pdf,.docx" :disabled="!pid" :http-request="doUpload">
          <el-button type="success" :disabled="!pid">上传文件</el-button>
        </el-upload>
        <el-select v-model="fileId" placeholder="选择已上传文件" style="width: 240px">
          <el-option v-for="f in files" :key="f.id" :label="fileLabel(f)" :value="f.id" />
        </el-select>
        <el-button type="primary" :disabled="!fileId" :loading="parsing" @click="parseFile">解析文档</el-button>
        <el-button type="warning" :disabled="!fileId" :loading="extracting" @click="extract">抽取要求</el-button>
        <el-button type="danger" :disabled="!pid" :loading="detecting" @click="detectConflicts">冲突检测</el-button>
      </div>
      <el-alert v-if="!pid" title="请先选择招标项目，再上传招标文件进行解析与要求抽取" type="info" :closable="false" />
      <div v-else-if="review" class="review">
        <el-tag :type="RISK[review.risk_key || review.risk_level]?.type || 'info'" effect="dark" style="margin-right: 10px">
          {{ RISK[review.risk_key || review.risk_level]?.label || review.risk_label || review.risk_level }}
        </el-tag>
        <span class="review-num">实质条款 {{ review.star_count ?? 0 }} / 共 {{ review.total_requirements ?? 0 }} 条</span>
        <el-tag v-for="(v, k) in review.category_counts" :key="k" type="info" size="small" style="margin-left: 6px">
          {{ catText(k) }} {{ v }}
        </el-tag>
        <div class="advice">{{ review.suggestion || '暂无' }}</div>
      </div>
    </el-card>

    <el-card v-if="files.length" style="margin-top: 12px" header="项目文件（含答疑合并版本）">
      <el-table :data="files" size="small">
        <el-table-column prop="name" label="文件名" min-width="260" show-overflow-tooltip />
        <el-table-column label="类型" width="110">
          <template #default="{ row }">
            <el-tag size="small" :type="row.file_type === 'clarification' ? 'warning' : 'info'">
              {{ FILE_TYPE[row.file_type] || row.file_type }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="版本" width="80">
          <template #default="{ row }">v{{ row.version }}</template>
        </el-table-column>
        <el-table-column prop="parse_status" label="解析状态" width="100" />
        <el-table-column prop="chunks" label="切片数" width="90" />
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="fileId = row.id">选择</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card v-if="conflicts.length" style="margin-top: 12px" header="要求冲突检测（同事项前后不一致）">
      <div class="toolbar">
        <el-alert type="warning" :closable="false" show-icon style="flex: 1"
          :title="`发现 ${conflicts.length} 处要求冲突，建议向招标人发起澄清`" />
        <el-button type="primary" size="small" :loading="clarifying" @click="genClarification">生成澄清函草稿</el-button>
      </div>
      <el-table :data="conflicts" size="small">
        <el-table-column prop="topic" label="冲突主题" width="140" />
        <el-table-column label="各处表述" min-width="360">
          <template #default="{ row }">
            <div v-if="row.values?.length">
              <div v-for="(v, i) in row.values" :key="i" class="conflict-val">
                <el-tag size="small" type="info" effect="plain">{{ v.item_no }}</el-tag>
                <span class="val">{{ v.value }}</span>
                <span class="quote">{{ v.content }}</span>
              </div>
            </div>
            <span v-else>-</span>
          </template>
        </el-table-column>
        <el-table-column prop="question" label="澄清问题" min-width="300" show-overflow-tooltip />
        <el-table-column prop="source" label="来源" width="80">
          <template #default="{ row }">{{ row.source === 'llm' ? 'AI' : '规则' }}</template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 12px" header="条款要求清单">
      <div class="toolbar">
        <el-select v-model="category" placeholder="全部类别" clearable style="width: 160px" @change="loadReqs">
          <el-option v-for="(label, key) in CATS" :key="key" :label="label" :value="key" />
        </el-select>
        <el-button @click="loadReqs">刷新</el-button>
        <el-button
          type="primary"
          plain
          :disabled="!selectedUnconfirmed.length"
          :loading="batchConfirming"
          @click="confirmSelected"
        >确认选中（{{ selectedUnconfirmed.length }}）</el-button>
        <el-button
          type="success"
          :disabled="!unconfirmedCount"
          :loading="batchConfirming"
          @click="confirmAll"
        >全选确认（{{ unconfirmedCount }}）</el-button>
        <span class="hint">已确认 {{ reqs.length - unconfirmedCount }} / {{ reqs.length }}</span>
      </div>
      <el-table :data="reqs" v-loading="reqLoading" @selection-change="onSelectionChange">
        <el-table-column type="selection" width="46" :selectable="(row) => !row.confirmed" />
        <el-table-column prop="item_no" label="条目号" width="90" />
        <el-table-column label="条款性质" width="120">
          <template #default="{ row }">
            <el-tag :type="NATURE[row.clause_nature]?.type || 'info'" size="small">
              {{ NATURE[row.clause_nature]?.label || row.clause_nature }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="类别" width="110">
          <template #default="{ row }"><el-tag size="small" effect="plain">{{ catText(row.category) }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="content" label="要求内容" min-width="320" show-overflow-tooltip />
        <el-table-column prop="law_citation" label="关联法规" min-width="160" show-overflow-tooltip />
        <el-table-column prop="source_page" label="来源页" width="80" />
        <el-table-column prop="judge_type" label="判定方式" width="100" />
        <el-table-column label="置信度" width="90">
          <template #default="{ row }">{{ fmtConfidence(row.confidence) }}</template>
        </el-table-column>
        <el-table-column label="确认状态" width="100">
          <template #default="{ row }">
            <el-tag :type="row.confirmed ? 'success' : 'info'" size="small">{{ row.confirmed ? '已确认' : '待确认' }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="90">
          <template #default="{ row }">
            <el-button size="small" type="primary" :disabled="row.confirmed" @click="confirmReq(row)">确认</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="clarifyVisible" title="澄清问题函草稿" width="720px">
      <el-input v-model="clarifyDraft" type="textarea" :rows="18" />
      <template #footer>
        <el-button @click="copyClarify">复制全文</el-button>
        <el-button type="primary" @click="clarifyVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import request from '../../api/request'

const projects = ref([])
const pid = ref(null)
const files = ref([])
const uploadType = ref('tender_doc')
const fileId = ref(null)
const parsing = ref(false)
const extracting = ref(false)
const review = ref(null)
const category = ref('')
const reqs = ref([])
const reqLoading = ref(false)
const selectedRows = ref([])
const batchConfirming = ref(false)
const unconfirmedCount = computed(() => reqs.value.filter((r) => !r.confirmed).length)
const selectedUnconfirmed = computed(() => selectedRows.value.filter((r) => !r.confirmed))
const detecting = ref(false)
const conflicts = ref([])
const clarifying = ref(false)
const clarifyVisible = ref(false)
const clarifyDraft = ref('')

const NATURE = {
  star: { label: '★实质', type: 'danger' },
  star_inferred: { label: '★实质(推断)', type: 'warning' },
  normal: { label: '普通条款', type: 'info' },
}
const FILE_TYPE = { tender_doc: '招标文件', clarification: '答疑文件', attachment: '附件' }
const fileLabel = (f) => `${FILE_TYPE[f.file_type] || f.file_type} v${f.version} · ${f.name}`
// 与后端 RequirementItem.category 枚举保持一致（qualification/performance/finance/tech/formal/score）
const CATS = {
  qualification: '资质要求',
  performance: '业绩要求',
  finance: '财务要求',
  tech: '技术参数',
  formal: '形式要求',
  score: '评分项',
}
const RISK = {
  high: { label: '高风险', type: 'danger' },
  medium: { label: '中风险', type: 'warning' },
  low: { label: '低风险', type: 'success' },
}
const catText = (c) => CATS[c] || c
const fmtConfidence = (c) => (typeof c === 'number' ? `${Math.round(c * 100)}%` : c ?? '-')

async function loadProjects() {
  const data = await request.get('/projects', { params: { page_size: 100 } })
  projects.value = data.items
}

async function onProjectChange() {
  fileId.value = null
  review.value = null
  reqs.value = []
  conflicts.value = []
  loadFiles()
  loadReview()
  loadReqs()
  loadConflicts()
}

async function loadFiles() {
  if (!pid.value) return
  try {
    files.value = await request.get(`/projects/${pid.value}/files`)
  } catch {
    files.value = []
  }
}

async function loadConflicts() {
  if (!pid.value) return
  try {
    const data = await request.get(`/projects/${pid.value}/conflicts`)
    conflicts.value = data.conflicts || []
  } catch {
    conflicts.value = []
  }
}

async function detectConflicts() {
  detecting.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/conflicts/detect`, null, { timeout: 180000 })
    conflicts.value = data.conflicts || []
    ElMessage.success(data.count ? `检测完成，发现 ${data.count} 处冲突` : '检测完成，未发现冲突')
  } finally {
    detecting.value = false
  }
}

async function genClarification() {
  const questions = conflicts.value.map((c) => c.question).filter(Boolean)
  if (!questions.length) return ElMessage.warning('暂无可用的澄清问题')
  clarifying.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/clarification-draft`, { questions }, { timeout: 120000 })
    clarifyDraft.value = data.content || ''
    clarifyVisible.value = true
  } finally {
    clarifying.value = false
  }
}

function copyClarify() {
  navigator.clipboard?.writeText(clarifyDraft.value)
  ElMessage.success('已复制到剪贴板')
}

async function loadReview() {
  review.value = await request.get(`/projects/${pid.value}/quick-review`)
}

async function doUpload(opt) {
  const fd = new FormData()
  fd.append('file', opt.file)
  fd.append('file_type', uploadType.value)
  const data = await request.post(`/projects/${pid.value}/files`, fd, { timeout: 300000 })
  ElMessage.success(`上传成功（${FILE_TYPE[data.file_type] || data.file_type} v${data.version}），请点击"解析文档"`)
  await loadFiles()
  fileId.value = data.id
}

async function parseFile() {
  parsing.value = true
  try {
    const data = await request.post(`/files/${fileId.value}/parse`, null, { timeout: 600000 })
    ElMessage.success(`解析完成，共 ${data.chunks ?? 0} 个片段`)
  } finally {
    parsing.value = false
  }
}

async function extract() {
  extracting.value = true
  ElMessage.info('正在抽取要求，长文档可能需要 1~3 分钟，请勿关闭页面')
  try {
    const data = await request.post(`/files/${fileId.value}/extract`, null, { timeout: 900000 })
    ElMessage.success(`抽取完成，共 ${data.count ?? 0} 条要求`)
    loadReview()
    loadReqs()
  } finally {
    extracting.value = false
  }
}

async function loadReqs() {
  if (!pid.value) return
  reqLoading.value = true
  try {
    const data = await request.get(`/projects/${pid.value}/requirements`, { params: { category: category.value || undefined } })
    reqs.value = Array.isArray(data) ? data : data.items || []
    selectedRows.value = []
  } finally {
    reqLoading.value = false
  }
}

function onSelectionChange(rows) {
  selectedRows.value = rows
}

async function confirmSelected() {
  const ids = selectedUnconfirmed.value.map((r) => r.id)
  if (!ids.length) return
  batchConfirming.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/requirements/confirm`, { ids })
    ElMessage.success(`已确认 ${data.updated} 条要求`)
    await loadReqs()
  } finally {
    batchConfirming.value = false
  }
}

async function confirmAll() {
  if (!unconfirmedCount.value) return
  try {
    await ElMessageBox.confirm(
      `将当前筛选下 ${unconfirmedCount.value} 条待确认要求全部标记为已确认？`,
      '全选确认',
      { type: 'warning', confirmButtonText: '全部确认', cancelButtonText: '取消' }
    )
  } catch {
    return
  }
  batchConfirming.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/requirements/confirm`, {
      all: true,
      category: category.value || '',
    })
    ElMessage.success(`已确认 ${data.updated} 条要求`)
    await loadReqs()
  } finally {
    batchConfirming.value = false
  }
}

async function confirmReq(row) {
  await request.patch(`/requirements/${row.id}`, { confirmed: true })
  row.confirmed = true
  ElMessage.success('已确认')
}

onMounted(loadProjects)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; align-items: center; }
.hint { color: #909399; font-size: 12px; }
.review { line-height: 1.8; }
.review-num { margin-right: 8px; font-weight: 600; }
.advice { color: #606266; margin-top: 4px; }
.conflict-val { display: flex; gap: 8px; align-items: baseline; margin-bottom: 4px; }
.conflict-val .val { font-weight: 600; color: #f56c6c; white-space: nowrap; }
.conflict-val .quote { color: #909399; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
