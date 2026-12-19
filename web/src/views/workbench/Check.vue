<template>
  <div>
    <el-card>
      <div class="toolbar">
        <el-select v-model="pid" placeholder="选择项目" style="width: 260px" filterable @change="onProjectChange">
          <el-option v-for="p in projects" :key="p.id" :label="p.name" :value="p.id" />
        </el-select>
        <el-button type="primary" :disabled="!pid" :loading="running" @click="runCheck">运行自查</el-button>
        <el-button type="success" plain :disabled="!pid" :loading="asyncLoading" @click="runAsyncCheck">后台执行</el-button>
        <el-button :disabled="!pid" @click="loadReport">刷新报告</el-button>
        <el-button type="danger" plain :disabled="!pid || !items.length" @click="openSign">
          {{ signStage ? '确认签发（流水线）' : '确认签发报告' }}
        </el-button>
        <el-tag v-if="signed" :type="signed.stale ? 'warning' : 'success'" size="small">
          已签发 v{{ signed.version }} · {{ signed.signed_by }} · {{ signed.model_name }}{{ signed.stale ? ' · 当前结果已变更' : '' }}
        </el-tag>
        <el-button
          v-if="pending.length || signStage || progress?.status === 'waiting_human'"
          type="warning"
          :loading="pendingLoading"
          @click="openPending"
        >{{ signStage ? '继续签发' : `继续人工裁决${pending.length ? `（${pending.length}）` : ''}` }}</el-button>
      </div>
    </el-card>

    <el-alert
      v-if="signed?.stale"
      style="margin-top: 12px"
      type="warning"
      :closable="false"
      show-icon
      title="已签发版本与当前结果不一致"
      :description="`当前页面展示的是最新自查结果，已签发 v${signed.version} 快照仍保留旧结论；请复核后重新签发以生成新版本。`"
    />

    <el-alert
      v-if="disclaimer"
      style="margin-top: 12px"
      type="info"
      :closable="false"
      show-icon
      title="合规免责声明"
      :description="disclaimer"
    />

    <el-alert
      v-if="conclusion?.text"
      style="margin-top: 12px"
      :type="conclusionAlertType"
      :closable="false"
      show-icon
      :title="`总体结论（风险等级：${conclusion.risk_label || '-'}）`"
      :description="conclusion.text"
    />

    <el-card v-if="running || (progress && progress.status !== 'idle')" style="margin-top: 12px" header="自查流水线进度">
      <el-steps :active="stageIndex" finish-status="success" simple>
        <el-step title="装配" />
        <el-step title="LLM 批量" />
        <el-step title="逐条判定" />
        <el-step title="人工裁决" />
        <el-step title="引用校验" />
        <el-step title="报告生成" />
        <el-step title="签发" />
      </el-steps>
      <el-progress
        :percentage="progress?.percent || 0"
        :status="progress?.status === 'failed' ? 'exception' : progress?.status === 'done' ? 'success' : ''"
        style="margin-top: 12px"
      />
      <div class="progress-meta">
        <el-tag v-if="asyncJob" size="small" type="info">后台任务 #{{ asyncJob.id }} · {{ TASK_STATUS[asyncJob.status] || asyncJob.status }}</el-tag>
        <el-tag size="small">已判定 {{ progress?.done || 0 }}/{{ progress?.total || 0 }}</el-tag>
        <el-tag type="success" size="small">符合 {{ progress?.pass || 0 }}</el-tag>
        <el-tag type="warning" size="small">部分 {{ progress?.partial || 0 }}</el-tag>
        <el-tag type="danger" size="small">不符 {{ progress?.fail || 0 }}</el-tag>
        <el-tag type="info" size="small">证据不足 {{ progress?.insufficient || 0 }}</el-tag>
        <el-tag v-if="progress?.status === 'waiting_human'" type="warning" effect="dark" size="small">
          {{ progress?.stage === 'sign' ? '等待人工签发' : '等待人工裁决' }}
        </el-tag>
        <el-tag v-if="progress?.status === 'failed'" type="danger" size="small">{{ progress?.error || '执行失败' }}</el-tag>
      </div>
    </el-card>

    <el-alert
      v-if="interrupted || signStage"
      style="margin-top: 12px"
      type="warning"
      :closable="false"
      :title="signStage ? '流水线已中断：等待人工确认签发' : '流水线已中断：存在证据不足项，等待人工裁决'"
      :description="signStage
        ? '报告已生成并落库，请点击「确认签发（流水线）」完成签发并结束流水线，或点击「继续签发」恢复。'
        : 'LangGraph 流水线在人工裁决节点 interrupt，请在下方对话框逐条裁决后恢复执行。'"
      show-icon
    />

    <el-row v-if="summary" :gutter="12" style="margin-top: 12px">
      <el-col :span="6"><el-card class="stat"><div class="num pass">{{ summary.pass ?? 0 }}</div><div class="lbl">符合</div></el-card></el-col>
      <el-col :span="6"><el-card class="stat"><div class="num partial">{{ summary.partial ?? 0 }}</div><div class="lbl">部分符合</div></el-card></el-col>
      <el-col :span="6"><el-card class="stat"><div class="num fail">{{ summary.fail ?? 0 }}</div><div class="lbl">不符合</div></el-card></el-col>
      <el-col :span="6"><el-card class="stat"><div class="num insufficient">{{ summary.insufficient ?? 0 }}</div><div class="lbl">证据不足</div></el-card></el-col>
    </el-row>

    <el-card v-if="missingWarnings.length" style="margin-top: 12px" :header="`缺项预警（${missingWarnings.length}）`">
      <el-table :data="missingWarnings" size="small" max-height="260">
        <el-table-column prop="item_no" label="编号" width="70" />
        <el-table-column prop="content" label="条款要求" min-width="220" show-overflow-tooltip />
        <el-table-column label="判定" width="110">
          <template #default="{ row }">
            <el-tag :type="VERDICT[row.verdict]?.type || 'info'" size="small">{{ VERDICT[row.verdict]?.label || row.verdict }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="reason" label="原因" min-width="200" show-overflow-tooltip />
      </el-table>
    </el-card>

    <el-card style="margin-top: 12px" header="检查明细">
      <el-table :data="items" v-loading="loading">
        <el-table-column prop="requirement_content" label="条款要求" min-width="220" show-overflow-tooltip />
        <el-table-column label="判定" width="110">
          <template #default="{ row }">
            <el-tag :type="VERDICT[row.verdict]?.type || 'info'">{{ VERDICT[row.verdict]?.label || row.verdict }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="判定链路" min-width="160" show-overflow-tooltip>
          <template #default="{ row }">{{ fmtPath(row.judge_path) }}</template>
        </el-table-column>
        <el-table-column prop="reason" label="原因" min-width="200" show-overflow-tooltip />
        <el-table-column label="招标文件引用" min-width="200">
          <template #default="{ row }">
            <el-tooltip :content="row.tender_quote || '无'" placement="top"><span class="quote">{{ row.tender_quote || '-' }}</span></el-tooltip>
            <el-tag v-if="row.tender_page" size="small" type="info" style="margin-left: 4px">P{{ row.tender_page }}</el-tag>
            <el-button v-if="row.file_id && row.tender_quote" link type="primary" size="small" @click="openPdf(row)">查看原文</el-button>
          </template>
        </el-table-column>
        <el-table-column label="我方证据" min-width="180">
          <template #default="{ row }">
            <el-tooltip :content="row.company_evidence || '无'" placement="top"><span class="quote">{{ row.company_evidence || '-' }}</span></el-tooltip>
            <el-tag v-if="row.company_material" size="small" type="success" style="margin-left: 4px">{{ row.company_material }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="law_citation" label="法条依据" min-width="150" show-overflow-tooltip />
        <el-table-column label="人工裁决" width="140">
          <template #default="{ row }">
            <el-select :model-value="row.human_confirmed ? row.verdict : undefined" size="small" placeholder="裁决" @change="(v) => override(row, v)">
              <el-option v-for="(cfg, k) in VERDICT" :key="k" :label="cfg.label" :value="k" />
            </el-select>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-card style="margin-top: 12px" header="废标检查清单">
      <div class="toolbar">
        <el-button type="primary" :disabled="!pid" :loading="genPre" @click="genPrecheck">生成清单</el-button>
        <el-button type="warning" :disabled="!prechecks.length" :loading="autoPre" @click="autoPrecheck">自动预检</el-button>
        <el-button size="small" :disabled="!prechecks.length || preBulk" :loading="preBulk" @click="toggleAllPrechecks(true)">全选</el-button>
        <el-button size="small" :disabled="!prechecks.length || preBulk" @click="toggleAllPrechecks(false)">取消全选</el-button>
        <el-button type="success" :disabled="!prechecks.length" @click="confirmPrecheck">全部确认</el-button>
        <span v-if="lastConfirm" class="hint">上次确认：{{ lastConfirm.confirmed_by }} {{ lastConfirm.created_at?.slice(0, 19) }}</span>
      </div>
      <div class="toolbar" style="margin-top: 8px">
        <span class="hint">报价大小写校验</span>
        <el-input-number v-model="priceForm.amount" :min="0.01" :precision="2" :controls="false" style="width: 140px" placeholder="金额" />
        <el-input v-model="priceForm.amount_cn" placeholder="中文大写，如 壹佰万元整" style="width: 240px" />
        <el-button size="small" :loading="priceChecking" @click="checkPrice">校验</el-button>
        <el-tag v-if="priceResult" :type="priceResult.matched ? 'success' : 'danger'" size="small">
          {{ priceResult.matched ? '大小写一致' : `不一致，应为 ${priceResult.expected_cn}` }}
        </el-tag>
      </div>
      <div class="toolbar" style="margin-top: 8px">
        <el-tag :type="gate.unchecked ? 'warning' : 'success'" size="small">已核对 {{ gate.checked || 0 }}/{{ gate.total || 0 }}</el-tag>
        <el-tag v-if="gate.high_risk" type="danger" size="small">高危预警 {{ gate.high_risk }}</el-tag>
        <el-tag type="info" size="small">阶段：{{ STAGE[gate.stage] || gate.stage || '-' }}</el-tag>
        <el-tag v-if="gate.confirm_count" type="success" size="small">确认单 {{ gate.confirm_count }} 份</el-tag>
        <el-button size="small" type="warning" :loading="finalizing" :disabled="!gate.can_ready" @click="finalizePrecheck">标记可递交</el-button>
        <el-button size="small" type="danger" :loading="submitting" :disabled="gate.stage !== 'ready'" @click="submitProject">标记已递交</el-button>
      </div>
      <el-table :data="prechecks" v-loading="preLoading">
        <el-table-column label="检查项" min-width="420">
          <template #header>
            <el-checkbox
              :model-value="allChecked"
              :indeterminate="someChecked && !allChecked"
              :disabled="!prechecks.length || preBulk"
              @change="toggleAllPrechecks"
            >检查项</el-checkbox>
          </template>
          <template #default="{ row }">
            <el-checkbox :model-value="row.checked" @change="(v) => togglePrecheck(row, v)">{{ row.item_name }}</el-checkbox>
          </template>
        </el-table-column>
        <el-table-column label="自动预检" width="120">
          <template #default="{ row }">
            <el-tag v-if="row.auto_result === 'pass'" size="small" type="success">通过</el-tag>
            <el-tag v-else-if="row.auto_result === 'fail'" size="small" type="danger">存在风险</el-tag>
            <span v-else class="hint">未预检</span>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag :type="row.checked ? 'success' : 'warning'" size="small">{{ row.checked ? '已勾选' : '未勾选' }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
    </el-card>

    <el-dialog v-model="dialogVisible" title="证据不足项人工裁决" width="760px" :close-on-click-modal="false">
      <el-alert type="info" :closable="false" style="margin-bottom: 12px"
        title="以下条款 LLM/规则无法给出确定判定，请人工核实企业材料后裁决。" show-icon />
      <el-table :data="pending" size="small" max-height="360">
        <el-table-column prop="item_no" label="编号" width="70" />        <el-table-column label="条款要求" min-width="220">
          <template #default="{ row }">
            <el-tooltip :content="row.tender_quote || row.reason" placement="top"><span class="quote">{{ row.tender_quote || row.reason }}</span></el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="AI 疑点" min-width="160" show-overflow-tooltip prop="reason" />
        <el-table-column label="裁决" width="130">
          <template #default="{ row }">
            <el-select v-model="row.decision" size="small" placeholder="选择">
              <el-option label="符合" value="pass" />
              <el-option label="部分符合" value="partial" />
              <el-option label="不符合" value="fail" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="裁决理由" min-width="150">
          <template #default="{ row }">
            <el-input v-model="row.note" size="small" placeholder="理由（可空）" />
          </template>
        </el-table-column>
      </el-table>
      <template #footer>
        <span v-if="undecidedCount" class="hint">还有 {{ undecidedCount }} 条未裁决，未裁决项将保持「证据不足」</span>
        <el-button @click="dialogVisible = false">稍后处理（保留中断状态）</el-button>
        <el-button type="primary" :loading="resuming" @click="submitResume">提交裁决并恢复流水线</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="signDialog" :title="signStage ? '流水线签发确认' : '确认签发自查报告'" width="540px">
      <el-alert
        type="warning"
        :closable="false"
        show-icon
        :title="`AI 生成报告须经人工确认签发，签发后固化版本、确认人与模型标识（当前模型：${signedModelHint}）`"
        style="margin-bottom: 12px"
      />
      <el-input v-model="signNote" type="textarea" :rows="3" placeholder="签发备注（如：已逐条复核并确认）" />
      <template #footer>
        <el-button @click="signDialog = false">取消</el-button>
        <el-button type="primary" :loading="signLoading" @click="confirmSign">确认签发</el-button>
      </template>
    </el-dialog>
    <el-dialog v-model="textVisible" :title="textTitle" width="760px">
      <el-input v-model="textContent" type="textarea" :rows="18" readonly />
    </el-dialog>
    <el-dialog v-model="pdfVisible" :title="`招标文件原文 · 第 ${pdfPage} 页`" width="900px" @closed="resetPdf">
      <div class="pdf-bar">
        <el-button size="small" :disabled="pdfPage <= 1" @click="gotoPage(pdfPage - 1)">上一页</el-button>
        <el-button size="small" :disabled="pdfPage >= pdfPages" @click="gotoPage(pdfPage + 1)">下一页</el-button>
        <span class="pdf-info">引用条款：{{ pdfQuote || '-' }}</span>
      </div>
      <div v-loading="pdfLoading" class="pdf-wrap">
        <canvas ref="pdfCanvas" class="pdf-canvas" />
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import request from '../../api/request'

const projects = ref([])
const pid = ref(null)
const running = ref(false)
const summary = ref(null)
const items = ref([])
const loading = ref(false)
const genPre = ref(false)
const autoPre = ref(false)
const prechecks = ref([])
const lastConfirm = ref(null)
const gate = ref({ total: 0, checked: 0, unchecked: 0, high_risk: 0, confirm_count: 0, can_ready: false, stage: '' })
const progress = ref(null)
const asyncJob = ref(null)
const asyncLoading = ref(false)
let asyncTimer = null
let checkTimer = null
const TASK_STATUS = { pending: '排队中', running: '执行中', success: '已完成', failed: '已失败', cancelled: '已取消' }
const PROGRESS_STAGES = ['prepare', 'llm', 'judge', 'confirm', 'verify', 'persist', 'sign', 'done']
const stageIndex = computed(() => Math.max(0, PROGRESS_STAGES.indexOf(progress.value?.stage || 'prepare')))
const priceForm = ref({ amount: null, amount_cn: '' })
const priceResult = ref(null)
const priceChecking = ref(false)
const finalizing = ref(false)
const submitting = ref(false)
const preLoading = ref(false)
const preBulk = ref(false)
const allChecked = computed(() => prechecks.value.length > 0 && prechecks.value.every((r) => r.checked))
const someChecked = computed(() => prechecks.value.some((r) => r.checked))
const interrupted = ref(false)
const pending = ref([])
const dialogVisible = ref(false)
const resuming = ref(false)
const pendingLoading = ref(false)
const textVisible = ref(false)
const textTitle = ref('')
const textContent = ref('')
const pdfVisible = ref(false)
const pdfCanvas = ref(null)
const pdfPage = ref(1)
const pdfPages = ref(0)
const pdfLoading = ref(false)
const pdfQuote = ref('')
const signed = ref(null)
const disclaimer = ref('')
const conclusion = ref(null)
const missingWarnings = ref([])
const signStage = ref(false)
const signDialog = ref(false)
const signNote = ref('')
const signLoading = ref(false)
const signedModelHint = ref('rules')
const conclusionAlertType = computed(() => {
  const level = conclusion.value?.risk_level
  if (level === 'high') return 'error'
  if (level === 'medium') return 'warning'
  return 'success'
})
let pdfDoc = null
let pdfFileId = null
let pdfjsLib = null
let signoffSummary = null

const undecidedCount = computed(() => pending.value.filter((r) => !r.decision).length)

const VERDICT = {
  pass: { label: '符合', type: 'success' },
  partial: { label: '部分符合', type: 'warning' },
  fail: { label: '不符合', type: 'danger' },
  insufficient: { label: '证据不足', type: 'info' },
}
const STAGE = {
  parse_pending: '待解析',
  parsing: '解析中',
  analyzed: '已抽取',
  checking: '自查中',
  drafting: '编制中',
  ready: '待递交',
  submitted: '已递交',
}
const PATH_LABEL = { calc: '规则计算', rag: '检索', llm: 'LLM判定', human: '人工' }
const fmtPath = (p) => {
  if (Array.isArray(p)) return p.map((x) => PATH_LABEL[x] || x).join(' → ')
  return p ? PATH_LABEL[p] || p : '-'
}

async function loadProjects() {
  // 符合性自查需要「已上传招标文档 且 已抽取到要求」的项目：
  // 有文档但零要求的项目选进去只会撞「该项目尚无抽取的要求」红字提示，故在下拉框层面就排除。
  const data = await request.get('/projects', {
    params: { page_size: 100, has_tender_doc: true, has_requirements: true },
  })
  projects.value = data.items
}

function onProjectChange() {
  // 切换/清空项目时停掉上一项目的轮询，否则旧定时器会用新的 pid 拼 URL，
  // 把旧项目进度写进新项目、并用旧响应覆盖 summary/items（串线）。
  clearInterval(checkTimer)
  checkTimer = null
  clearInterval(asyncTimer)
  asyncTimer = null
  running.value = false
  asyncLoading.value = false
  progress.value = null
  asyncJob.value = null
  summary.value = null
  items.value = []
  prechecks.value = []
  interrupted.value = false
  pending.value = []
  dialogVisible.value = false
  signed.value = null
  disclaimer.value = ''
  conclusion.value = null
  missingWarnings.value = []
  signStage.value = false
  signoffSummary = null
  loadReport()
  loadPending()
  loadPrechecks()
  loadConfirmations()
  loadGate()
  loadPrice()
}

async function runCheck() {
  const target = pid.value
  running.value = true
  progress.value = { status: 'running', stage: 'prepare', total: 0, done: 0, pass: 0, partial: 0, fail: 0, insufficient: 0, percent: 0 }
  clearInterval(checkTimer)
  checkTimer = setInterval(() => {
    refreshProgress(target)
  }, 600)
  try {
    const data = await request.post(
      `/projects/${target}/check/run`,
      { require_confirmation: true, require_signoff: true },
      { timeout: 300000 },
    )
    if (pid.value !== target) return  // 已切换项目：丢弃过期响应
    if (data.interrupted) {
      if (data.stage === 'signoff') {
        openSignoffInterrupt(data)
        return
      }
      interrupted.value = true
      pending.value = (data.pending_items || []).map((r) => ({ ...r, decision: null, note: '' }))
      summary.value = null
      dialogVisible.value = true
      ElMessage.warning(`流水线中断：${pending.value.length} 条证据不足项待人工裁决`)
      return
    }
    interrupted.value = false
    signStage.value = false
    summary.value = data
    const warn = data.verify_warnings ? `，${data.verify_warnings} 条引用校验告警` : ''
    ElMessage.success(`自查完成：符合 ${data.pass} / 部分 ${data.partial} / 不符 ${data.fail} / 证据不足 ${data.insufficient}${warn}`)
    loadReport()
  } finally {
    clearInterval(checkTimer)
    checkTimer = null
    if (pid.value !== target) return  // 切项目后由 onProjectChange 负责收口，不覆盖新项目状态
    running.value = false
    await refreshProgress(target)
  }
}

function openSignoffInterrupt(data) {
  interrupted.value = false
  pending.value = []
  dialogVisible.value = false
  signStage.value = true
  if (data.summary) summary.value = data.summary
  signNote.value = ''
  signDialog.value = true
  loadReport()
  ElMessage.warning('自查报告已生成，请人工确认签发')
}

async function loadPending() {
  if (!pid.value) return
  try {
    const data = await request.get(`/projects/${pid.value}/check/pending`)
    if (data.active && data.stage === 'signoff') {
      signStage.value = true
      signoffSummary = data.summary || null
      pending.value = []
      interrupted.value = false
    } else if (data.active && Array.isArray(data.pending_items) && data.pending_items.length) {
      signStage.value = false
      pending.value = data.pending_items.map((r) => ({ ...r, decision: null, note: '' }))
      interrupted.value = true
    } else {
      signStage.value = false
      pending.value = []
    }
  } catch {
    pending.value = []
  }
}

async function openPending() {
  pendingLoading.value = true
  try {
    await loadPending()
    if (signStage.value) {
      if (signoffSummary) summary.value = signoffSummary
      signNote.value = ''
      signDialog.value = true
      return
    }
    if (!pending.value.length) {
      ElMessage.info('当前没有可恢复的中断；若是后台任务，请直接在下方检查明细表人工裁决')
      return
    }
    dialogVisible.value = true
  } finally {
    pendingLoading.value = false
  }
}

async function submitResume() {
  if (undecidedCount.value) {
    try {
      await ElMessageBox.confirm(
        `还有 ${undecidedCount.value} 条未裁决，这些条款将保持「证据不足」，是否继续恢复流水线？`,
        '确认提交',
        { type: 'warning', confirmButtonText: '继续', cancelButtonText: '返回裁决' }
      )
    } catch {
      return
    }
  }
  const decisions = {}
  for (const r of pending.value) {
    if (!r.decision) continue
    decisions[r.requirement_id] = { verdict: r.decision, reason: r.note || `人工裁决：${VERDICT[r.decision]?.label || r.decision}` }
  }
  resuming.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/check/resume`, { decisions }, { timeout: 300000 })
    interrupted.value = false
    dialogVisible.value = false
    pending.value = []
    loadReport()
    if (data.interrupted && data.stage === 'signoff') {
      openSignoffInterrupt(data)
      return
    }
    signStage.value = false
    summary.value = data
    ElMessage.success(`裁决已生效，流水线恢复完成：符合 ${data.pass} / 部分 ${data.partial} / 不符 ${data.fail}${data.verify_warnings ? `，${data.verify_warnings} 条引用校验告警` : ''}`)
    await refreshProgress()
  } finally {
    resuming.value = false
  }
}

async function runAsyncCheck() {
  const target = pid.value
  asyncLoading.value = true
  try {
    const submitted = await request.post(`/projects/${target}/check/run-async`)
    if (pid.value !== target) return  // 已切换项目：丢弃提交响应
    asyncJob.value = submitted
    ElMessage.success(`已提交后台任务 #${submitted.id}，由 worker 异步执行`)
    clearInterval(asyncTimer)
    asyncTimer = setInterval(async () => {
      if (!asyncJob.value) return
      const jobId = asyncJob.value.id
      try {
        const job = await request.get(`/jobs/${jobId}`)
        if (pid.value !== target) return  // 切项目后旧任务回调不得写进新项目
        asyncJob.value = job
        await refreshProgress(target)
        if (['success', 'failed', 'cancelled'].includes(job.status)) {
          clearInterval(asyncTimer)
          asyncTimer = null
          if (job.status === 'success') {
            const result = job.result || {}
            summary.value = result
            if (result.waiting_human) {
              ElMessage.warning(
                `后台自查完成：有 ${result.insufficient || 0} 项证据不足待人工裁决，请到检查明细表逐条处理`,
              )
            } else {
              ElMessage.success(
                `后台自查完成：符合 ${result.pass || 0} / 部分 ${result.partial || 0} / 不符 ${result.fail || 0} / 证据不足 ${result.insufficient || 0}`,
              )
            }
            loadReport()
            loadPending()
          } else if (job.status === 'failed') {
            ElMessage.error(`后台任务失败：${job.error || '未知错误'}`)
          }
        }
      } catch {
        /* 轮询失败继续重试 */
      }
    }, 1000)
  } finally {
    if (pid.value === target) asyncLoading.value = false
  }
}

onUnmounted(() => {
  clearInterval(asyncTimer)
  clearInterval(checkTimer)
})

async function loadReport() {
  if (!pid.value) return
  loading.value = true
  try {
    const data = await request.get(`/projects/${pid.value}/check/report`)
    items.value = data.items || []
    if (data.summary) summary.value = data.summary
    signed.value = data.signed || null
    disclaimer.value = data.disclaimer || ''
    conclusion.value = data.conclusion || null
    missingWarnings.value = data.missing_warnings || []
    signedModelHint.value = data.model_name || 'rules'
  } finally {
    loading.value = false
  }
}

function openSign() {
  signNote.value = ''
  signDialog.value = true
}

async function confirmSign() {
  signLoading.value = true
  try {
    if (signStage.value) {
      const data = await request.post(
        `/projects/${pid.value}/check/resume`,
        { decisions: { action: 'sign', note: signNote.value } },
        { timeout: 300000 }
      )
      // 签发确认后图可能再次 interrupt 到 signoff，需重新打开而非关闭弹窗
      if (data.interrupted && data.stage === 'signoff') {
        signDialog.value = false
        openSignoffInterrupt(data)
        return
      }
      signStage.value = false
      signoffSummary = null
      signDialog.value = false
      summary.value = data
      ElMessage.success(
        data.report_version
          ? `已确认签发自查报告 v${data.report_version}（模型：${data.model_name || '-'}）`
          : '已确认签发自查报告'
      )
      await loadReport()
      loadPending()
      await refreshProgress()
      return
    }
    const data = await request.post(
      `/projects/${pid.value}/check/sign`,
      { note: signNote.value },
      { timeout: 60000 }
    )
    ElMessage.success(`已签发自查报告 v${data.version}（确认人：${data.signed_by}，模型：${data.model_name}）`)
    signDialog.value = false
    await loadReport()
  } finally {
    signLoading.value = false
  }
}

async function refreshProgress(target = pid.value) {
  try {
    const data = await request.get(`/projects/${target}/check/progress`)
    if (pid.value !== target) return  // 响应到达时已切换项目：丢弃，避免写进新项目
    progress.value = data
  } catch {
    /* 进度刷新失败不影响主流程 */
  }
}

async function override(row, verdict) {
  await request.patch(`/check/results/${row.id}`, { verdict })
  ElMessage.success('人工裁决已保存')
  await loadReport()
  loadPending()
  await refreshProgress()
}

async function loadPrechecks() {
  if (!pid.value) return
  preLoading.value = true
  try {
    const data = await request.get(`/projects/${pid.value}/precheck`)
    prechecks.value = Array.isArray(data) ? data : data.items || []
  } finally {
    preLoading.value = false
  }
}

async function genPrecheck() {
  genPre.value = true
  try {
    await request.post(`/projects/${pid.value}/precheck/generate`)
    ElMessage.success('清单已生成')
    loadPrechecks()
    loadGate()
  } finally {
    genPre.value = false
  }
}

async function autoPrecheck() {
  autoPre.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/precheck/auto-run`)
    ElMessage.success(`自动预检 ${data.updated} 项：通过 ${data.auto_pass}、风险 ${data.auto_fail}`)
    loadPrechecks()
    loadGate()
  } finally {
    autoPre.value = false
  }
}

async function loadConfirmations() {
  if (!pid.value) return
  try {
    const data = await request.get(`/projects/${pid.value}/precheck/confirmations`)
    lastConfirm.value = (data || [])[0] || null
  } catch {
    lastConfirm.value = null
  }
}

async function togglePrecheck(row, checked) {
  await request.patch(`/precheck/${row.id}`, { checked })
  row.checked = checked
  loadGate()
}

async function toggleAllPrechecks(checked) {
  const value = checked === true
  const rows = prechecks.value.filter((r) => r.checked !== value)
  if (!rows.length) return
  preBulk.value = true
  try {
    for (const row of rows) {
      await request.patch(`/precheck/${row.id}`, { checked: value })
      row.checked = value
    }
    ElMessage.success(value ? `已全选 ${rows.length} 项` : `已取消全选 ${rows.length} 项`)
    loadGate()
  } finally {
    preBulk.value = false
  }
}

async function confirmPrecheck() {
  const data = await request.post(`/projects/${pid.value}/precheck/confirm`)
  ElMessage.success(`已生成确认单 #${data.confirm_id}，${data.total} 项全部核对完成`)
  loadPrechecks()
  loadConfirmations()
  loadGate()
}

async function loadGate() {
  if (!pid.value) return
  try {
    gate.value = await request.get(`/projects/${pid.value}/precheck/gate`)
  } catch {
    gate.value = { total: 0, checked: 0, unchecked: 0, high_risk: 0, confirm_count: 0, can_ready: false, stage: '' }
  }
}

async function loadPrice() {
  if (!pid.value) return
  try {
    const data = await request.get(`/projects/${pid.value}/precheck/price`)
    priceResult.value = data.amount ? data : null
    priceForm.value = { amount: data.amount, amount_cn: data.amount_cn || '' }
  } catch {
    priceResult.value = null
    priceForm.value = { amount: null, amount_cn: '' }
  }
}

async function checkPrice() {
  if (!priceForm.value.amount || !priceForm.value.amount_cn) return ElMessage.warning('请填写报价金额与中文大写')
  priceChecking.value = true
  try {
    priceResult.value = await request.post(`/projects/${pid.value}/precheck/price`, priceForm.value)
    if (priceResult.value.matched) ElMessage.success('报价大小写一致')
    else ElMessage.error(`报价大小写不一致，应为：${priceResult.value.expected_cn}`)
    loadPrechecks()
    loadGate()
  } finally {
    priceChecking.value = false
  }
}

async function finalizePrecheck() {
  finalizing.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/precheck/finalize`)
    ElMessage.success(`项目已标记为待递交（${data.total} 项检查通过）`)
    loadGate()
  } finally {
    finalizing.value = false
  }
}

async function submitProject() {
  submitting.value = true
  try {
    const data = await request.post(`/projects/${pid.value}/submit`)
    ElMessage.success(`项目已标记为已递交（${data.stage}）`)
    loadGate()
  } finally {
    submitting.value = false
  }
}

async function loadPdfjs() {
  if (pdfjsLib) return pdfjsLib
  pdfjsLib = await import('pdfjs-dist')
  const worker = await import('pdfjs-dist/build/pdf.worker.min.mjs?url')
  pdfjsLib.GlobalWorkerOptions.workerSrc = worker.default
  return pdfjsLib
}

async function openPdf(row) {
  // Word 招标文件不能用 PDF.js 打开，改为展示对应原文切片
  if (!/\.pdf$/i.test(row.file_name || '')) {
    await openTextChunk(row)
    return
  }
  pdfVisible.value = true
  pdfQuote.value = row.tender_quote || ''
  pdfLoading.value = true
  try {
    if (!pdfDoc || pdfFileId !== row.file_id) {
      const lib = await loadPdfjs()
      const buf = await request.get(`/files/${row.file_id}/raw`, { responseType: 'arraybuffer' })
      pdfDoc = await lib.getDocument({ data: buf }).promise
      pdfFileId = row.file_id
      pdfPages.value = pdfDoc.numPages
    }
    await gotoPage(Math.min(Math.max(row.tender_page || row.source_page || 1, 1), pdfPages.value))
  } catch (err) {
    pdfVisible.value = false
    pdfDoc = null
    pdfFileId = null
    ElMessage.error(`原文预览失败：${err?.message || '文件不是有效的 PDF，请查看 Word 原文切片'}`)
  } finally {
    pdfLoading.value = false
  }
}

async function openTextChunk(row) {
  try {
    const chunks = await request.get(`/files/${row.file_id}/chunks`)
    const quote = (row.tender_quote || '').trim().slice(0, 20)
    const hit =
      (quote && chunks.find((c) => (c.content || '').includes(quote))) ||
      chunks.find((c) => c.page_no === (row.tender_page || row.source_page)) ||
      chunks[0]
    textTitle.value = `招标文件原文（Word）· ${row.item_no}`
    textContent.value = hit ? `${hit.chapter ? `【${hit.chapter}】\n` : ''}${hit.content}` : '未找到对应的原文切片'
    textVisible.value = true
  } catch (err) {
    ElMessage.error(`读取原文失败：${err?.message || '未知错误'}`)
  }
}

async function gotoPage(page) {
  if (!pdfDoc) return
  pdfPage.value = page
  pdfLoading.value = true
  try {
    const pdfPageObj = await pdfDoc.getPage(page)
    const viewport = pdfPageObj.getViewport({ scale: 1.35 })
    const canvas = pdfCanvas.value
    if (!canvas) return
    canvas.width = viewport.width
    canvas.height = viewport.height
    await pdfPageObj.render({ canvasContext: canvas.getContext('2d'), viewport }).promise
  } finally {
    pdfLoading.value = false
  }
}

function resetPdf() {
  pdfQuote.value = ''
}

onMounted(loadProjects)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; align-items: center; }
.progress-meta { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
.stat { text-align: center; }
.num { font-size: 32px; font-weight: 700; }
.lbl { color: #909399; font-size: 13px; margin-top: 4px; }
.pass { color: #67c23a; }
.partial { color: #e6a23c; }
.fail { color: #f56c6c; }
.insufficient { color: #909399; }
.quote { display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pdf-bar { display: flex; gap: 10px; align-items: center; margin-bottom: 10px; }
.pdf-info { color: #909399; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pdf-wrap { max-height: 70vh; overflow: auto; text-align: center; background: #f5f7fa; padding: 8px; }
.pdf-canvas { max-width: 100%; box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12); }
</style>
