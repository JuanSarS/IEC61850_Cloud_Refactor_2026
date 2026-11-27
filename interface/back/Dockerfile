FROM python:3.11-slim

WORKDIR /app

COPY interface/back/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY interface/back/ .
COPY signal_processing/ ./signal_processing/

ENV PYTHONUNBUFFERED=1

EXPOSE 5050

CMD ["gunicorn", "-w", "2", "-k", "gthread", "-b", "0.0.0.0:5050", "run:app", "--timeout", "60"]
