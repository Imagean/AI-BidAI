import { ElMessage } from 'element-plus'
import router from '../router'
import { createApiClient } from './http'

// 供数据中台 /dp 与评测中台 /ev 使用的独立实例（走各自代理前缀），与主应用共用鉴权与错误处理
function make(baseURL) {
  return createApiClient({
    baseURL,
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
}

export const dpRequest = make('/dp')
export const evRequest = make('/ev')
export const gwRequest = make('/gw')
