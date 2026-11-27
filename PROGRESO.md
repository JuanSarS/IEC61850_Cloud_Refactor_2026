# Progreso de las etapas 1 a 9

**Fecha de ejecución:** 27 de noviembre de 2026, hora de Colombia.

## Cambios entregados

| Etapa | Cambios |
| --- | --- |
| 1. Auditoría y saneamiento | Corregidas las rutas de PowerShell, el empaquetado y las referencias de pruebas. El estado administrativo se resuelve en `deploy/.state.json` y se sigue leyendo el estado anterior de `scripts/.state.json` cuando existe. El ZIP privado usa una lista de inclusión y normaliza los scripts Bash. |
| 2. Muestreo y COMTRADE | Reproducción a 4.800 Hz con filtro antialias y remuestreo polifásico por registro. La selección, el tamaño de lote y el bucle siguen disponibles. Se conserva la tasa original y el reloj de reproducción avanza entre repeticiones. |
| 3. Armónicos | Núcleo compartido en `signal_processing/`, ventanas por tiempo y espectros RMS de los canales disponibles. `HarmonicSpectra` guarda un punto multicampo por canal y ventana. El backend actual adapta el almacenamiento compacto a la consulta de series existente. |
| 4. Confiabilidad | Lotes acotados, gzip, reintentos limitados, backpressure, confirmación explícita de offsets, salida controlada y trazabilidad temporal. La prueba de reentrega comprueba las claves idempotentes de InfluxDB. |

Los cinco archivos `config/*.env` existían en Git. Se retiraron del índice y se verificó que sus archivos locales coinciden con la versión de partida. Los valores siguen presentes en el historial anterior. La auditoría de coincidencias con los tokens y contraseñas locales en otros archivos registrados no encontró coincidencias. El ZIP privado conserva las tres configuraciones requeridas por EC2 y deja fuera productores, datos de captura, archivos administrativos y el componente de IA predeterminado.

## Armónicos

El núcleo conserva 60 Hz como fundamental nominal. La cadencia efectiva se determina a partir de los timestamps y se contrasta con la tasa declarada y la secuencia o `smpCnt` cuando están disponibles. La ruta FFT vectorizada se usa para rejillas coherentes y completas. La ruta de mínimos cuadrados usa los instantes de adquisición para ventanas admisibles con pérdidas, jitter o duración no coherente. El límite superior queda por debajo de Nyquist. El THD se calcula sobre los órdenes disponibles respecto a la fundamental RMS. La fase en componentes insignificantes y el THD sin fundamental medible quedan ausentes.

Los valores iniciales son 12 ciclos (200 ms), 0 % de solapamiento y 25 órdenes. La cobertura mínima es 80 % y la separación máxima es cinco intervalos de muestra. Las ventanas incluyen inicio, fin, conteos, cobertura, método, tasa efectiva, frecuencia observada cuando se puede estimar y razones de calidad. Las ventanas inválidas quedan registradas sin espectro numérico. El consumidor tolera reordenamiento de hasta 2 ms al cerrar ventanas.

| Parámetro | Valor inicial |
| --- | --- |
| `HARM_FS` | `4800`, frecuencia nominal para contrastar la adquisición |
| `HARM_DSP_WINDOW_CYCLES`, `HARM_DSP_OVERLAP`, `HARM_DSP_MAX_ORDER` | `12`, `0`, `25`. Se usan estas variables para conservar intactos los valores anteriores de los archivos locales. |
| `HARM_MIN_COVERAGE`, `HARM_MAX_GAP_INTERVALS`, `HARM_WINDOW` | `0.80`, `5`, `rect`. Se admite ponderación `hann`. |
| `HARM_IDLE_FLUSH_SEC` | `0`, conserva la ventana pendiente durante interrupciones. Puede habilitarse para terminar reproducciones finitas tras un intervalo sin datos. |

