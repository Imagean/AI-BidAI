<template>
  <el-card>
    <div class="toolbar">
      <el-input v-model="keyword" placeholder="搜索法规名称/条款/内容" style="width: 260px" clearable @keyup.enter="load" />
      <el-button type="primary" @click="load">查询</el-button>
      <el-button type="success" @click="openImport">导入法规</el-button>
    </div>
    <el-table :data="items" v-loading="loading">
      <el-table-column prop="law_name" label="法规名称" min-width="240" show-overflow-tooltip />
      <el-table-column prop="article_no" label="条款" width="180" />
      <el-table-column prop="content" label="条文内容" min-width="420" show-overflow-tooltip />
    </el-table>
  </el-card>

  <el-card style="margin-top: 12px" header="合规问答（自动引用法条）">
    <div class="toolbar">
      <el-input v-model="question" placeholder="如：招标人要求垫资施工合规吗？" style="flex: 1" @keyup.enter="ask" />
      <el-button type="primary" :loading="asking" @click="ask">提问</el-button>
    </div>
    <el-alert v-if="answer" :title="answer" type="success" :closable="false" show-icon style="margin-bottom: 10px" />
    <el-table v-if="citations.length" :data="citations" size="small">
      <el-table-column prop="law_name" label="法规" width="200" show-overflow-tooltip />
      <el-table-column prop="article_no" label="条款" width="140" />
      <el-table-column prop="content" label="条文" min-width="360" show-overflow-tooltip />
    </el-table>
  </el-card>

  <el-dialog v-model="lawDialog" title="导入法规条款" width="560px">
    <el-form :model="lawForm" label-width="90px">
      <el-form-item label="法规名称" required><el-input v-model="lawForm.law_name" placeholder="如《中华人民共和国招标投标法》" /></el-form-item>
      <el-form-item label="条款号"><el-input v-model="lawForm.article_no" placeholder="如 第十八条" /></el-form-item>
      <el-form-item label="条文内容" required><el-input v-model="lawForm.content" type="textarea" :rows="6" /></el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="lawDialog = false">取消</el-button>
      <el-button type="primary" :loading="importing" @click="importLaw">导入</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../api/request'

const keyword = ref('')
const items = ref([])
const loading = ref(false)
const question = ref('')
const answer = ref('')
const citations = ref([])
const asking = ref(false)
const lawDialog = ref(false)
const importing = ref(false)
const lawForm = ref({ law_name: '', article_no: '', content: '' })

async function load() {
  loading.value = true
  try {
    const data = await request.get('/laws', { params: { q: keyword.value || undefined } })
    items.value = Array.isArray(data) ? data : data.items || []
  } finally {
    loading.value = false
  }
}

onMounted(load)

function openImport() {
  lawForm.value = { law_name: '', article_no: '', content: '' }
  lawDialog.value = true
}

async function importLaw() {
  if (!lawForm.value.law_name || !lawForm.value.content) return ElMessage.warning('请填写法规名称与条文内容')
  importing.value = true
  try {
    await request.post('/laws/import', [lawForm.value])
    ElMessage.success('法规条款已导入')
    lawDialog.value = false
    load()
  } finally {
    importing.value = false
  }
}

async function ask() {
  if (!question.value.trim()) return ElMessage.warning('请输入合规问题')
  asking.value = true
  try {
    const data = await request.post('/laws/qa', { question: question.value.trim() })
    answer.value = data.answer
    citations.value = data.citations || []
  } finally {
    asking.value = false
  }
}
</script>

<style scoped>
.toolbar { display: flex; gap: 10px; margin-bottom: 12px; }
</style>
