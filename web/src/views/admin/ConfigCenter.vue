<template>
  <div v-loading="loading">
    <el-alert
      title="F16 判定口径与模板配置"
      description="管理 ★条款识别规则、判定口径、风险等级、评分项模板、应答模板与商机匹配画像。保存后立即作用于抽取、快评、商机匹配与草稿生成。"
      type="info"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
    />

    <el-tabs v-model="active" type="border-card">
      <el-tab-pane v-for="item in configList" :key="item.key" :name="item.key" :label="item.title">
        <div class="pane-head">
          <span class="desc">{{ item.description }}</span>
          <div class="actions">
            <el-tag v-if="item.is_custom" type="warning" size="small">已自定义</el-tag>
            <el-tag v-else type="info" size="small">内置默认</el-tag>
            <el-button size="small" :loading="saving[item.key]" @click="reset(item)">恢复默认</el-button>
            <el-button size="small" type="primary" :loading="saving[item.key]" @click="save(item)">保存</el-button>
          </div>
        </div>

        <!-- ★条款识别规则 -->
        <el-form v-if="item.key === 'star_rules'" label-width="120px" style="max-width: 760px">
          <el-form-item label="直接标记关键词">
            <el-select
              v-model="configs.star_rules.direct_keywords"
              multiple
              filterable
              allow-create
              default-first-option
              style="width: 100%"
              placeholder="输入后回车新增，如 ★"
            />
          </el-form-item>
          <el-form-item label="推断关键词">
            <el-select
              v-model="configs.star_rules.inferred_keywords"
              multiple
              filterable
              allow-create
              default-first-option
              style="width: 100%"
              placeholder="命中后标为疑似实质性条款"
            />
          </el-form-item>
        </el-form>

        <!-- 判定口径字典 -->
        <div v-else-if="item.key === 'judge_dict'" class="rows">
          <div v-for="(spec, key) in configs.judge_dict" :key="key" class="row-card">
            <div class="row-head">
              <el-tag size="small">{{ spec.label }}</el-tag>
              <span class="code">{{ key }}</span>
            </div>
            <el-input v-model="spec.definition" type="textarea" :autosize="{ minRows: 1, maxRows: 3 }" />
            <el-checkbox v-model="spec.require_evidence" style="margin-top: 6px">判定时须提供证据</el-checkbox>
          </div>
        </div>

        <!-- 风险等级规则 -->
        <div v-else-if="item.key === 'risk_rules'" class="rows">
          <div v-for="(spec, key) in configs.risk_rules" :key="key" class="row-card">
            <div class="row-head">
              <span class="code">{{ key }}</span>
              <el-input v-model="spec.label" size="small" style="width: 140px" />
              <span class="hint">实质性条款数 ≥</span>
              <el-input-number v-model="spec.min_star_count" :min="0" :max="99" size="small" />
            </div>
            <el-input v-model="spec.note" placeholder="风险说明" style="margin: 8px 0" />
            <el-select
              v-model="spec.conditions"
              multiple
              filterable
              allow-create
              default-first-option
              style="width: 100%"
              placeholder="命中条件，输入后回车新增"
            />
          </div>
        </div>

        <!-- 评分项模板库 -->
        <div v-else-if="item.key === 'score_templates'">
          <el-table :data="configs.score_templates" size="small">
            <el-table-column label="评分项" min-width="180">
              <template #default="{ row }"><el-input v-model="row.item_name" size="small" /></template>
            </el-table-column>
            <el-table-column label="类型" width="120">
              <template #default="{ row }">
                <el-select v-model="row.score_type" size="small">
                  <el-option label="客观分" value="objective" />
                  <el-option label="主观分" value="subjective" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="满分" width="110">
              <template #default="{ row }"><el-input-number v-model="row.max_score" :min="0" :max="100" size="small" /></template>
            </el-table-column>
            <el-table-column label="评分标准" min-width="240">
              <template #default="{ row }"><el-input v-model="row.criteria" size="small" /></template>
            </el-table-column>
            <el-table-column label="规则 JSON" min-width="180">
              <template #default="{ row }"><el-input v-model="row.rule_text" size="small" placeholder='{"metric":"performance_count","threshold":3}' /></template>
            </el-table-column>
            <el-table-column label="操作" width="80">
              <template #default="{ $index }">
                <el-button link type="danger" @click="configs.score_templates.splice($index, 1)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-button size="small" style="margin-top: 8px" @click="addScoreTemplate">新增评分项模板</el-button>
        </div>

        <!-- 应答模板库 -->
        <div v-else-if="item.key === 'answer_templates'">
          <el-table :data="configs.answer_templates" size="small">
            <el-table-column label="要求类别" width="140">
              <template #default="{ row }">
                <el-select v-model="row.category" size="small" filterable allow-create default-first-option>
                  <el-option v-for="opt in CATEGORY_OPTIONS" :key="opt.value" :label="opt.label" :value="opt.value" />
                </el-select>
              </template>
            </el-table-column>
            <el-table-column label="名称" width="140">
              <template #default="{ row }"><el-input v-model="row.label" size="small" /></template>
            </el-table-column>
            <el-table-column label="应答框架（可用 {requirement} / {verdict_text} 占位）" min-width="360">
              <template #default="{ row }"><el-input v-model="row.template" type="textarea" :autosize="{ minRows: 1, maxRows: 3 }" /></template>
            </el-table-column>
            <el-table-column label="操作" width="80">
              <template #default="{ $index }">
                <el-button link type="danger" @click="configs.answer_templates.splice($index, 1)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-button size="small" style="margin-top: 8px" @click="addAnswerTemplate">新增应答模板</el-button>
        </div>

        <!-- 商机匹配画像 -->
        <el-form v-else-if="item.key === 'opportunity_profile'" label-width="110px" style="max-width: 820px">
          <el-form-item label="打分权重">
            <div class="weights">
              <div v-for="(label, key) in WEIGHT_LABELS" :key="key" class="weight-item">
                <span>{{ label }}</span>
                <el-input-number v-model="configs.opportunity_profile.weights[key]" :min="0" :max="100" size="small" />
              </div>
            </div>
          </el-form-item>
          <el-form-item label="推荐阈值">
            <el-input-number v-model="configs.opportunity_profile.threshold" :min="0" :max="100" size="small" />
            <span class="hint">达到阈值标记为候选商机</span>
          </el-form-item>
          <el-form-item label="重点行业">
            <el-select v-model="configs.opportunity_profile.industries" multiple filterable allow-create default-first-option style="width: 100%" />
          </el-form-item>
          <el-form-item label="重点区域">
            <el-select v-model="configs.opportunity_profile.regions" multiple filterable allow-create default-first-option style="width: 100%" />
          </el-form-item>
          <el-form-item label="重点资质">
            <el-select v-model="configs.opportunity_profile.qualifications" multiple filterable allow-create default-first-option style="width: 100%" />
          </el-form-item>
        </el-form>
      </el-tab-pane>
    </el-tabs>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../../api/request'