El esquema `Harmonics` histórico contiene amplitudes pico. La API existente las convierte a RMS y presenta los espectros nuevos de calidad válida con los mismos campos. Los espectros nuevos degradados e inválidos mantienen su estado en `HarmonicSpectra`. Los clientes que consulten InfluxDB directamente deben leer el esquema compacto. Los cálculos bajo demanda, los cursores y las nuevas vistas corresponden a una etapa posterior.

El método se validó con señales analíticas. La conformidad normativa queda fuera de esta validación. [IEC 61000-4-7](https://webstore.iec.ch/en/publication/4226) · [IEEE 519-2022](https://standards.ieee.org/ieee/519/10677/) · [SciPy resample_poly](https://docs.scipy.org/doc/scipy/reference/generated/scipy.signal.resample_poly.html) · [National Instruments, FFT y ventanas](https://www.ni.com/en/shop/data-acquisition/measurement-fundamentals/analog-fundamentals/understanding-ffts-and-windowing.html)

## Entrega y tiempos

Las escrituras usan confirmación HTTP síncrona y luego confirman offsets por partición. La entrega es al menos una vez. En armónicos el offset conserva el sobre más antiguo que aporta datos pendientes y sus metadatos registran el inicio de la próxima ventana por punto de medida. Una fuente inactiva puede retener el offset mientras haya muestras pendientes. Al reiniciar, los espectros ya confirmados se omiten y los pendientes se reconstruyen desde Kafka. La retención de Kafka limita la recuperación si una interrupción se prolonga. Los rechazos permanentes de entrada se registran en `ingestion_rejections` con tópico, partición, offset e índices afectados.

`latency_ms` conserva el signo. Usa primero el reloj del productor inmediatamente antes de preparar y encolar el sobre en Kafka, luego el timestamp de preparación de muestra y, como último recurso, la adquisición. `latency_origin` identifica la referencia utilizada y `acquisition_age_ms` conserva la edad de la muestra por separado. El reloj monotónico mide procesamiento y escritura local. La sincronización entre hosts queda sin verificar. La confirmación de entrega de Kafka se cuenta por callback del productor.

## Verificación local

| Comprobación | Resultado |
| --- | --- |
| Batería local de pytest | 49 aprobadas y 1 omitida. La inferencia IA se reserva para ejecución explícita. |
| `REF_BASE_LOC_AG99.cfg` | 20.001 muestras a 10.000 Hz, 9.601 a 4.800 Hz y diferencia de duración menor a un intervalo de salida. La fundamental se conservó dentro de 0,1 Hz respecto del original. Se verificaron el primer ciclo, el inicio del segundo y timestamps crecientes en la transición. Los hashes de los dos archivos originales coincidieron. |
| Armónicos sintéticos | 60 Hz y órdenes pares e impares conocidos. Casos uniformes, desbalance, pérdidas, duplicados, desorden, wrap de contador, discontinuidad y Nyquist. Comparación de amplitudes RMS y THD contra referencia analítica. |
| Kafka e InfluxDB locales | Clientes reales con broker Kafka simulado y HTTP local. Lotes de 1, 10, 100, 480 y 4.800, lotes finales parciales, reanudación, gzip y reintento ante HTTP 429. Fallos de persistencia, rebalanceo y apagado probados mediante dobles controlados. |
| Saneamiento | Sintaxis de 44 archivos Python, 5 JavaScript, 14 PowerShell y 7 Bash. YAML de CloudFormation y `docker compose config --quiet` válidos localmente. Descubrimiento de IP e ID probado con AWS CLI simulado. Se verificaron el contenido del ZIP y la exclusión de archivos locales. |

Para repetir la batería en un entorno de Python del proyecto desde PowerShell:

```powershell
python -m pip install pytest -r producer/requirements.txt -r consumers/requirements.txt -r interface/back/requirements.txt
New-Item -ItemType Directory -Force .venv | Out-Null
python -m pytest -q --basetemp ".venv/pytest-$([guid]::NewGuid().ToString('N'))"
```

## Cierre de las etapas 1 a 4

El daemon de Docker no estaba disponible. Quedan pendientes la construcción de imágenes y la integración con un broker Apache Kafka e InfluxDB reales, así como la validación experimental sostenida con AWS y hardware de laboratorio. Durante esta ejecución se usaron exclusivamente recursos locales. El trabajo queda listo para continuar desde la etapa 5.

## Etapa 5. Infraestructura y arranque

| Servicio | EC2 inicial | Disco gp3 cifrado |
| --- | --- | --- |
| Kafka y ZooKeeper | `m7i-flex.large` | 80 GiB |
| InfluxDB | `m7i-flex.large` | 100 GiB |
| Almacenamiento | `m7i-flex.large` | 20 GiB |
| Clarke | `m7i-flex.large` | 20 GiB |
| Armónicos | `c7i-flex.large` | 20 GiB |
| Interfaz | `m7i-flex.large` | 20 GiB |
| Loki | `t3.small` | 20 GiB |

Los parámetros `<Servicio>InstanceType` y `<Servicio>DiskGiB` son independientes en PowerShell y CloudFormation. Kafka inicia con retención de 2 horas y 24 GiB por partición, configurable con `KafkaRetentionHours` y `KafkaRetentionGiB`. La retención y el espacio del sistema comparten el disco de Kafka. La IA permanece fuera de la configuración y del paquete predeterminados.

El preflight de `scripts/check-aws.ps1` y `scripts/deploy.ps1 -PreflightOnly` usa la misma validación de solo lectura. Comprueba la subred pública, la zona, la oferta x86_64 On-Demand por tipo y la cuota regional de vCPU Standard, incluido el uso estimado de instancias activas y reservas libres. El preflight identifica errores sin sustituir tipos. En esta ejecución se usó un doble de AWS CLI. La oferta y la cuota de una cuenta real, sus permisos efectivos y la disponibilidad de capacidad al lanzar siguen pendientes de comprobación. [Cuotas On-Demand](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-on-demand-instances.html) · [Oferta de tipos por zona](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/instance-discovery.html)

CloudFormation espera la señal de cada nodo. El arranque de systemd llama al mismo chequeo ligero que el smoke test. Kafka debe responder a su CLI, InfluxDB debe haber terminado su configuración, Loki debe responder por el proxy autenticado y la interfaz debe responder en `/api/v1/health`. Para almacenamiento, Clarke y armónicos se exige una asignación Kafka y una escritura HTTP confirmada a InfluxDB, acreditadas por un indicador reciente del proceso actual. Los errores de arranque tienen plazos acotados y el diagnóstico informa el estado del contenedor, OOM y reinicios. [CloudFormation CreationPolicy](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-attribute-creationpolicy.html) · [cfn-signal](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/cfn-signal.html)

## Etapa 6. MU320 local

La integración de Kafka está en `producer/mu320_kafka.py`. Se compararon con el commit de partida las 24 definiciones de Npcap, BER/SV, PTP, secuencia y diagnóstico, además del tramo de ejecución en vivo. Todos coincidieron byte por byte. El bucle mantiene la cola de captura de 48 muestras y su plazo anterior. El tamaño configurable corresponde al mensaje de Kafka.

`config/producer.env` aporta `KAFKA_BOOTSTRAP`, `DEFAULT_TOPIC`, `OBSERVER_TOPIC` y opcionalmente `MU320_BATCH_SIZE`. Un tamaño de 1 conserva el mensaje individual y de 2 a 4.800 habilita `iec61850.samples.batch.v1`. Los sobres agrupan muestras por destino y vacían lotes parciales en la salida. Los estados de confianza originales, incluidos `timestamp_validated=false` y `ptpLocked=false`, se preservan. Las muestras sin referencia conservan el envío al tópico separado cuando se configura o el registro local. Los fallos de entrega y las confirmaciones pendientes se guardan como muestras individuales en JSONL, sin reenvío automático. Una confirmación tardía puede coincidir con una muestra ya guardada en el archivo de pendientes.

El autotest se ejecuta en Windows sin abrir Npcap ni conectarse a AWS:

```powershell
.scriptsun-producer.ps1 -Mode MU320 -SelfTest
```

Para una prueba autorizada con hardware, `-Interface` selecciona el adaptador, `-BatchSize` el tamaño Kafka y `-Duration` la duración. `-NoRefresh` usa el broker ya configurado. `-Mu320Transport Null` selecciona el registro local. `-Mu320Args` permite pasar los parámetros originales de VLAN, Grandmaster, peer, rutas de diagnóstico y tópico secundario. El envío activo de Pdelay requiere el indicador explícito `-ActivePtp`.

## Verificación local de las etapas 5 y 6

| Comprobación | Resultado |
| --- | --- |
| Batería local | 64 pruebas aprobadas y 1 omitida por la política de ejecución explícita de IA. |
| CloudFormation y Compose | `cfn-lint -t deploy/aws-ec2-stack.yaml -r us-east-2` y `docker compose -f deploy/compose.aws.yml --profile '*' config --quiet` aprobados. Bash verificó los ocho scripts UserData. |
| Disponibilidad y readiness | Preflight PowerShell 5.1 con CLI simulado, incluidos cuota insuficiente, tipo ausente, arquitectura incorrecta y subred sin Internet Gateway. Shell con Docker/HTTP simulados comprobó arranque de interfaz, fallo de salud e indicador nuevo, ausente y obsoleto del consumidor. |
| MU320 | Autotest original, comparación con el código base, lanzador en PowerShell 5.1 y pruebas de lotes 1, 10, 100, 480 y 4.800. Se probaron separación de tópicos, flags PTP, telemetría, cierre y spool ante fallos. Un cliente real de Kafka con broker simulado en loopback confirmó el intercambio LZ4. |
| Sintaxis y configuración local | 47 archivos Python, 16 PowerShell, 8 Bash y 5 JavaScript. Los cinco .env locales coinciden con el estado inicial y el paquete de EC2 excluye el código y los diagnósticos del productor. |

Comandos adicionales de reproducción local:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/stage5_6_local.ps1
python -m pytest -q --basetemp ".venv/pytest-$([guid]::NewGuid().ToString('N'))"
```

El daemon de Docker siguió sin estar disponible. Quedan pendientes la construcción de imágenes, el arranque real de EC2 y la adquisición física MU320/PTP con Npcap. La ejecución de estas etapas se limitó a validaciones locales. El punto de continuación es la etapa 7.

## Etapas 7, 8 y 9. Interfaz, monitor y cierre

- La interfaz mantiene uPlot con A–B sincronizados, selección fija, ajustes rápidos, planos Clarke con escala 1:1 y dos vistas de armónicos. La API preserva los tiempos Raw, limita duración y número de muestras, y comparte el método del proceso continuo. Los puntos con unidades verificadas se etiquetan sin reescalar las magnitudes.
- El monitor consulta actividad Loki, latencia InfluxDB, lag Kafka y recursos EC2/Docker mediante SSM. Los recursos y el lag se consultan con menor frecuencia. La salida NDJSON distingue métricas activas, inactivas, obsoletas, ausentes y con error.
- El README incluye operación Windows, arranque, recuperación, despliegue y destrucción, además de dos protocolos de 30 minutos. El perfil experimental variable conserva el reloj sintético de 4.800 Hz y contabiliza omisiones programadas.
- Una ejecución completa de pytest produjo 73 aprobadas y 1 omitida, la inferencia IA. La revisión de capturas motivó una corrección de caracteres y una comprobación dirigida de navegador. Se guardaron imágenes y logs en `evidencia/`.

El [informe final](VALIDACION.md) detalla los resultados comprobados y la validación pendiente con Docker, AWS y hardware.
