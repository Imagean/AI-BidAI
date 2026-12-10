<template>
  <div>
    <el-alert
      title="F19 模型路由配置"
      description="按场景选择云端 API 或本地微调模型。保存后对新请求立即生效；本地模型需提供 OpenAI 兼容服务，本地调用失败且已配置云端密钥时自动回退 API。"
      type="info"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
    />

    <el-row :gutter="16" style="margin-bottom: 12px">
      <el-col :span="12">
        <el-card header="云端 API">
          <el-descriptions :column="1" size="small">
            <el-descriptions-item label="模型">{{ providers.api?.model || '-' }}</el-descriptions-item>
            <el-descriptions-item label="地址">{{ providers.api?.base_url || '-' }}</el-descriptions-item>
            <el-descriptions-item label="状态">
              <el-tag :type="providers.api?.configured ? 'success' : 'info'" size="small">
                {{ providers.api?.configured ? '已配置密钥' : '未配置（走 stub）' }}
              </el-tag>
            </el-descriptions-item>
          </el-descriptions>
        </el-card>
      </el-col>
      <el-col :span="12">
        <el-card header="本地微调模型">
          <el-descriptions :column="1" size="small">
            <el-descriptions-item label="模型">{{ providers.local?.model || '-' }}</el-descriptions-item>
            <el-descriptions-item label="地址">{{ providers.local?.base_url || '-' }}</el-descriptions-item>
            <el-descriptions-item label="状态">
              <el-tag :type="providers.local?.configured ? 'success' : 'info'" size="small">
                {{ providers.local?.configured ? '服务地址已配置' : '未配置服务地址' }}
              </el-tag>
            </el-descriptions-item>
          </el-descriptions>
        </el-card>
      </el-col>
    </el-row>

    <el-card>
      <div class="toolbar">
        <span class="hint">共 {{ items.length }} 个场景；未单独配置的场景继承 default 路由。</span>
        <el-button size="small" @click="load">刷新</el-button>
      </div>
      <el-table :data="items" v-loading="loading">
        <el-table-column label="场景" min-width="190">
          <template #default="{ row }">
            <div class="scene">{{ row.label }}</div>
            <div class="hint">{{ row.scene }} · {{ row.description }}</div>
          </template>
        </el-table-column>
        <el-table-column label="模型来源" width="150">
          <template #default="{ row }">
            <el-select v-model="row.provider" size="small">
              <el-option label="云端 API" value="api" />
              <el-option label="本地微调" value="local" />
            </el-select>
          </template>
        </el-table-column>
        <el-table-column label="模型名（留空用默认）" min-width="200">
          <template #default="{ row }"><el-input v-model="row.model" size="small" :placeholder="placeholder(row)" /></template>
        </el-table-column>
        <el-table-column label="备注" min-width="160">
          <template #default="{ row }"><el-input v-model="row.remark" size="small" placeholder="如：草稿文风走 v4 微调" /></template>
        </el-table-column>
        <el-table-column label="状态" width="130">
          <template #default="{ row }">
            <el-tag :type="row.enabled ? 'success' : 'info'" size="small">{{ row.enabled ? '可用' : 'stub' }}</el-tag>
            <el-tag v-if="row.is_custom" type="warning" size="small" style="margin-left: 4px">自定义</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button link type="primary" :loading="saving[row.scene]" @click="save(row)">保存</el-button>
            <el-button link type="danger" :disabled="!row.is_custom" @click="reset(row)">恢复默认</el-button>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { gwRequest } from '../../api/extra'

const items = ref([])
const providers = ref({})
const loading = ref(false)
const saving = reactive({})

const placeholder = (row) => {
  const p = providers.value[row.provider]
  return p?.model || '默认模型'
}

async function load() {
  loading.value = true
  try {
    const data = await gwRequest.get('/routes')
    items.value = (data.items || []).map((row) => ({ ...row }))
    providers.value = data.providers || {}
  } catch {
    ElMessage.error('模型网关不可用，请确认 8004 服务已启动')
  } finally {
    loading.value = false
  }
}

async function save(row) {
  saving[row.scene] = true
  try {
    await gwRequest.put(`/routes/${row.scene}`, {
      provider: row.provider,
      model: row.model || '',
      remark: row.remark || '',
    })
    ElMessage.success(`${row.label} 路由已保存`)
    await load()
  } finally {
    saving[row.scene] = false
  }
}

async function reset(row) {
  saving[row.scene] = true
  try {
    await gwRequest.delete(`/routes/${row.scene}`)
    ElMessage.success(`${row.label} 已恢复默认路由`)
    await load()
  } finally {
    saving[row.scene] = false
  }
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; }
.hint { color: #909399; font-size: 12px; }
.scene { font-weight: 600; }
</style>
