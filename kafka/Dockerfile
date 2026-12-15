FROM python:3.12-slim
WORKDIR /app
COPY kafka/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY kafka/ ./kafka/
ENV PYTHONPATH=/app
