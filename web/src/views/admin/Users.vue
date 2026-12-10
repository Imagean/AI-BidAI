<template>
  <el-card>
    <div class="toolbar">
      <el-button type="primary" @click="openCreate">新建用户</el-button>
    </div>
    <el-table :data="items">
      <el-table-column prop="username" label="用户名" width="140" />
      <el-table-column prop="display_name" label="姓名" width="120" />
      <el-table-column prop="email" label="邮箱" min-width="160" />
      <el-table-column prop="roles" label="角色" width="140">
        <template #default="{ row }"><el-tag v-for="r in row.roles" :key="r" style="margin-right:4px">{{ r }}</el-tag></template>
      </el-table-column>
      <el-table-column prop="is_active" label="状态" width="90">
        <template #default="{ row }">
          <el-tag :type="row.is_active ? 'success' : 'danger'">{{ row.is_active ? '启用' : '禁用' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="操作" width="200">
        <template #default="{ row }">
          <el-button size="small" @click="toggle(row)">{{ row.is_active ? '禁用' : '启用' }}</el-button>
          <el-button size="small" type="primary" @click="openEdit(row)">编辑</el-button>
        </template>
      </el-table-column>
    </el-table>
  </el-card>

  <el-dialog v-model="dialog" :title="editingId ? '编辑用户' : '新建用户'" width="460px">
    <el-form :model="form" label-width="80px">
      <el-form-item label="用户名" required><el-input v-model="form.username" :disabled="!!editingId" /></el-form-item>
      <el-form-item :label="editingId ? '重置密码' : '密码'" :required="!editingId">
        <el-input v-model="form.password" type="password" show-password :placeholder="editingId ? '留空则不修改' : ''" />
      </el-form-item>
      <el-form-item label="姓名"><el-input v-model="form.display_name" /></el-form-item>
      <el-form-item label="邮箱"><el-input v-model="form.email" /></el-form-item>
      <el-form-item label="角色">
        <el-checkbox-group v-model="form.roles">
          <el-checkbox value="bidder">投标专员</el-checkbox>
          <el-checkbox value="admin">管理员</el-checkbox>
        </el-checkbox-group>
      </el-form-item>
      <el-form-item v-if="editingId" label="启用">
        <el-switch v-model="form.is_active" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button @click="dialog = false">取消</el-button>
      <el-button type="primary" :loading="saving" @click="onSubmit">{{ editingId ? '保存' : '创建' }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import request from '../../api/request'

const items = ref([])
const dialog = ref(false)
const editingId = ref(null)
const saving = ref(false)
const EMPTY = { username: '', password: '', display_name: '', email: '', roles: ['bidder'], is_active: true }
const form = reactive({ ...EMPTY })

async function load() {
  items.value = await request.get('/users')
}

function openCreate() {
  editingId.value = null
  Object.assign(form, EMPTY, { roles: ['bidder'] })
  dialog.value = true
}

function openEdit(row) {
  editingId.value = row.id
  Object.assign(form, {
    username: row.username,
    password: '',
    display_name: row.display_name || '',
    email: row.email || '',
    roles: [...(row.roles || [])],
    is_active: row.is_active,
  })
  dialog.value = true
}

async function onSubmit() {
  if (!editingId.value && (!form.username || form.password.length < 6)) {
    return ElMessage.warning('用户名必填，密码至少6位')
  }
  saving.value = true
  try {
    if (editingId.value) {
      const payload = { display_name: form.display_name, email: form.email, roles: form.roles, is_active: form.is_active }
      if (form.password) payload.password = form.password
      await request.put(`/users/${editingId.value}`, payload)
      ElMessage.success('用户已更新')
    } else {
      await request.post('/users', form)
      ElMessage.success('创建成功')
    }
    dialog.value = false
    load()
  } finally {
    saving.value = false
  }
}

async function toggle(row) {
  await request.put(`/users/${row.id}`, { is_active: !row.is_active })
  load()
}

onMounted(load)
</script>

<style scoped>
.toolbar { margin-bottom: 12px; }
</style>
