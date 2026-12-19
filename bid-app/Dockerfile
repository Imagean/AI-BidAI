FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
COPY app ./app
COPY bid_shared ./bid_shared
COPY alembic.ini ./alembic.ini
COPY migrations ./migrations
# 存储目录：config.py 将相对 STORAGE_DIR 固定解析到项目根（容器内 /srv），
# 显式创建并由 compose 挂载命名卷，避免容器重建丢失上传的招标文件/资产。
RUN mkdir -p /srv/storage
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
