# PW Hub: hub API + MCP connector, and the runner (same image). The code is the checkout, mounted at /app.
FROM python:3.12-slim
COPY hub/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt
ENV PWHUB_DOCKER=1 PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
EXPOSE 8789
CMD ["python", "hub/hub.py", "serve"]
