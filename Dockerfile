FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY .env.example ./

ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1
RUN mkdir -p data logs
CMD ["python", "-m", "marketotify", "--env", ".env"]
