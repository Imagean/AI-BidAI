import axios from 'axios'

// 供数据中台 /dp 与评测中台 /ev 使用的独立实例（走各自代理前缀）
function make(baseURL) {
  const inst = axios.create({ baseURL, timeout: 30000 })
  inst.interceptors.request.use((config) => {
    const token = localStorage.getItem('token')
    if (token) config.headers.Authorization = `Bearer ${token}`
    return config
  })
  inst.interceptors.response.use(
    (resp) => {
      const body = resp.data
      if (body && typeof body === 'object' && 'code' in body) {
        if (body.code !== 0) return Promise.reject(body)
        return body.data
      }
      return body
    },
    (err) => Promise.reject(err)
  )
  return inst
}

export const dpRequest = make('/dp')
export const evRequest = make('/ev')
export const gwRequest = make('/gw')
