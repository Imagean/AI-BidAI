import { createApiClient, formatApiError } from './http'

const request = createApiClient({ baseURL: '/api', timeout: 30000 })

export { formatApiError }
export default request
