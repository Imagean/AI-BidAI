import axios from 'axios'

/**
 * 统一 axios 客户端工厂：注入 token、解包业务响应 {code, message, data}、按需注入错误处理。
 * 供主应用 request.js 与数据/评测中台 extra.js 共用，避免重复拦截器与 401 行为漂移。
 */
export function createApiClient({ baseURL = '/', timeout = 30000, onBusinessError, onHttpError } = {}) {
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
