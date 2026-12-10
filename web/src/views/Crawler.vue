<template>
  <div>
    <el-card>
      <template #header>公告数据采集（可插拔数据源）</template>
      <el-form inline label-width="90px">
        <el-form-item label="数据源">
          <el-select v-model="form.source" style="width: 240px" @change="onSourceChange">
            <el-option v-for="s in sources" :key="s.code" :value="s.code" :label="s.name" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.source === 'custom'" label="列表页URL">
          <el-input v-model="form.list_url" placeholder="https://xx.ggzy.gov.cn/list?page={page}" style="width: 340px" />
        </el-form-item>
        <el-form-item label="关键词">
          <el-input v-model="form.keyword" placeholder="如：装修" style="width: 160px" @keyup.enter="run" />
        </el-form-item>
        <el-form-item label="抓取页数">
          <el-input-number v-model="form.pages" :min="1" :max="10" />
        </el-form-item>
        <el-form-item label="间隔(秒)">
          <el-input-number v-model="form.rate" :min="0.5" :max="10" :step="0.5" />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="running" @click="run">开始抓取</el-button>
        </el-form-item>
      </el-form>
      <el-alert
        v-if="currentSource"
        :title="`${currentSource.name}：${currentSource.note}`"
        type="info"
        :closable="false"
        style="margin-bottom: 12px"
      />
      <el-alert
        title="仅抓取公开列表页，自动限速（默认2秒/页）；抓取结果自动按标题去重后入公告库"
        type="warning"
        :closable="false"
      />
    </el-card>

    <el-card v-if="result" style="margin-top: 16px">
      <template #header>抓取结果</template>
      <el-descriptions :column="4" border size="small">
        <el-descriptions-item label="数据源">{{ result.source_name }}</el-descriptions-item>
        <el-descriptions-item label="抓到">{{ result.found }} 条</el-descriptions-item>
        <el-descriptions-item label="新入库">
          <el-tag type="success">{{ result.imported }} 条</el-tag>
        </el-descriptions-item>
        <el-descriptions-item label="重复跳过">{{ result.duplicates }} 条</el-descriptions-item>
      </el-descriptions>
      <el-empty v-if="!result.errors.length" description="无错误" :image-size="40" style="padding: 8px" />
      <el-alert v-for="(e, i) in result.errors" :key="i" :title="e" type="error" :closable="false" style="margin-top: 8px" />
      <div style="margin-top: 8px">
        <el-button size="small" @click="$router.push('/announcements')">前往公告列表查看 →</el-button>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const sources = ref([])
const running = ref(false)
const result = ref(null)
const form = reactive({ source: 'ccgp', keyword: '装修', pages: 1, rate: 2, list_url: '' })

const currentSource = computed(() => sources.value.find((s) => s.code === form.source))

// 数据中台直连（与主应用不同端口），开发环境走 vite 代理
async function loadSources() {
  const resp = await fetch('/dp/crawl/sources')
  const body = await resp.json()
  sources.value = body.data
  if (!sources.value.some((s) => s.code === form.source)) form.source = sources.value[0]?.code
}

function onSourceChange() {
  if (form.source === 'ggzy') {
    form.list_url = ''
  }
}

async function run() {
  if (!form.keyword) return ElMessage.warning('请输入关键词')
  const payload = { source: form.source, keyword: form.keyword, pages: form.pages, rate_limit_seconds: form.rate }
  if (form.source === 'custom') {
    if (!form.list_url) return ElMessage.warning('自定义列表页需要填 URL')
    payload.extra = { list_url: form.list_url }
  }
  running.value = true
  try {
    const resp = await fetch('/dp/crawl/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    const body = await resp.json()
    if (body.code !== 0) return ElMessage.error(body.message || '抓取失败')
    result.value = body.data
    ElMessage.success(`抓取完成：新入库 ${body.data.imported} 条`)
  } catch (e) {
    ElMessage.error('数据中台服务不可达，请确认 8002 端口已启动')
  } finally {
    running.value = false
  }
}

onMounted(loadSources)
</script>
