FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /worker
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY worker.py .

RUN useradd --system --uid 10002 --no-create-home picho-worker
USER 10002:10002

CMD ["python", "worker.py"]
