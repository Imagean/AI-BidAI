<template>
  <el-card>
    <template #header>投标助手 · 智能问答（可调用项目资料、企业库与法规库）</template>
    <div ref="boxRef" class="chat-box">
      <div v-if="!messages.length" class="empty">你好，我是投标助手，可以帮你查询条款要求、企业资质、法规依据等，请输入问题。</div>
      <div v-for="(m, i) in messages" :key="i" class="msg" :class="m.role">
        <div class="bubble">{{ m.content }}</div>
        <div v-if="m.mode || m.tools_used?.length" class="tools">
          <el-tag v-if="m.mode" size="small" :type="m.mode === 'react' ? 'success' : 'info'" effect="plain" class="tool-tag">
            {{ m.mode === 'react' ? `ReAct · ${m.steps?.length || 0} 步` : '规则路由' }}
          </el-tag>
          <el-tooltip
            v-for="(t, j) in m.tools_used"
            :key="j"
            :content="`${t.tool}(${JSON.stringify(t.args || {})}) → ${t.summary || (t.ok === false ? '失败' : '完成')}`"
            placement="top"
          >
            <el-tag size="small" :type="t.ok === false ? 'danger' : 'warning'" effect="plain" class="tool-tag">
              ⚙ {{ t.tool }} · {{ t.elapsed_ms ?? 0 }}ms
            </el-tag>
          </el-tooltip>
        </div>
      </div>
      <div v-if="sending" class="msg assistant"><div class="bubble">思考中…</div></div>
    </div>
    <div class="input-bar">
      <el-input v-model="input" placeholder="输入问题，回车发送" :disabled="sending" @keyup.enter="send" />
      <el-button type="primary" :loading="sending" @click="send">发送</el-button>
    </div>
  </el-card>
</template>

<script setup>
import { nextTick, ref } from 'vue'
import request from '../../api/request'

const messages = ref([])
const input = ref('')
const sending = ref(false)
const boxRef = ref(null)

function scrollToBottom() {
  nextTick(() => {
    if (boxRef.value) boxRef.value.scrollTop = boxRef.value.scrollHeight
  })
}

async function send() {
  const text = input.value.trim()
  if (!text || sending.value) return
  messages.value.push({ role: 'user', content: text })
  input.value = ''
  scrollToBottom()
  sending.value = true
  try {
    const data = await request.post('/agent/chat', { message: text })
    messages.value.push({
      role: 'assistant',
      content: data.reply,
      tools_used: data.tools_used || [],
      mode: data.mode || 'router',
      steps: data.steps || [],
    })
  } finally {
    sending.value = false
    scrollToBottom()
  }
}
</script>

<style scoped>
.chat-box {
  height: 440px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px;
  background: #f5f7fa;
  border-radius: 6px;
}
.empty { margin: auto; color: #909399; }
.msg { max-width: 72%; display: flex; flex-direction: column; }
.msg.user { align-self: flex-end; align-items: flex-end; }
.msg.assistant { align-self: flex-start; align-items: flex-start; }
.bubble { padding: 10px 12px; border-radius: 8px; line-height: 1.6; white-space: pre-wrap; word-break: break-word; }
.msg.user .bubble { background: #409eff; color: #fff; border-bottom-right-radius: 2px; }
.msg.assistant .bubble { background: #fff; border-bottom-left-radius: 2px; box-shadow: 0 1px 2px rgba(0,0,0,.06); }
.tools { margin-top: 4px; display: flex; gap: 4px; flex-wrap: wrap; }
.tool-tag { cursor: default; }
.input-bar { display: flex; gap: 10px; margin-top: 12px; }
</style>
