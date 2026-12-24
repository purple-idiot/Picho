FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN groupadd --system --gid 10003 picho-publisher && useradd --system --uid 10003 --gid picho-publisher --no-create-home picho-publisher && mkdir -p /var/lib/picho/releases && chown -R 10003:10003 /var/lib/picho/releases
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY publisher.py .
USER 10003:10003
CMD ["python", "publisher.py"]
