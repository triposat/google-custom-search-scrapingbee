FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY cse_adapter.py .
EXPOSE 8000
USER nobody
CMD ["python", "-m", "uvicorn", "cse_adapter:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