const loading = ref(false)
const active = ref('star_rules')
const configList = ref([])
const configs = reactive({})
const saving = reactive({})

const WEIGHT_LABELS = {
  cert: '资质',
  performance: '业绩',
  industry: '行业',
  region: '地区',
  budget: '预算',
  deadline: '截止',
}
const CATEGORY_OPTIONS = [
  { value: 'qualification', label: '资质要求' },
  { value: 'performance', label: '业绩要求' },
  { value: 'finance', label: '财务要求' },
  { value: 'tech', label: '技术参数' },
  { value: 'formal', label: '形式要求' },
  { value: 'score', label: '评分项' },
]

const clone = (value) => JSON.parse(JSON.stringify(value))

function toEditor(key, value) {
  if (key === 'score_templates') {
    return (value || []).map((t) => ({ ...t, rule_text: JSON.stringify(t.rule || {}) }))
  }
  return value
}

function toServer(key, value) {
  if (key === 'score_templates') {
    return (value || []).map((t) => {
      let rule = {}
      try {
        rule = JSON.parse(t.rule_text || '{}')
      } catch {
        ElMessage.warning(`评分项「${t.item_name}」的规则 JSON 格式不正确`)
        throw new Error('invalid rule json')
      }
      return {
        item_name: t.item_name,
        score_type: t.score_type,
        max_score: Number(t.max_score) || 0,
        criteria: t.criteria || '',
        rule,
      }
    })
  }
  return value
}

async function load() {
  loading.value = true
  try {
    const rows = await request.get('/config')
    rows.forEach((row) => {
      configs[row.key] = toEditor(row.key, clone(row.value))
    })
    configList.value = rows
    if (rows.length) active.value = rows[0].key
  } finally {
    loading.value = false
  }
}

async function save(item) {
  saving[item.key] = true
  try {
    const value = toServer(item.key, configs[item.key])
    const data = await request.put(`/config/${item.key}`, { value })
    configs[item.key] = toEditor(item.key, clone(data.value))
    item.is_custom = true
    ElMessage.success(`${item.title} 已保存`)
  } catch {
    /* 校验失败或接口异常已提示 */
  } finally {
    saving[item.key] = false
  }
}

async function reset(item) {
  saving[item.key] = true
  try {
    const data = await request.delete(`/config/${item.key}`)
    configs[item.key] = toEditor(item.key, clone(data.value))
    item.is_custom = false
    ElMessage.success(`${item.title} 已恢复默认`)
  } finally {
    saving[item.key] = false
  }
}

function addScoreTemplate() {
  configs.score_templates.push({ item_name: '', score_type: 'subjective', max_score: 10, criteria: '', rule_text: '{}' })
}

function addAnswerTemplate() {
  configs.answer_templates.push({ category: 'tech', label: '', template: '' })
}

onMounted(load)
</script>

<style scoped>
.pane-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }
.desc { color: #909399; font-size: 13px; }
.actions { display: flex; gap: 8px; align-items: center; flex-shrink: 0; }
.rows { display: flex; flex-direction: column; gap: 12px; }
.row-card { border: 1px solid #ebeef5; border-radius: 6px; padding: 12px; }
.row-head { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.code { color: #909399; font-size: 12px; }
.hint { color: #909399; font-size: 12px; margin: 0 6px; }
.weights { display: flex; flex-wrap: wrap; gap: 14px; }
.weight-item { display: flex; align-items: center; gap: 6px; font-size: 13px; }
</style>
