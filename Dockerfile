# Optional: run the benchmark in Docker (no local Python needed).
#   docker build -t enrichment-benchmark .
#   docker run --rm --env-file .env -v "$(pwd)/runs:/app/runs" enrichment-benchmark          (macOS/Linux)
#   docker run --rm --env-file .env -v "${PWD}/runs:/app/runs" enrichment-benchmark          (PowerShell)
#   ... enrichment-benchmark check     /  ... enrichment-benchmark analyze
# Command line only: the control panel / hand-check pages listen on 127.0.0.1 and are meant for a normal install.
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENTRYPOINT ["python", "benchmark.py"]
CMD ["run"]
