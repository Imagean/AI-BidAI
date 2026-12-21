<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="pid" placeholder="选择项目" style="width: 260px" filterable @change="onProjectChange">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
        <el-select v-model="currentVersion" placeholder="草稿版本" style="width: 140px" :disabled="!versions.length" @change="loadDrafts">
          <el-option v-for="v in versions" :key="v.version" :label="`v${v.version}（${v.count} 条）`" :value="v.version" />
        </el-select>
        <el-select v-model="draftModel" placeholder="应答模型" style="width: 160px" :disabled="!pid">
          <el-option label="自动（场景路由）" value="auto" />
          <el-option label="云端模型" value="api" />
          <el-option label="微调文风模型" value="finetune" />
          <el-option label="仅模板" value="template" />
        </el-select>
        <el-button type="primary" :disabled="!pid" :loading="genLoading" @click="generate(false)">生成草稿</el-button>
        <el-button type="warning" plain :disabled="!pid" :loading="genLoading" @click="generate(true)">生成新版本</el-button>
        <el-button type="success" plain :disabled="!pid" :loading="asyncLoading" @click="generateAsync">后台生成</el-button>
        <el-button :disabled="!pid || genLoading" :loading="abLoading" @click="generateCompare">对比生成（云端 vs 微调）</el-button>
        <el-button :disabled="!pid || versions.length < 2" @click="openCompare">版本对比</el-button>
        <el-button :disabled="!pid || !versions.length" @click="openPreview()">组装预览</el-button>
        <el-button type="success" :disabled="!pid || !versions.length" @click="openSign">签发版本</el-button>
        <el-button :disabled="!pid || !signedVersions.length" :loading="exporting" @click="exportDocx(signedVersions[0].version)">导出已签发Word</el-button>
      </div>
      <div class="hint">生成新版本会基于当前自查结果重新生成全部应答段落；可切换应答模型（云端 / 微调文风）对比效果；AI 生成标书须先人工确认签发，导出仅针对已签发版本（签名版本固化确认人与模型标识）。</div>
    </el-card>

    <el-card style="margin-top: 12px">
      <template #header>
        <span>草稿明细</span>
        <el-tag size="small" style="margin-left: 8px">当前 v{{ currentVersion || '-' }}</el-tag>
      </template>
      <el-table :data="drafts" v-loading="loading">
        <el-table-column prop="item_no" label="条目号" width="100" />
        <el-table-column prop="requirement" label="招标要求" min-width="240" show-overflow-tooltip />
        <el-table-column prop="content" label="应答内容" min-width="380" show-overflow-tooltip />
        <el-table-column prop="source" label="来源" width="110">
          <template #default="{ row }"><el-tag size="small" type="info">{{ SOURCE_LABEL[row.source] || row.source }}</el-tag></template>
        </el-table-column>
        <el-table-column prop="version" label="版本" width="80">
          <template #default="{ row }"><el-tag size="small">v{{ row.version }}</el-tag></template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 12px">
      <template #header>
        <div class="mat-header">
          <span>材料导入与确认</span>
          <span class="hint" style="margin-left: 8px">导入文件 → AI 识别章节 → 人工确认后才填入标书</span>
          <div style="margin-left: auto; display: flex; gap: 8px">
            <el-upload
              :auto-upload="true"
              :http-request="uploadMaterial"
              accept=".pdf,.docx,.doc,.txt,.png,.jpg,.jpeg"
              :show-file-list="false"
            >
              <el-button type="primary" size="small" :disabled="!pid" :loading="uploading">导入材料文件</el-button>
            </el-upload>
            <el-button size="small" :disabled="!pid || !signedVersions.length" :loading="exportingBundle" @click="exportBundle">导出含附件包</el-button>
          </div>
        </div>
      </template>
      <el-alert
        v-if="pendingCount > 0"
        type="warning"
        :closable="false"
        show-icon
        :title="`有 ${pendingCount} 份材料待人工确认，未确认的不会写入标书`"
        style="margin-bottom: 12px"
      />
      <el-table :data="bindings" v-loading="bindingsLoading" size="small">
        <el-table-column prop="file_name" label="材料文件" min-width="180" show-overflow-tooltip />
        <el-table-column label="AI 识别章节" min-width="200">
          <template #default="{ row }">
            <template v-if="row.status === 'pending'">
              <el-input-number v-model="row.editChapterNo" :min="1" :max="99" size="small" controls-position="right" style="width: 70px" />
              <el-input v-model="row.editChapterTitle" size="small" placeholder="章节标题（可选）" style="width: 130px; margin-left: 6px" />
            </template>
            <span v-else>第{{ row.chapter_no }}章 {{ row.chapter_title }}</span>
          </template>
        </el-table-column>
        <el-table-column label="置信度" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="row.confidence >= 0.7 ? 'success' : row.confidence >= 0.5 ? 'warning' : 'danger'">
              {{ row.confidence }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="来源" width="80">
          <template #default="{ row }">{{ MATCH_LABEL[row.match_source] || row.match_source }}</template>
        </el-table-column>
        <el-table-column prop="summary" label="内容摘要" min-width="220" show-overflow-tooltip />
        <el-table-column label="状态" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="STATUS_TAG[row.status] || 'info'">{{ STATUS_LABEL[row.status] || row.status }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <template v-if="row.status === 'pending'">
              <el-button link type="success" @click="confirmBinding(row, 'confirmed')">确认填入</el-button>
              <el-button link type="danger" @click="confirmBinding(row, 'rejected')">驳回</el-button>
            </template>
            <el-button v-else link type="primary" @click="confirmBinding(row, 'pending')">撤销</el-button>
            <el-button link @click="deleteBinding(row)">删除</el-button>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="!bindings.length" class="hint" style="padding: 12px 0">暂无材料。点击右上角「导入材料文件」，AI 会自动识别归属章节并暂存为待确认。</div>
    </el-card>

    <el-row :gutter="12" style="margin-top: 12px">
      <el-col :span="12">
        <el-card header="草稿版本">
          <el-table :data="versions" size="small" v-loading="loading">
            <el-table-column prop="version" label="版本" width="80">
              <template #default="{ row }"><el-tag size="small">v{{ row.version }}</el-tag></template>
            </el-table-column>
            <el-table-column prop="count" label="段落数" width="90" />
            <el-table-column label="来源" min-width="140">
              <template #default="{ row }">
                <span class="hint">{{ fmtSources(row.sources) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="生成时间" width="170">
              <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="120">
              <template #default="{ row }">
                <el-button link type="primary" @click="currentVersion = row.version; loadDrafts()">查看</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-col>
      <el-col :span="12">
        <el-card header="签发版本（固化）">
          <el-table :data="signedVersions" size="small" v-loading="loading">
            <el-table-column prop="version" label="版本" width="80">
              <template #default="{ row }"><el-tag size="small" type="success">v{{ row.version }}</el-tag></template>
            </el-table-column>
            <el-table-column label="来源草稿" width="100">
              <template #default="{ row }">v{{ row.draft_version }}</template>
            </el-table-column>
            <el-table-column label="生成模型" width="100">
              <template #default="{ row }"><el-tag size="small" type="info">{{ MODEL_LABEL[row.model_name] || row.model_name || '-' }}</el-tag></template>
            </el-table-column>
            <el-table-column prop="note" label="备注" min-width="140" show-overflow-tooltip />
            <el-table-column prop="created_by" label="签发人" width="100" />
            <el-table-column label="操作" width="130">
              <template #default="{ row }">
                <el-button link type="primary" @click="openPreview('signed', row.version)">预览</el-button>
                <el-button link type="success" @click="exportDocx(row.version)">导出</el-button>
              </template>
            </el-table-column>
          </el-table>
        </el-card>
      </el-col>
    </el-row>

    <el-dialog v-model="compareDialog" title="草稿版本对比" width="900px">
      <div class="toolbar">
        <span>左侧</span>
        <el-select v-model="compareLeft" style="width: 140px">
          <el-option v-for="v in versions" :key="v.version" :label="`v${v.version}`" :value="v.version" />
        </el-select>
        <span>右侧</span>
        <el-select v-model="compareRight" style="width: 140px">
          <el-option v-for="v in versions" :key="v.version" :label="`v${v.version}`" :value="v.version" />
        </el-select>
        <el-button type="primary" @click="runCompare">开始对比</el-button>
        <el-tag v-if="compareResult" type="info" size="small">
          新增 {{ compareResult.summary.added }} / 修改 {{ compareResult.summary.changed }} / 删除 {{ compareResult.summary.removed }} / 未变 {{ compareResult.summary.same }}
        </el-tag>
      </div>
      <el-table :data="compareResult?.items || []" size="small" max-height="460" style="margin-top: 10px">
        <el-table-column prop="item_no" label="条目号" width="90" />
        <el-table-column prop="requirement" label="招标要求" min-width="180" show-overflow-tooltip />
        <el-table-column label="变化" width="80">
          <template #default="{ row }">
            <el-tag size="small" :type="COMPARE_TYPE[row.status]">{{ COMPARE_LABEL[row.status] }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="旧版本内容" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">{{ row.left_content || '—' }}</template>
        </el-table-column>
        <el-table-column label="新版本内容" min-width="240" show-overflow-tooltip>
          <template #default="{ row }">{{ row.right_content || '—' }}</template>
        </el-table-column>
      </el-table>
    </el-dialog>

    <el-dialog v-model="previewDialog" :title="previewTitle" width="840px">
      <div v-if="preview">
        <div class="preview-bar">
          <el-tag size="small" :type="preview.mode === 'signed' ? 'success' : 'info'">
            {{ preview.mode === 'signed' ? `签发 v${preview.version}` : `草稿 v${preview.version}` }}
          </el-tag>
          <span class="hint">共 {{ preview.pages }} 页</span>
          <div class="pager">
            <el-button size="small" :disabled="previewPage <= 0" @click="previewPage--">上一页</el-button>
            <span>{{ previewPage + 1 }} / {{ preview.pages }}</span>
            <el-button size="small" :disabled="previewPage >= preview.pages - 1" @click="previewPage++">下一页</el-button>
          </div>
        </div>
        <div v-if="previewCurrent" class="paper">
          <h2>{{ previewCurrent.title }}</h2>
          <p v-for="(p, idx) in previewCurrent.paragraphs" :key="idx">{{ p }}</p>
        </div>
        <el-alert
          v-if="preview.readiness && !preview.readiness.ready"
          type="error"
          :closable="false"
          show-icon
          title="交付阻断项（须修复后才能签发/导出）"
          style="margin-top: 12px"
        >
          <template #description>
            <div v-for="(b, i) in preview.readiness.blocking" :key="i" class="rd-line">· [{{ b.code }}] {{ b.message }}</div>
          </template>
        </el-alert>
        <el-alert
          v-if="preview.readiness && preview.readiness.manual_todo_count"
          type="warning"
          :closable="false"
          show-icon
          :title="`人工待办：${preview.readiness.manual_todo_count} 处需填写（报价/工期/签章等，AI 不代填）`"
          style="margin-top: 12px"
        >
          <template #description>
            <div v-for="(m, i) in preview.readiness.manual_todo" :key="i" class="rd-line">· {{ m.message }}</div>
          </template>
        </el-alert>
      </div>
    </el-dialog>

    <el-dialog v-model="signDialog" title="签发标书版本" width="520px">
      <el-form label-width="90px">
        <el-form-item label="草稿版本">
          <el-tag>v{{ currentVersion }}</el-tag>
        </el-form-item>
        <el-form-item label="签发备注">
          <el-input v-model="signNote" type="textarea" :rows="3" placeholder="如：已按评审意见完成修订，正式签发" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="signDialog = false">取消</el-button>
        <el-button type="primary" :loading="signLoading" @click="confirmSign">确认签发</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request, { formatApiError } from '../../api/request'

const projects = ref([])
const pid = ref(null)
const versions = ref([])
const currentVersion = ref(null)
const drafts = ref([])
const signedVersions = ref([])
const loading = ref(false)
const genLoading = ref(false)
const asyncLoading = ref(false)
const abLoading = ref(false)
const draftModel = ref('auto')
let asyncTimer = null
const exporting = ref(false)
const SOURCE_LABEL = {
  template: '模板',
  llm: '云端模型',
  finetune: '微调文风',
  asset: '历史资产',
}
const MODEL_LABEL = {
  template: '模板',
  asset: '历史资产',
  gateway: '云端/网关',
  finetune: '微调文风',
  llm: '云端模型',
}
const previewCurrent = computed(() => {
  const data = preview.value
  if (!data) return null
  if (Array.isArray(data.page_list) && data.page_list.length) return data.page_list[previewPage.value] || null
  return data.sections?.[previewPage.value] || null
})

const compareDialog = ref(false)
const compareLeft = ref(null)
const compareRight = ref(null)
const compareResult = ref(null)

const previewDialog = ref(false)
const preview = ref(null)
const previewPage = ref(0)
const previewTitle = ref('组装预览')

const signDialog = ref(false)
const signNote = ref('')
const signLoading = ref(false)

const bindings = ref([])
const bindingsLoading = ref(false)
const uploading = ref(false)
const exportingBundle = ref(false)
const MATCH_LABEL = { rule: '规则', ai: 'AI', manual: '人工' }
const STATUS_LABEL = { pending: '待确认', confirmed: '已确认', rejected: '已驳回' }
const STATUS_TAG = { pending: 'warning', confirmed: 'success', rejected: 'info' }
const pendingCount = computed(() => bindings.value.filter((b) => b.status === 'pending').length)

const COMPARE_LABEL = { added: '新增', removed: '删除', changed: '修改', same: '未变' }
const COMPARE_TYPE = { added: 'success', removed: 'danger', changed: 'warning', same: 'info' }

const fmtTime = (t) => (t ? new Date(t).toLocaleString('zh-CN') : '-')
const fmtSources = (sources) =>
  Object.entries(sources || {})
    .map(([k, v]) => `${SOURCE_LABEL[k] || k} ${v}`)
    .join('、') || '-'

async function loadProjects() {
  // 生成草稿基于已抽取的要求：仅显示有招标文档且已抽到要求的项目
  const data = await request.get('/projects', { params: { page_size: 100, has_tender_doc: true, has_requirements: true } })
  projects.value = data.items
}

function onProjectChange() {
  versions.value = []
  drafts.value = []
  signedVersions.value = []
  bindings.value = []
  currentVersion.value = null
  loadAll()
}

async function loadAll() {
  if (!pid.value) return
  await loadVersions()
  await Promise.all([loadDrafts(), loadSigned(), loadBindings()])
}

async function loadVersions() {
  const data = await request.get(`/projects/${pid.value}/drafts/versions`)
  versions.value = Array.isArray(data) ? data : []
  if (versions.value.length) {
    const exists = versions.value.some((v) => v.version === currentVersion.value)
    if (!exists) currentVersion.value = versions.value[0].version
  } else {
    currentVersion.value = null
  }
}

async function loadDrafts() {
  if (!pid.value || !currentVersion.value) {
    drafts.value = []
    return
  }
  loading.value = true
  try {
    const data = await request.get(`/projects/${pid.value}/drafts`, { params: { version: currentVersion.value } })
    drafts.value = Array.isArray(data) ? data : []
  } finally {
    loading.value = false
  }
}

async function loadSigned() {
  if (!pid.value) return
  const data = await request.get(`/projects/${pid.value}/bid-doc/versions`)
  signedVersions.value = Array.isArray(data) ? data : []
}

async function loadBindings() {
  if (!pid.value) {
    bindings.value = []
    return
  }
  bindingsLoading.value = true
  try {
    const data = await request.get(`/projects/${pid.value}/material-bindings`)
    bindings.value = (Array.isArray(data) ? data : []).map((b) => ({
      ...b,
      editChapterNo: b.chapter_no || 1,
      editChapterTitle: b.chapter_title || '',
    }))
  } finally {
    bindingsLoading.value = false
  }
}

async function uploadMaterial({ file }) {
  if (!pid.value) return
  uploading.value = true
  try {
    const form = new FormData()
    form.append('file', file)
    form.append('use_ai', 'true')
    const data = await request.post(`/projects/${pid.value}/materials/import`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 120000,
    })
    const label = MATCH_LABEL[data.match_source] || data.match_source
    ElMessage.success(`已导入「${data.file_name}」，AI 识别为${data.chapter_no ? `第${data.chapter_no}章` : '待定'}（${label}，置信度 ${data.confidence}），请人工确认`)
    await loadBindings()
  } catch (e) {
    ElMessage.error('材料导入失败：' + formatApiError(e))
  } finally {
    uploading.value = false
  }
}

async function confirmBinding(row, status) {
  try {
    const payload = { status }
    if (status === 'confirmed') {
      payload.chapter_no = row.editChapterNo
      payload.chapter_title = row.editChapterTitle || undefined
    }
    const data = await request.post(`/projects/${pid.value}/material-bindings/${row.id}/confirm`, payload)
    ElMessage.success(status === 'confirmed' ? `已确认「${data.file_name}」填入第${data.chapter_no}章` : '已更新状态')
    await loadBindings()
    await loadSigned()
  } catch (e) {
    ElMessage.error('操作失败：' + formatApiError(e))
  }
}

async function deleteBinding(row) {
  try {
    await request.delete(`/projects/${pid.value}/material-bindings/${row.id}`)
    ElMessage.success('已删除材料绑定')
    await loadBindings()
  } catch (e) {
    ElMessage.error('删除失败：' + formatApiError(e))
  }
}

async function exportBundle() {
  exportingBundle.value = true
  try {
    const resp = await fetch(
      `/api/projects/${pid.value}/bid-doc/export-bundle?signed_version=${signedVersions[0].version}`,
      { headers: { Authorization: `Bearer ${localStorage.getItem('token') || ''}` } }
    )
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}))
      throw new Error(err.detail?.message || err.detail || `HTTP ${resp.status}`)
    }
    const blob = await resp.blob()
    const cd = resp.headers.get('Content-Disposition') || ''
    const m = cd.match(/filename\*=UTF-8''([^;]+)/)
    const name = m ? decodeURIComponent(m[1]) : `${pid.value}-投标文件含附件包.zip`
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = name
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('已导出含附件包（标书 + 已确认材料原件）')
  } catch (e) {
    ElMessage.error('导出失败：' + (e?.message || '未知错误'))
  } finally {
    exportingBundle.value = false
  }
}

