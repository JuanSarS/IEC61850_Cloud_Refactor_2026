# 1. Imagen base
FROM python:3.11-slim

# 2. Directorio de trabajo
WORKDIR /app

# 3. Copiar requirements.txt
COPY consumers/requirements.txt .

# 4. Instalar librerías
RUN pip install --no-cache-dir -r requirements.txt

# 5. Copiar código y archivo de configuración env
COPY consumers/common.py .
COPY consumers/consumer_metrics.py .
COPY consumers/consumer_storage.py .
COPY signal_processing ./signal_processing
