# Informe final de validación

27 de noviembre de 2026 · America/Bogota

Se completaron las nueve etapas del prompt maestro. La última ejecución validó localmente la interfaz V3, el monitor y los cambios previos. Las pruebas de navegador utilizaron datos sintéticos y respuestas controladas. Tras la ejecución completa se revisaron las capturas y se volvió a ejecutar únicamente la prueba de navegador para verificar la codificación y las etiquetas. El despliegue AWS, la integración con servicios cloud reales y la adquisición física quedan fuera de los resultados comprobados.

## Entregables

| Área | Archivos y resultado |
| --- | --- |
| Adquisición | `producer/comtrade_source.py`, `producer/dummy_4800.py` y publicador local MU320. Remuestreo COMTRADE en memoria y perfil Mock de throughput variable con reloj de adquisición conservado. |
| Procesamiento | `signal_processing/harmonics.py` se usa en el consumidor continuo y en la API Flask. Los órdenes se limitan por Nyquist, se calculan RMS, fase, porcentaje y THD, y se conserva el estado de la ventana. |
| Persistencia | `consumers/common.py` confirma offsets tras las escrituras y recupera las ventanas pendientes mediante reentrega. Los fallos permanentes de entrada se registran con el offset de origen. |
| Infraestructura | Plantilla CloudFormation con siete roles, capacidad independiente y readiness. Empaquetado privado con productores y configuraciones administrativas excluidos. |
| Interfaz | `interface/front/` conserva uPlot, añade cursores A–B y vistas de armónicos calculados y almacenados. `interface/back/` limita el cálculo y retiene la precisión de los timestamps. |
| Monitor | `scripts/loki_monitor.ps1` y `monitor/node_probe.py` consultan fuentes por SSM y pueden exportar NDJSON. Las métricas obsoletas quedan identificadas y sin valores vigentes. |
| Operación | [README.md](README.md) contiene instalación, comandos de despliegue y recuperación, y protocolos de ensayo. [PROGRESO.md](PROGRESO.md) conserva las decisiones y pruebas de las etapas anteriores. |

## Evidencias y resultados locales

| Validación | Resultado |
| --- | --- |
| Batería completa de pytest | **73 aprobadas y 1 omitida en 77,90 s** en una sola ejecución de la batería completa. La inferencia IA se omite por defecto. [Salida de pytest](evidencia/pytest-local.txt) |
| Interfaz en Edge, escritorio y 390 px | Cursores A–B, bloqueo, selección rápida, Clarke 1:1, cálculo explícito, espectro almacenado por intervalo y fecha, y conservación del espectro anterior. Controles dentro del viewport. [Clarke de escritorio](evidencia/clarke-desktop.png) · [Armónicos en móvil](evidencia/harmonics-mobile.png) · [Salida de la prueba dirigida](evidencia/navegador-local.txt) |
| API y equivalencia espectral | La API y el consumidor dieron el mismo resultado con las mismas 960 muestras y ventana. La prueba verificó THD del 10 % en tensión y 15 % en corriente, límites de tamaño y concurrencia, Raw con nanosegundos y búsqueda de ventanas almacenadas completas. |
| Monitor administrativo | PowerShell 5.1 con AWS CLI simulado. Se probaron SSM y exportación NDJSON para los siete roles, estados de vigencia, lag por partición y latencia negativa. Las sondas Python se probaron con respuestas locales para Loki, InfluxDB y Kafka. |
| CloudFormation y Compose | `cfn-lint` para `us-east-2`, sintaxis de UserData y `docker compose config --quiet`. El preflight PowerShell validó rutas, ofertas y cuota mediante dobles. |
| SV y MU320/PTP | Autotest del parser SV y autotest MU320. La etapa 6 verificó las 24 definiciones protegidas y el bucle en vivo contra el código base. El publicador MU320 se probó con lotes 1, 10, 100, 480 y 4.800 y con Kafka simulado en loopback. |
| COMTRADE | `REF_BASE_LOC_AG99.cfg`: 20.001 muestras a 10.000 Hz y 9.601 a 4.800 Hz. Se comprobó la duración, el pico cercano a 60 Hz y la transición al segundo ciclo sin modificar los archivos originales. |
| Transporte y persistencia | Clientes locales, broker Kafka simulado, HTTP de escritura en loopback y pruebas controladas de fallos. Se ejercitaron reintentos, offsets, gzip, lotes parciales y reentrega idempotente. |

