# Registro de comprobaciones, versión 2 (26 de noviembre de 2026)

## Confirmado localmente (sin AWS)

- `python sv_consumer_generic.py --self-test`: 3 de 3 pruebas internas del parser SV aprobadas (sin etiqueta, con VLAN, varios ASDUs).
- `python -m pytest -q tests/test_batch_and_comtrade_v2.py`: 11 pruebas pasadas (lotes de 1, 100, 127 y 4.800, reconstrucción sin pérdida, rechazo de tamaños inválidos, muestra de evento marcada como prueba, dummy 480/0,1 s, selección de pares COMTRADE y registro de tasa original).
- El generador lógico mock 4.800 muestras/s funciona localmente sin Kafka. Pruebas no implican rendimiento garantizado con un broker remoto.
- `python -m py_compile`: productor, parser, consumidores y observadores comprobados.
- Archivos CloudFormation YAML / Compose YAML comprobados con `yaml.safe_load`, sin confirmación desde API de AWS.
- Scripts `.sh` comprobados con `bash -n`.

## Requiere verificación con tu equipo / AWS

- Powershell `.ps1`, credenciales AWS, `aws cloudformation validate-template` y el lanzamiento real de EC2.
- Arranque de imágenes Docker (Kafka/ZooKeeper/InfluxDB/Loki/IA/UI), conectividad privada entre EC2 y restricciones SG.
- La librería `comtrade` no estaba instalada en el entorno de compilación y no se pudo descargar; el parser de tres archivos reales `.cfg/.dat` exige `pip install -r producer/requirements.txt` en tu PC.
- Almacenamiento Influx de batches de 4.800; rendimiento extremo a extremo de cada consumidor, especialmente IA/armónicos.
- Queries de Loki desde `check-loki.sh` y sondas SSM de `smoke.ps1`.

## Advertencias técnicas

- **4.800 es la frecuencia nominal de muestras eléctricas, no de mensajes Kafka cuando `--batch-size > 1`.**
- Las métricas de actividad no son pruebas de sincronización GNSS/PTP, ni detección de faltas eléctricas reales, ni rendimiento sostenido de toda la plataforma.
- Los cuatro consumidores mantienen la lógica eléctrica heredada; la IA continúa analizando armónicos, no clasifica fallas.
- Kafka sin TLS/SASL y web sin HTTPS solo aceptables para laboratorio restringido, no producción.
- Las 8 IPv4 públicas dinámicas de EC2 generan costos incluso sin Elastic IP.