async function generate(newVersion, model = draftModel.value, silent = false) {
  genLoading.value = true
  try {
    const data = await request.post(
      `/projects/${pid.value}/drafts/generate`,
      { new_version: newVersion, model },
      { timeout: 600000 }
    )
    if (!data.created) ElMessage.warning('没有可生成的草稿（需先完成符合性自查且存在符合/部分符合项）')
    else if (!silent) ElMessage.success(`已生成 v${data.version} 共 ${data.created} 段`)
    currentVersion.value = data.version || currentVersion.value
    await loadAll()
    return data
  } finally {
    genLoading.value = false
  }
}

async function generateCompare() {
  abLoading.value = true
  try {
    const apiRes = await generate(true, 'api', true)
    const ftRes = await generate(true, 'finetune', true)
    const left = apiRes?.version
    const right = ftRes?.version
    ElMessage.success(`已生成对比版本：云端 v${left} / 微调 v${right}`)
    if (left && right && left !== right) {
      compareLeft.value = left
      compareRight.value = right
      compareResult.value = await request.get(`/projects/${pid.value}/drafts/compare`, {
        params: { left, right },
      })
      compareDialog.value = true
    }
  } finally {
    abLoading.value = false
  }
}

async function generateAsync() {
  asyncLoading.value = true
  try {
    const job = await request.post(`/projects/${pid.value}/drafts/generate-async`, {
      new_version: true,
      model: draftModel.value,
    })
    ElMessage.success(`已提交后台任务 #${job.id}，由 worker 生成`)
    clearInterval(asyncTimer)
    asyncTimer = setInterval(async () => {
      try {
        const detail = await request.get(`/jobs/${job.id}`)
        if (detail.status === 'success') {
          clearInterval(asyncTimer)
          ElMessage.success(`后台草稿已生成 v${detail.result?.version ?? '-'} 共 ${detail.result?.created ?? 0} 段`)
          await loadAll()
        } else if (detail.status === 'failed') {
          clearInterval(asyncTimer)
          ElMessage.error(`后台生成失败：${detail.error || '未知错误'}`)
        }
      } catch {
        /* 继续轮询 */
      }
    }, 1000)
  } finally {
    asyncLoading.value = false
  }
}

