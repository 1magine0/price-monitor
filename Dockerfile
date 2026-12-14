FROM python:3.13-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY monitor ./monitor

# база зберігається в томі /app/data, тож список товарів та історія переживають перезапуск
VOLUME ["/app/data"]
CMD ["python", "-m", "monitor"]
