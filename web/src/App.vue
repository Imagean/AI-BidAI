<template>
  <router-view />
</template>

<style>
html, body, #app { height: 100%; margin: 0; }
body { font-family: 'Helvetica Neue', Arial, 'PingFang SC', 'Microsoft YaHei', sans-serif; background: #f5f7fa; }

@media (max-width: 768px) {
  .el-dialog { width: 92% !important; margin-top: 8vh !important; }
  .el-message-box { width: 90% !important; }
  .el-card__body { padding: 12px; }
  .el-table { font-size: 12px; }
  .el-pagination { flex-wrap: wrap; }
}
</style>