function openCompare() {
  compareLeft.value = versions.value[1]?.version ?? null
  compareRight.value = versions.value[0]?.version ?? null
  compareResult.value = null
  compareDialog.value = true
}

async function runCompare() {
  if (!compareLeft.value || !compareRight.value) return ElMessage.warning('请选择两个版本')
  if (compareLeft.value === compareRight.value) return ElMessage.warning('请选择不同版本')
  compareResult.value = await request.get(`/projects/${pid.value}/drafts/compare`, {
    params: { left: compareLeft.value, right: compareRight.value },
  })
}

async function openPreview(mode = 'draft', signedVersion = null) {
  const params = mode === 'signed' ? { signed_version: signedVersion } : { draft_version: currentVersion.value }
  preview.value = await request.get(`/projects/${pid.value}/bid-doc/preview`, { params })
  previewPage.value = 0
  previewTitle.value = mode === 'signed' ? `组装预览（签发 v${signedVersion}）` : `组装预览（草稿 v${currentVersion.value}）`
  previewDialog.value = true
}

function openSign() {
  signNote.value = ''
  signDialog.value = true
}

// 交付闸门预检：尽力而为。旧后端无此端点时静默返回 null，
// 不阻断签发/导出（真正的硬拦截在后端 sign/export 端点）。
async function fetchReadiness(opts = {}) {
  if (!pid.value) return null
  if (opts.signed_version == null && !opts.draft_version && !currentVersion.value) return null
  try {
    return await request.get(`/projects/${pid.value}/bid-doc/readiness`, {
      params: {
        draft_version: opts.draft_version ?? (opts.signed_version == null ? currentVersion.value : undefined),
        signed_version: opts.signed_version,
      },
      silent: true,
    })
  } catch (e) {
    // 预检不可用（404 旧后端 / 网络抖动）→ 降级放行，交由后端硬拦截兜底
    return null
  }
}

