import { createApiClient } from './http'

const request = createApiClient({ baseURL: '/api', timeout: 30000 })

export default request
