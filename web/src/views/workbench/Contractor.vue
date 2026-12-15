<template>
  <el-card>
    <el-alert
      v-if="expiring.length"
      type="warning"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
      :title="`证书到期预警：${expiring.length} 项（已过期或 90 天内到期）`"
    >
      <div v-for="e in expiring.slice(0, 6)" :key="e.type + e.name" class="expire-row">
        <el-tag size="small" :type="e.status === 'expired' ? 'danger' : 'warning'">
          {{ e.status === 'expired' ? '已过期' : `${e.days_left} 天` }}
        </el-tag>
        <span>{{ e.type }}：{{ e.name }}</span>
        <span class="hint">有效期至 {{ e.valid_until }}</span>
      </div>
    </el-alert>

    <el-tabs v-model="tab" @tab-change="load">
      <el-tab-pane label="基本信息/财务" name="profile">
        <el-form :model="profile" label-width="110px" style="max-width: 720px">
          <el-row :gutter="12">
            <el-col :span="12"><el-form-item label="企业名称"><el-input v-model="profile.company_name" /></el-form-item></el-col>
            <el-col :span="12"><el-form-item label="信用代码"><el-input v-model="profile.credit_code" /></el-form-item></el-col>
            <el-col :span="12"><el-form-item label="法定代表人"><el-input v-model="profile.legal_person" /></el-form-item></el-col>
            <el-col :span="12"><el-form-item label="注册资本"><el-input v-model="profile.registered_capital" placeholder="如 5000万元" /></el-form-item></el-col>
            <el-col :span="12">
              <el-form-item label="成立日期">
                <el-date-picker v-model="profile.established_date" type="date" value-format="YYYY-MM-DD" style="width: 100%" />
              </el-form-item>
            </el-col>
            <el-col :span="12"><el-form-item label="员工人数"><el-input-number v-model="profile.employees" :min="0" style="width: 100%" /></el-form-item></el-col>
            <el-col :span="12"><el-form-item label="上年营业收入"><el-input v-model="profile.revenue_last_year" placeholder="如 1.2亿元" /></el-form-item></el-col>
            <el-col :span="12"><el-form-item label="总资产"><el-input v-model="profile.total_assets" /></el-form-item></el-col>
            <el-col :span="12"><el-form-item label="银行资信"><el-input v-model="profile.bank_credit" /></el-form-item></el-col>
            <el-col :span="12"><el-form-item label="注册地址"><el-input v-model="profile.address" /></el-form-item></el-col>
            <el-col :span="24"><el-form-item label="备注"><el-input v-model="profile.remark" type="textarea" :rows="2" /></el-form-item></el-col>
          </el-row>
          <el-button type="primary" :loading="savingProfile" @click="saveProfile">保存基本信息</el-button>
          <span class="hint" style="margin-left: 10px">财务信息会进入符合性判定的企业资料面</span>
        </el-form>
      </el-tab-pane>

      <el-tab-pane label="资质证书" name="certs">
        <div class="toolbar">
          <el-button type="primary" @click="certDialog = true">新增证书</el-button>
          <el-upload :show-file-list="false" accept=".png,.jpg,.jpeg,.bmp,.webp,.tif,.tiff" :http-request="doOcr">
            <el-button type="success" :loading="ocring">OCR 识别扫描件</el-button>
          </el-upload>
          <span class="hint">上传证书图片自动识别名称/等级/有效期，识别结果可编辑后保存</span>
        </div>
        <el-table :data="certs" v-loading="loading">
          <el-table-column prop="cert_name" label="证书名称" min-width="240" show-overflow-tooltip />
          <el-table-column prop="cert_level" label="等级" width="90" />
          <el-table-column prop="valid_until" label="有效期至" width="120" />
          <el-table-column label="标注" width="100">
            <template #default="{ row }">
              <el-tag v-if="row.is_demo" type="warning" size="small">演示数据</el-tag>
              <span v-else>-</span>
            </template>
          </el-table-column>
          <el-table-column prop="remark" label="备注" min-width="140" show-overflow-tooltip />
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" type="danger" @click="remove('certs', row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="企业业绩" name="performances">
        <div class="toolbar">
          <el-button type="primary" @click="perfDialog = true">新增业绩</el-button>
          <span class="hint">按截止日回算近</span>
          <el-input-number v-model="perfYears" :min="1" :max="20" size="small" style="width: 90px" @change="loadValidPerf" />
          <span class="hint">年业绩</span>
          <el-date-picker v-model="perfDeadline" type="date" value-format="YYYY-MM-DD" size="small" placeholder="截止日（默认今天）" @change="loadValidPerf" />
          <el-tag size="small" type="success">近 {{ perfYears }} 年有效 {{ validPerfCount }} 条</el-tag>
        </div>
        <el-table :data="performances" v-loading="loading">
          <el-table-column prop="project_name" label="项目名称" min-width="220" show-overflow-tooltip />
          <el-table-column prop="contract_amount" label="合同金额" width="130" />
          <el-table-column prop="sign_date" label="签订日期" width="120" />
          <el-table-column label="时效" width="100">
            <template #default="{ row }">
              <el-tag v-if="validPerfMap[row.id] === true" size="small" type="success">近{{ perfYears }}年</el-tag>
              <el-tag v-else-if="validPerfMap[row.id] === false" size="small" type="info">超期</el-tag>
              <span v-else class="hint">—</span>
            </template>
          </el-table-column>
          <el-table-column label="验收" width="80">
            <template #default="{ row }">{{ row.acceptance ? '已验收' : '未验收' }}</template>
          </el-table-column>
          <el-table-column label="标注" width="100">
            <template #default="{ row }">
              <el-tag v-if="row.is_demo" type="warning" size="small">演示数据</el-tag>
              <span v-else>-</span>
            </template>
          </el-table-column>
          <el-table-column prop="remark" label="备注" min-width="140" show-overflow-tooltip />
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" type="danger" @click="remove('performances', row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="人员证书" name="staff">
        <div class="toolbar">
          <el-button type="primary" @click="staffDialog = true">新增人员证书</el-button>
        </div>
        <el-table :data="staffCerts" v-loading="loading">
          <el-table-column prop="staff_name" label="姓名" width="100" />
          <el-table-column prop="cert_name" label="证书名称" min-width="220" show-overflow-tooltip />
          <el-table-column prop="cert_no" label="证书编号" min-width="150" show-overflow-tooltip />
          <el-table-column prop="valid_until" label="有效期至" width="120" />
          <el-table-column prop="remark" label="备注" min-width="140" show-overflow-tooltip />
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" type="danger" @click="removeStaff(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="企业材料" name="materials">
        <div class="toolbar">
          <el-button type="primary" @click="materialDialog = true">新增材料</el-button>
          <span class="hint">营业执照/财务报表/纳税/社保等通用材料</span>
        </div>
        <el-table :data="materials" v-loading="loading">
          <el-table-column prop="file_name" label="材料名称" min-width="220" show-overflow-tooltip />
          <el-table-column label="类型" width="110">
            <template #default="{ row }">{{ MATERIAL_LABEL[row.material_type] || row.material_type }}</template>
          </el-table-column>
          <el-table-column prop="file_path" label="文件路径" min-width="200" show-overflow-tooltip />
          <el-table-column prop="remark" label="备注" min-width="140" show-overflow-tooltip />
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" type="danger" @click="removeMaterial(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>
    </el-tabs>
  </el-card>

  <el-dialog v-model="certDialog" title="新增/编辑资质证书" width="520px">
    <el-alert v-if="ocrRaw" type="info" :closable="true" style="margin-bottom: 10px" title="OCR 原始文本（供核对）">
      <pre class="ocr-raw">{{ ocrRaw }}</pre>
    </el-alert>
    <el-form :model="certForm" label-width="90px">
      <el-form-item label="证书名称" required><el-input v-model="certForm.cert_name" /></el-form-item>
      <el-form-item label="等级">
        <el-select v-model="certForm.cert_level" clearable style="width: 100%">
          <el-option v-for="lv in LEVELS" :key="lv" :label="lv" :value="lv" />
        </el-select>
      </el-form-item>
      <el-form-item label="有效期至">
        <el-date-picker v-model="certForm.valid_until" type="date" value-format="YYYY-MM-DD" />
      </el-form-item>
      <el-form-item label="备注"><el-input v-model="certForm.remark" placeholder="证书编号/发证机关等" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="certDialog = false">取消</el-button>
      <el-button type="primary" @click="createCert">保存</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="perfDialog" title="新增企业业绩" width="480px">
    <el-form :model="perfForm" label-width="90px">
      <el-form-item label="项目名称" required><el-input v-model="perfForm.project_name" /></el-form-item>
      <el-form-item label="合同金额"><el-input v-model="perfForm.contract_amount" placeholder="如 320万元" /></el-form-item>
      <el-form-item label="签订日期"><el-date-picker v-model="perfForm.sign_date" type="date" value-format="YYYY-MM-DD" /></el-form-item>
      <el-form-item label="是否验收"><el-switch v-model="perfForm.acceptance" /></el-form-item>
      <el-form-item label="备注"><el-input v-model="perfForm.remark" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="perfDialog = false">取消</el-button>
      <el-button type="primary" @click="createPerf">保存</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="staffDialog" title="新增人员证书" width="500px">
    <el-form :model="staffForm" label-width="90px">
      <el-form-item label="姓名" required><el-input v-model="staffForm.staff_name" /></el-form-item>
      <el-form-item label="证书名称" required><el-input v-model="staffForm.cert_name" placeholder="如 信息系统项目管理师" /></el-form-item>
      <el-form-item label="证书编号"><el-input v-model="staffForm.cert_no" /></el-form-item>
      <el-form-item label="有效期至"><el-date-picker v-model="staffForm.valid_until" type="date" value-format="YYYY-MM-DD" /></el-form-item>
      <el-form-item label="备注"><el-input v-model="staffForm.remark" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="staffDialog = false">取消</el-button>
      <el-button type="primary" @click="createStaff">保存</el-button>
    </template>
  </el-dialog>

  <el-dialog v-model="materialDialog" title="新增企业材料" width="500px">
    <el-form :model="materialForm" label-width="90px">
      <el-form-item label="材料名称" required><el-input v-model="materialForm.file_name" /></el-form-item>
      <el-form-item label="材料类型">
        <el-select v-model="materialForm.material_type" style="width: 100%">
          <el-option v-for="(label, key) in MATERIAL_LABEL" :key="key" :label="label" :value="key" />
        </el-select>
      </el-form-item>
      <el-form-item label="文件路径"><el-input v-model="materialForm.file_path" placeholder="本地/对象存储路径" /></el-form-item>
      <el-form-item label="备注"><el-input v-model="materialForm.remark" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="materialDialog = false">取消</el-button>
      <el-button type="primary" @click="createMaterial">保存</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import request from '../../api/request'

const LEVELS = ['特级', '一级', '二级', '三级', '甲级', '乙级', '丙级']
const MATERIAL_LABEL = { basic: '基本证照', finance: '财务', tax: '纳税', social: '社保', other: '其他' }
const tab = ref('profile')
const certs = ref([])
const performances = ref([])
const staffCerts = ref([])
const materials = ref([])
const expiring = ref([])
const loading = ref(false)
const ocring = ref(false)
const savingProfile = ref(false)
const ocrRaw = ref('')
const certDialog = ref(false)
const perfDialog = ref(false)
const staffDialog = ref(false)
const materialDialog = ref(false)
const certForm = reactive({ cert_name: '', cert_level: '', valid_until: null, remark: '' })
const perfForm = reactive({ project_name: '', contract_amount: '', sign_date: null, acceptance: false, remark: '' })
const staffForm = reactive({ staff_name: '', cert_name: '', cert_no: '', valid_until: null, remark: '' })
const materialForm = reactive({ file_name: '', material_type: 'other', file_path: '', remark: '' })
const profile = reactive({
  company_name: '',
  credit_code: '',
  legal_person: '',
  registered_capital: '',
  established_date: null,
  address: '',
  employees: 0,
  revenue_last_year: '',
  total_assets: '',
  bank_credit: '',
  remark: '',
})
const perfDeadline = ref(null)
const perfYears = ref(3)
const validPerfMap = ref({})
const validPerfCount = ref(0)

function resetCertForm() {
  Object.assign(certForm, { cert_name: '', cert_level: '', valid_until: null, remark: '' })
  ocrRaw.value = ''
}

async function load() {
  loading.value = true
  try {
    const [c, p, prof, st, mf, ex] = await Promise.all([
      request.get('/company/certs'),
      request.get('/company/performances'),
      request.get('/company/profile'),
      request.get('/company/staff-certs'),
      request.get('/company/material-files'),
      request.get('/company/expiring', { params: { days: 90 } }),
    ])
    certs.value = Array.isArray(c) ? c : c.items || []
    performances.value = Array.isArray(p) ? p : p.items || []
    staffCerts.value = Array.isArray(st) ? st : []
    materials.value = Array.isArray(mf) ? mf : []
    expiring.value = ex?.items || []
    if (prof) Object.assign(profile, prof)
    await loadValidPerf()
  } finally {
    loading.value = false
  }
}

async function loadValidPerf() {
  const params = { years: perfYears.value }
  if (perfDeadline.value) params.deadline = perfDeadline.value
  const data = await request.get('/company/performances/valid', { params })
  validPerfMap.value = Object.fromEntries((data.items || []).map((i) => [i.id, i.in_range]))
  validPerfCount.value = data.in_range || 0
}

async function saveProfile() {
  savingProfile.value = true
  try {
    await request.put('/company/profile', profile)
    ElMessage.success('基本信息已保存')
    load()
  } finally {
    savingProfile.value = false
  }
}

async function doOcr(opt) {
  const fd = new FormData()
  fd.append('file', opt.file)
  ocring.value = true
  try {
    const data = await request.post('/company/certs/ocr', fd, { timeout: 180000 })
    certForm.cert_name = data.cert_name || ''
    certForm.cert_level = data.cert_level || ''
    certForm.valid_until = data.valid_until || null
    certForm.remark = data.serial_no ? `证书编号：${data.serial_no}` : ''
    ocrRaw.value = data.raw_text || ''
    certDialog.value = true
    ElMessage.success('OCR 识别完成，请核对后保存')
  } catch (e) {
    if (e?.response?.status === 503) ElMessage.warning('OCR 引擎不可用，请手工录入证书')
  } finally {
    ocring.value = false
  }
}

async function createCert() {
  if (!certForm.cert_name) return ElMessage.warning('请填写证书名称')
  await request.post('/company/certs', certForm)
  ElMessage.success('新增成功')
  certDialog.value = false
  resetCertForm()
  load()
}

async function createPerf() {
  if (!perfForm.project_name) return ElMessage.warning('请填写项目名称')
  await request.post('/company/performances', perfForm)
  ElMessage.success('新增成功')
  perfDialog.value = false
  Object.assign(perfForm, { project_name: '', contract_amount: '', sign_date: null, acceptance: false, remark: '' })
  load()
}

async function createStaff() {
  if (!staffForm.staff_name || !staffForm.cert_name) return ElMessage.warning('请填写姓名和证书名称')
  await request.post('/company/staff-certs', staffForm)
  ElMessage.success('新增成功')
  staffDialog.value = false
  Object.assign(staffForm, { staff_name: '', cert_name: '', cert_no: '', valid_until: null, remark: '' })
  load()
}

async function createMaterial() {
  if (!materialForm.file_name) return ElMessage.warning('请填写材料名称')
  await request.post('/company/material-files', materialForm)
  ElMessage.success('新增成功')
  materialDialog.value = false
  Object.assign(materialForm, { file_name: '', material_type: 'other', file_path: '', remark: '' })
  load()
}

async function remove(type, row) {
  await ElMessageBox.confirm('确认删除该条记录？', '提示', { type: 'warning' })
  await request.delete(`/company/${type}/${row.id}`)
  ElMessage.success('已删除')
  load()
}

async function removeStaff(row) {
  await ElMessageBox.confirm('确认删除该人员证书？', '提示', { type: 'warning' })
  await request.delete(`/company/staff-certs/${row.id}`)
  ElMessage.success('已删除')
  load()
}

async function removeMaterial(row) {
  await ElMessageBox.confirm('确认删除该材料？', '提示', { type: 'warning' })
  await request.delete(`/company/material-files/${row.id}`)
  ElMessage.success('已删除')
  load()
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; align-items: center; }
.hint { color: #909399; font-size: 12px; }
.expire-row { display: flex; gap: 8px; align-items: center; margin-top: 6px; font-size: 13px; }
.ocr-raw { margin: 6px 0 0; white-space: pre-wrap; font-size: 12px; max-height: 160px; overflow: auto; }
</style>
