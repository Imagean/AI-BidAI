"""通用异常与统一响应约定说明：

所有业务接口返回 {code, message, data}；HTTP 层错误由 HTTPException 直接抛出，
由前端拦截器统一处理。
"""
