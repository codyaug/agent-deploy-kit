FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY deploykit deploykit
COPY examples examples
RUN pip install --no-cache-dir '.[server,anthropic,openai]' && deploykit seed
ENV BUSINESS=examples/salon/business.yaml MODEL=scripted
EXPOSE 8000
CMD ["uvicorn", "deploykit.server:app", "--host", "0.0.0.0", "--port", "8000"]
