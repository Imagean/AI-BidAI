import { ElMessage } from 'element-plus'
import router from '../router'
import { createApiClient } from './http'

const request = createApiClient({
  baseURL: '/api',
  timeout: 30000,
  onBusinessError: (body) => ElMessage.error(body.message || '请求失败'),
  onHttpError: (err) => {
    if (err.response?.status === 401) {
      localStorage.removeItem('token')
      router.push('/login')
      ElMessage.error('登录已过期，请重新登录')
    } else {
      ElMessage.error(err.response?.data?.detail || err.message || '网络错误')
    }
  },
})

export default request