async function confirmSign() {
  signLoading.value = true
  try {
    // 签发前交付闸门：存在阻断项（空章/含糊占位符/AI 声明/重复段落）则拒绝签发
    const readiness = await fetchReadiness()
    if (readiness && !readiness.ready) {
      const first = readiness.blocking[0]
      ElMessage.error(
        `标书存在 ${readiness.blocking_count} 处阻断项，无法签发：${first ? first.message : '请修复后重试'}`
      )
      return
    }
    const data = await request.post(`/projects/${pid.value}/bid-doc/sign`, {
      draft_version: currentVersion.value,
      note: signNote.value,
    })
    const todoCount = data.readiness?.manual_todo_count || 0
    ElMessage.success(
      `已签发 v${data.version}（来源草稿 v${data.draft_version}，模型 ${MODEL_LABEL[data.model_name] || data.model_name || '-'}）` +
        (todoCount ? `；另有 ${todoCount} 处待人工填写（报价/签章等）` : '')
    )
    signDialog.value = false
    await loadSigned()
  } finally {
    signLoading.value = false
  }
}

async function exportDocx(signedVersion = null) {
  exporting.value = true
  try {
    // 导出前交付闸门：已签发版本若仍含污染，后端会拦截；前端尽力预检给出友好提示
    if (signedVersion) {
      const ready = await fetchReadiness({ signed_version: signedVersion })
      if (ready && !ready.ready) {
        ElMessage.error(`该版本存在 ${ready.blocking_count} 处阻断项，无法导出：${ready.blocking[0]?.message || ''}`)
        return
      }
    }
    const query = signedVersion ? `?signed_version=${signedVersion}` : `?draft_version=${currentVersion.value}`
    const resp = await fetch(`/api/projects/${pid.value}/bid-doc/export${query}`, {
      headers: { Authorization: `Bearer ${localStorage.getItem('token')}` },
    })
    if (!resp.ok) {
      ElMessage.error('导出失败')
      return
    }
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = signedVersion ? `bid_document_v${signedVersion}.docx` : 'bid_document.docx'
    a.click()
    URL.revokeObjectURL(url)
    ElMessage.success('已导出 Word 文档')
  } finally {
    exporting.value = false
  }
}

onMounted(async () => {
  await loadProjects()
  if (projects.value.length) {
    pid.value = projects.value[0].id
    await loadAll()
  }
})

onUnmounted(() => clearInterval(asyncTimer))
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 0; align-items: center; flex-wrap: wrap; }
.hint { color: #909399; font-size: 12px; }
.preview-bar { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.pager { margin-left: auto; display: flex; align-items: center; gap: 8px; font-size: 13px; }
.paper { border: 1px solid #e4e7ed; border-radius: 4px; padding: 32px 40px; min-height: 380px; background: #fff; line-height: 1.9; }
.paper h2 { font-size: 18px; margin: 0 0 16px; text-align: center; }
.paper p { margin: 0 0 10px; text-indent: 2em; }
.rd-line { font-size: 12px; line-height: 1.7; }
.mat-header { display: flex; align-items: center; width: 100%; }
</style>
