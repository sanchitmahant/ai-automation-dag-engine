FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml requirements.txt README.md ./
COPY src ./src
COPY web ./web
RUN pip install --no-cache-dir .
EXPOSE 8080
CMD ["uvicorn", "ai_automation_engine.api:app", "--host", "0.0.0.0", "--port", "8080"]
