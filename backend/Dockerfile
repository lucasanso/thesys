FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr-eng tesseract-ocr-por ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 10001 thesys \
    && install -d -m 0700 -o thesys -g thesys /srv/thesys /srv/models
ENV TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata
WORKDIR /app
COPY requirements.txt requirements-semantic.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-semantic.txt
COPY thesys ./thesys
RUN chmod -R a+rX /app/thesys
USER thesys
