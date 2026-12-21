import axios from 'axios'
import { ElMessage } from 'element-plus'
import router from '../router'

function defaultBusinessError(body) {
  ElMessage.error(body.message || '请求失败')
}

/**
 * 把后端错误统一翻成人话，避免 Pydantic 422 的 detail 数组被拼成 [object Object]。
 * detail 三种形态：字符串 / 校验错误数组 [{loc,msg,type}] / 对象 {msg|message|detail}。
 */
export function formatApiError(err) {
  const detail = err?.response?.data?.detail ?? err?.detail
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length) {
    // Pydantic 校验错误：优先取 msg；没有 msg 时退而取 message
    const msgs = detail
      .map((d) => (typeof d === 'string' ? d : d?.msg || d?.message))
      .filter(Boolean)
    if (msgs.length) return msgs.join('；')
  }
  if (detail && typeof detail === 'object') {
    return detail.msg || detail.message || detail.detail || ''
  }
  return err?.response?.data?.message || err?.message || '未知错误'
}

function defaultHttpError(err) {
  if (err.response?.status === 401) {
    localStorage.removeItem('token')
    router.push('/login')
    ElMessage.error('登录已过期，请重新登录')
  } else {
    ElMessage.error(formatApiError(err))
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
      // silent: true 的预检类请求失败时静默处理，不弹全局错误（由调用方自行降级）
      if (!err?.config?.silent && onHttpError) onHttpError(err)
      return Promise.reject(err)
    }
  )
  return inst
}
