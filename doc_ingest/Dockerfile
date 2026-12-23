# bima-doc-ingest: Docling parsing of a family's PDF (scripts/deploy_doc_ingest.sh).
# The build folder is doc_ingest/, with bima_buddy/ and shared-requirements.txt
# copied in by the deploy script.

FROM python:3.12-slim

# Tesseract OCR for scanned pages (Docling's TesseractCliOcrOptions).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /code

# PyTorch CPU build first (the default one ships GPU libraries, gigabytes).
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu
COPY shared-requirements.txt requirements.txt ./
RUN pip install --no-cache-dir -r shared-requirements.txt -r requirements.txt

# Docling's layout and table models, inside the image (no download at run time).
ENV DOCLING_ARTIFACTS_PATH=/opt/docling-models
RUN docling-tools models download layout tableformer -o ${DOCLING_ARTIFACTS_PATH}

COPY bima_buddy/ bima_buddy/
COPY __init__.py main.py parse.py chunking.py doc_ingest/

RUN useradd --create-home --uid 10001 appuser
USER appuser

CMD ["sh", "-c", "exec uvicorn doc_ingest.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