El catálogo de metadata pasó de consultas por campo y medición a una consulta conjunta de etiquetas con caché. En la interfaz se corrigieron la superposición de controles, la hora UTC en los visores históricos y el bloqueo del refresco al fijar A–B. En el monitor se corrigieron la sintaxis de PowerShell 5.1 y la serialización de valores obsoletos al exportar.

## Comandos ejecutados

```powershell
python -m pytest -q --basetemp ".venv/pytest-final-etapa9-$([guid]::NewGuid().ToString('N'))"
python sv_consumer_generic.py --self-test
.\scripts\run-producer.ps1 -Mode MU320 -SelfTest
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/stage5_6_local.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/monitor_local.ps1
cfn-lint -t deploy/aws-ec2-stack.yaml -r us-east-2
docker compose -f deploy/compose.aws.yml --profile '*' config --quiet
git diff --check
git diff --cached --check
```

Se usaron dependencias locales en `.venv/local-test`, `.venv/ui-test` y `.venv/cfn-lint`. Se ejecutaron además `node --check` en 6 archivos, análisis AST en 53 archivos Python, el parser de Windows PowerShell 5.1 en 18 scripts y `bash -n` en 8 scripts. Pasó la revisión de sintaxis del Bash de actualización y rollback de interfaz. Compose recibió IP de prueba del espacio TEST-NET. Los dos archivos PNG corresponden a un fixture de navegador, no a lecturas del laboratorio.

## Despliegue y ensayos pendientes

Ejecutar en Windows cuando se autorice el despliegue:

```powershell
.\scripts\check-aws.ps1 -Profile opendss-deployer -Region us-east-2
.\scripts\deploy.ps1 -Profile opendss-deployer -Region us-east-2
.\scripts\status.ps1
.\scripts\smoke.ps1 -ProducerMode None
.\scripts\smoke.ps1 -ProducerMode Mock -Duration 3 -BatchSize 100
.\scripts\verify-ingestion.ps1
.\scripts\verify-observer.ps1
```

| Pendiente | Qué falta medir |
| --- | --- |
| Construcción e integración Docker | El daemon no estaba disponible. Quedan por verificar las imágenes, servicios y consultas Flux contra Kafka, InfluxDB y Loki reales. |
| AWS | Cuota y capacidad efectiva de la cuenta, señales de CloudFormation, conectividad, permisos, sondas SSM reales y actualización/rollback independiente de la interfaz. |
| Hardware | Captura Npcap, tráfico SV físico, pérdidas de la adquisición, sincronización PTP y comparación con una referencia externa. Se conservan los indicadores de sincronización no validada. |
| Rendimiento | Dos ensayos de 30 minutos según el README. Medir tasas por etapa, lag, confirmaciones, latencia, CPU, RAM, disco y reinicios. |
| Seguridad/retención | Confirmar la exposición y políticas de la cuenta antes de la prueba real. Los archivos privados retirados de Git conservan su historial y los discos del laboratorio tienen retención limitada. |

La latencia de la aplicación conserva el signo y depende de la calidad de los relojes. El lag de Kafka se mide en mensajes por partición. Los ensayos locales no representan capacidad sostenida de EC2 ni conformidad formal con IEC 61000-4-7. [IEC 61000-4-7](https://webstore.iec.ch/en/publication/4226) · [Kafka consumer group operations](https://kafka.apache.org/27/operations/basic-kafka-operations/)
