import axios from 'axios'
import { ElMessage } from 'element-plus'
import router from '../router'

function defaultBusinessError(body) {
  ElMessage.error(body.message || '请求失败')
}

function defaultHttpError(err) {
  if (err.response?.status === 401) {
    localStorage.removeItem('token')
    router.push('/login')
    ElMessage.error('登录已过期，请重新登录')
  } else {
    ElMessage.error(err.response?.data?.detail || err.message || '网络错误')
  }
}

/**
 * 统一 axios 客户端工厂：注入 token、解包业务响应 {code, message, data}、统一 401/错误处理。
 * 供主应用 request.js 与数据/评测中台 extra.js 共用，避免重复拦截器与行为漂移。
 */
export function createApiClient({
  baseURL = '/',
  timeout = 30000,
  onBusinessError = defaultBusinessError,
  onHttpError = defaultHttpError,
} = {}) {
  const inst = axios.create({ baseURL, timeout })
  inst.interceptors.request.use((config) => {
    const token = localStorage.getItem('token')
    if (token) config.headers.Authorization = `Bearer ${token}`
    return config
  })
  inst.interceptors.response.use(
    (resp) => {
      const body = resp.data
      if (body && typeof body === 'object' && 'code' in body) {
        if (body.code !== 0) {
          if (onBusinessError) onBusinessError(body)
          return Promise.reject(body)
        }
        return body.data
      }
      return body
    },
    (err) => {
      if (onHttpError) onHttpError(err)
      return Promise.reject(err)
    }
  )
  return inst
}
