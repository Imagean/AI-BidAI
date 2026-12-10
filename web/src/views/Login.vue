<template>
  <div class="login-wrap">
    <el-card class="login-card">
      <h2 class="title">智标 BidAI</h2>
      <p class="subtitle">AI招投标智能助手</p>
      <el-form :model="form" @keyup.enter="onLogin">
        <el-form-item>
          <el-input v-model="form.username" placeholder="用户名" size="large" />
        </el-form-item>
        <el-form-item>
          <el-input v-model="form.password" type="password" placeholder="密码" size="large" show-password />
        </el-form-item>
        <el-button type="primary" size="large" style="width: 100%" :loading="loading" @click="onLogin">
          登 录
        </el-button>
      </el-form>
      <p class="tip">默认管理员 admin / admin123</p>
    </el-card>
  </div>
</template>

<script setup>
import { reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import request from '../api/request'
import { useAuthStore } from '../stores/auth'

const form = reactive({ username: '', password: '' })
const loading = ref(false)
const router = useRouter()
const auth = useAuthStore()

async function onLogin() {
  if (!form.username || !form.password) return ElMessage.warning('请输入用户名和密码')
  loading.value = true
  try {
    const data = await request.post('/auth/login', form)
    auth.setSession(data)
    router.push('/dashboard')
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login-wrap { height: 100%; display: flex; align-items: center; justify-content: center; background: linear-gradient(135deg, #1d2530, #2b3a55); }
.login-card { width: 380px; padding: 8px 12px; }
.title { text-align: center; margin: 8px 0 0; color: #1d2530; }
.subtitle { text-align: center; color: #909399; margin: 4px 0 20px; }
.tip { text-align: center; color: #c0c4cc; font-size: 12px; margin-top: 14px; }
</style>
