import { createApiClient } from './http'

// 供数据中台 /dp 与评测中台 /ev 使用的独立实例（走各自代理前缀），与主应用共用鉴权与错误处理
function make(baseURL) {
  return createApiClient({ baseURL, timeout: 30000 })
}

export const dpRequest = make('/dp')
export const evRequest = make('/ev')
export const gwRequest = make('/gw')
