# Plataforma de formas de onda IEC 61850 en EC2

La plataforma adquiere formas de onda trifásicas, conserva muestras en InfluxDB y calcula Clarke y armónicos. La fundamental nominal es **60 Hz** y la adquisición nominal es **4.800 muestras/s**. Los productores SV, Mock, COMTRADE y MU320/PTP se ejecutan en Windows. Kafka y ZooKeeper, InfluxDB, almacenamiento, Clarke, armónicos, Loki e interfaz ocupan **siete EC2**. La IA queda desactivada por defecto.

[Informe de validación](VALIDACION.md) · [Registro de cambios](PROGRESO.md)

## Preparar Windows

Usa Windows PowerShell 5.1 o PowerShell 7 y Python 3.11 o superior. Desde la carpeta del repositorio, desbloquea los scripts descargados si Windows los marcó y activa el entorno local:

```powershell
Get-ChildItem .\scripts -Filter *.ps1 | Unblock-File
Set-ExecutionPolicy -Scope Process RemoteSigned
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r producer/requirements.txt -r consumers/requirements.txt -r interface/back/requirements.txt
python -m pip install pytest PyYAML cfn-lint
```

Si falta Python, ejecuta `winget install --id Python.Python.3.12 --exact` y abre otra consola. Instala Npcap para la captura física SV/MU320 y ejecuta la captura con permisos suficientes sobre el adaptador. Conserva los valores de VLAN, Grandmaster y peer de tu laboratorio. [Instalador oficial de Npcap](https://npcap.com/#download)

### AWS CLI y perfil

```powershell
.\scripts\install-awscli.ps1
aws --version
aws configure sso --profile opendss-deployer
aws sso login --profile opendss-deployer
aws sts get-caller-identity --profile opendss-deployer
```

Configura el perfil con los datos de IAM Identity Center de tu organización. Si usas un perfil de consola compatible con AWS CLI v2, usa `aws login --profile opendss-deployer`. Los scripts buscan el ejecutable de AWS CLI y solicitan iniciar sesión cuando caduca el acceso. La región predeterminada de la pila es `us-east-2`. Alternativas de instalación: `winget install --id Amazon.AWSCLI --exact` o el MSI oficial. [AWS CLI en Windows](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)

El perfil necesita permisos de CloudFormation, EC2, IAM para el rol de instancia, S3, SSM y la consulta de Service Quotas. El preflight necesita leer VPC, subredes, rutas, tipos, instancias y reservas de capacidad.

### Configuración local

Los archivos de referencia están en [config/](config/). Conserva los `.env` existentes. Al desplegar por primera vez, el empaquetador inicializa los archivos de servicio ausentes y reutiliza las credenciales compartidas cuando ya existen. `status.ps1` actualiza los endpoints y genera `config/nodes.env` a partir de AWS.

| Archivo | Parámetros principales |
| --- | --- |
| `producer.env` | `KAFKA_BOOTSTRAP`, `DEFAULT_TOPIC`, `OBSERVER_TOPIC`, `UI_PUBLIC_URL`, `MU320_BATCH_SIZE`. El entorno del proceso tiene precedencia. MU320 admite los parámetros Kafka SASL/TLS de su publicador, cuando el broker se configura de forma compatible. |
| `influx.env` | Usuario de arranque, contraseña y token, organización, bucket y retención. El perfil inicial usa retención de un día cuando se inicializa el volumen. |
| `consumers.env` | `INFLUX_TOKEN`, `INFLUX_ORG`, `INFLUX_BUCKET`, `default_topic`, autenticación Loki, parámetros DSP y persistencia. |
| `interface.env` | Credenciales Influx, `INFLUX_QUERY_TIMEOUT_MS`, `METADATA_CACHE_TTL_SEC`, `DEFAULT_MAX_POINTS`, `MAX_QUERY_POINTS`, `SAMPLE_INTERVAL_US`, `HARM_ANALYSIS_MAX_MS`, `HARM_ANALYSIS_MAX_SAMPLES` y `MEASURE_POINT_UNITS_JSON`. |
| `nodes.env` | Perfil, región, pila, IDs, IP y puertos descubiertos. |

Usa el mismo topic de datos en `DEFAULT_TOPIC` y `default_topic` y los mismos token, bucket y organización en las configuraciones de servicio. Los productores, los registros COMTRADE, los diagnósticos PTP y el estado administrativo quedan fuera del paquete EC2. Los valores retirados del índice de Git en esta refactorización siguen presentes en el historial anterior. Conserva los archivos privados fuera de los commits.

## Validar y desplegar

### Validación local

```powershell
python sv_consumer_generic.py --self-test
.\scripts\run-producer.ps1 -Mode MU320 -SelfTest
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/stage5_6_local.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests/monitor_local.ps1
python -m pytest -q --basetemp ".venv/pytest-$([guid]::NewGuid().ToString('N'))"
cfn-lint -t deploy/aws-ec2-stack.yaml -r us-east-2
```

Para validar Compose, configura valores de prueba en esta sesión y ejecuta la validación silenciosa:

```powershell
$env:PRIVATE_IP = '192.0.2.10'
$env:PUBLIC_IP = '192.0.2.11'
$env:KAFKA_HOST = '192.0.2.12'
$env:INFLUX_HOST = '192.0.2.13'
$env:LOKI_HOST = '192.0.2.14'
docker compose -f deploy/compose.aws.yml --profile '*' config --quiet
```

La prueba de navegador requiere Playwright, Edge/Chromium y los archivos CSS y ES module de uPlot 1.6.31. Para reproducirla, instala `playwright` en el entorno de pruebas, indica la carpeta de uPlot con `IEC_UI_TEST_ASSETS` y, si usas otro binario, indica su ruta en `IEC_UI_BROWSER`. Lee [VALIDACION.md](VALIDACION.md) para las evidencias y los límites de cada verificación.

```powershell
python -m pip install playwright
$assets = Join-Path (Resolve-Path .).Path '.venv/ui-test'
New-Item -ItemType Directory -Force $assets | Out-Null
Invoke-WebRequest -UseBasicParsing 'https://cdn.jsdelivr.net/npm/uplot@1.6.31/dist/uPlot.esm.js' -OutFile (Join-Path $assets 'uPlot.esm.js')
Invoke-WebRequest -UseBasicParsing 'https://cdn.jsdelivr.net/npm/uplot@1.6.31/dist/uPlot.min.css' -OutFile (Join-Path $assets 'uPlot.min.css')
$env:IEC_UI_TEST_ASSETS = $assets
python -m pytest -q tests/test_interface_browser.py --basetemp ".venv/browser-$([guid]::NewGuid().ToString('N'))"
```

### Preflight de cuenta y despliegue autorizado

Estos comandos se ejecutan **en el PC Windows**. El primero consulta AWS y la segunda operación crea recursos sujetos a cargos.

```powershell
.\scripts\check-aws.ps1 -Profile opendss-deployer -Region us-east-2
.\scripts\deploy.ps1 -Profile opendss-deployer -Region us-east-2
```

En una red distinta de la VPC predeterminada, añade `-VpcId` y `-SubnetId` con los identificadores de una subred con salida pública. `-PreflightOnly` en `deploy.ps1` permite validar la misma configuración de capacidad mediante solo lectura. Cada rol admite `-<Servicio>InstanceType` y `-<Servicio>DiskGiB`, donde los nombres son `Kafka`, `Influx`, `Loki`, `Storage`, `Clarke`, `Harmonics` e `Interface`. `-StandardInstanceType` conserva el ajuste global anterior para los roles sin una selección explícita. Se mantienen `-ProducerCidr` y `-ViewerCidr` como IPv4 `/32`.

Kafka inicia con 80 GiB gp3 y retención de 2 horas o 24 GiB por partición. Ajusta `-KafkaRetentionHours` y `-KafkaRetentionGiB` dejando espacio para el sistema y otros tópicos. InfluxDB inicia con 100 GiB gp3. Storage, Clarke, interfaz y Kafka/Influx usan `m7i-flex.large`, armónicos `c7i-flex.large` y Loki `t3.small`. El preflight verifica que los tipos estén ofrecidos en la zona de la subred. Los tipos elegibles para Free Tier pueden generar cargos según la cuenta, los créditos y el uso. [Free Tier de EC2](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-free-tier-usage.html)

CloudFormation espera señales de readiness por nodo. Los puertos públicos son Kafka `9093` y web `8080`, restringidos a los CIDR configurados. Kafka interno `9092`, InfluxDB `8086` y Loki `3101` usan la VPC. El despliegue de laboratorio usa Kafka PLAINTEXT y web HTTP. Los datos de laboratorio deben estar autorizados para ese transporte.

## Estado, IP y smoke tests

```powershell
.\scripts\status.ps1
.\scripts\update-allowlist.ps1
.\scripts\status.ps1
.\scripts\smoke.ps1 -ProducerMode None
.\scripts\smoke.ps1 -ProducerMode Mock -Duration 3 -BatchSize 100
.\scripts\verify-ingestion.ps1
.\scripts\verify-observer.ps1
```

Ejecuta `update-allowlist.ps1` cuando cambie la IPv4 pública del PC. `status.ps1` vuelve a descubrir los endpoints del stack. El smoke sin productor comprueba la disponibilidad de los nodos y la salud HTTP. El smoke con Mock comprueba también la persistencia de formas de onda y la llegada de actividad a Loki. `-ReadyWaitMinutes` controla la espera de disponibilidad, y para COMTRADE usa `-ProducerMode Comtrade -ComtradeFile REF_BASE_LOC_AG99.cfg -BatchSize 100`.

## Ejecutar productores desde Windows

```powershell
# Mock por 10 segundos y Mock continuo hasta Ctrl+C.
.\scripts\run-producer.ps1 -Mode Mock -Duration 10 -Scenario harmonics -BatchSize 100
.\scripts\run-producer.ps1 -Mode Mock -Loop -Scenario mixed -BatchSize 100

# Selección de archivo COMTRADE y reproducción continua del registro representativo.
.\scripts\run-producer.ps1 -Mode Comtrade -BatchSize 100
.\scripts\run-producer.ps1 -Mode Comtrade -File REF_BASE_LOC_AG99.cfg -BatchSize 480 -Loop

# SV genérico y reproducción desde archivos.
.\scripts\run-producer.ps1 -Mode SV -Interface 'Ethernet' -BatchSize 100
.\scripts\run-producer.ps1 -Mode PCAP -File .\capturas\ensayo.pcapng -BatchSize 100
.\scripts\run-producer.ps1 -Mode CSV -File .\producer\demo.csv -BatchSize 100

# MU320/PTP y verificación de adaptadores.
.\scripts\run-producer.ps1 -Mode MU320 -ListAdapters
.\scripts\run-producer.ps1 -Mode MU320 -Interface 'Ethernet' -Duration 60 -BatchSize 100
```

`-NoRefresh` usa el endpoint guardado y evita consultar el stack. Para MU320, `-Mu320Transport Null` captura hacia almacenamiento local. Usa `-ActivePtp` solo cuando el laboratorio autorice transmitir Pdelay. `-Mu320Args` admite argumentos originales como `--gm-id`, `--peer-id`, `--vlan`, `--spool`, `--report`, `--unsynced-topic` y `--pc-fallback`. El fallback sigue separado de las muestras con referencia PTP. Usa `python mu320_productor_windows_final.py --help` para los parámetros de tolerancia y captura. Los informes se almacenan localmente.

`-BatchSize 1` conserva mensajes individuales. Los tamaños de 2 a 4.800 usan `iec61850.samples.batch.v1`, con vaciado del lote final parcial. A 4.800 muestras/s un tamaño de 100 equivale nominalmente a 48 mensajes/s y 4.800 a 1 mensaje/s. COMTRADE usa remuestreo polifásico antes de reproducir, preserva la escala de las muestras y usa un reloj sintético que avanza entre ciclos.

## Usar la interfaz

Abre la URL impresa por `status.ps1`. En **Series y Clarke**, selecciona el punto, la duración y modo Raw. Elige A o B en el selector **Cursor activo** y haz clic sobre la gráfica. Los cursores aparecen en todas las series temporales. Selecciona 1, 2, 6 o 12 ciclos, o todo el intervalo, y fija la selección para pausarla durante el refresco. Un resumen agregado está identificado en la vista y sirve para intervalos extensos. Las magnitudes conservan su escala original y las unidades verificadas se configuran por punto. La API usa UTC y la interfaz muestra Colombia y tiempo relativo.

En **Armónicos calculados**, selecciona el mismo MeasurePoint y pulsa **Calcular A–B**. El backend consulta el intervalo `[A, B)` sin decimar y limita la duración y la concurrencia. En **Armónicos almacenados** elige último completo, A–B o fecha histórica en Colombia. La vista informa cuándo termina el espectro y cuánto tiempo ha transcurrido. Selecciona fase, RMS o porcentaje y oculta H1 si necesitas ver mejor los órdenes superiores.

El núcleo compartido usa ventanas de 12 ciclos por defecto, FFT para rejillas completas y coherentes, y mínimos cuadrados para instantes irregulares admisibles. La evaluación distingue muestreo de throughput, limita órdenes por Nyquist, calcula RMS, THD y calidad. Usa `HARM_FS`, `HARM_DSP_WINDOW_CYCLES`, `HARM_DSP_OVERLAP`, `HARM_DSP_MAX_ORDER`, `HARM_WINDOW`, `HARM_AUTO_FS`, `HARM_MIN_COVERAGE` y `HARM_MAX_GAP_INTERVALS` para configuración del DSP. `HARM_IDLE_FLUSH_SEC` controla el vaciado tras inactividad del consumidor. El método es de laboratorio y su validación local no constituye certificación IEC. [IEC 61000-4-7](https://webstore.iec.ch/en/publication/4226)

Para escritura, `IEC_WRITE_BATCH_MS`, `IEC_WRITE_BATCH_SAMPLES`, `IEC_WRITE_CHUNK_POINTS`, `IEC_WRITE_ATTEMPTS` y `IEC_WRITE_TIMEOUT_MS` ajustan tamaño, espera y reintentos. La entrega es al menos una vez con claves idempotentes y offsets Kafka confirmados tras la escritura.

## Monitor, recursos y recuperación

En una PowerShell local:

```powershell
.\scripts\loki_monitor.ps1 -Once
.\scripts\loki_monitor.ps1 -RefreshSeconds 8 -LatencySeconds 15 -LagSeconds 30 -ResourcesSeconds 60
.\scripts\update-interface.ps1
```

El monitor usa AWS SSM Run Command. Lee actividad desde Loki, latencia firmada desde InfluxDB, lag en mensajes directamente desde Kafka y CPU/RAM/disco/carga de EC2 y contenedores. `-ActivityStaleSeconds` controla caducidad, `-Once` captura una ronda, `-DurationSeconds` acota la sesión y `-ExportPath` guarda NDJSON. Distingue `ACTIVE`, `INACTIVE`, `STALE`, `NO DATA` y `ERROR`. Las muestras capturadas, ofertadas, confirmadas, procesadas y persistidas representan etapas distintas. En armónicos se cuentan puntos escritos y ventanas. Los timestamps de productor y consumidor provienen de relojes distintos y la latencia firmada puede ser negativa.

La actualización independiente solo reinicia el nodo de interfaz y revierte los archivos ante fallo de salud. Usa `-KeepArtifact` si necesitas retener su ZIP privado. Dentro de una EC2, mediante una sesión administrativa autorizada, reemplaza `interface` por el rol del nodo al verificar el servicio:

```bash
cd /opt/iec61850/IEC61850_Cloud_Refactor_2026
sudo bash deploy/check-node.sh interface
sudo journalctl -u iec61850-node.service -n 80 --no-pager
sudo docker ps -a
sudo docker stats --no-stream
sudo systemctl restart iec61850-node.service
```

Reinicia solo después de guardar el diagnóstico y verificar que la sesión acepta la breve interrupción. Revisa `OOM`, reinicios, lag, latencia firmada, disco y recursos del host antes de atribuir la causa de un 502 o una caída de throughput.

## Evidencias de un ensayo autorizado

Crea una carpeta local y arranca el monitor en una segunda consola antes del productor:

```powershell
New-Item -ItemType Directory -Force .\evidencia-lab | Out-Null
.\scripts\loki_monitor.ps1 -DurationSeconds 1900 -ExportPath .\evidencia-lab\nominal.jsonl
```

Tras la primera ronda, lanza 30 minutos nominales en la consola de productor:

```powershell
.\scripts\run-producer.ps1 -Mode Mock -NoRefresh -Duration 1800 -BatchSize 100 -Scenario harmonics |
    Tee-Object .\evidencia-lab\productor-nominal.txt
```

En una segunda corrida, con archivo de monitor distinto, prueba throughput variable:

```powershell
# Consola del monitor
.\scripts\loki_monitor.ps1 -DurationSeconds 1900 -ExportPath .\evidencia-lab\variable.jsonl

# Consola del productor después de la primera ronda del monitor
.\scripts\run-producer.ps1 -Mode Mock -NoRefresh -Duration 1800 -BatchSize 100 -Scenario harmonics -ThroughputProfile variable |
    Tee-Object .\evidencia-lab\productor-variable.txt
```

La segunda corrida ofrece 4.800, 3.600 y 2.400 muestras/s en tramos repetidos de 20 s y conserva el reloj de adquisición sintético de 4.800 Hz. `SyntheticDropped` identifica las omisiones programadas. Compara tasas, muestras confirmadas, persistencia, lag, latencia, errores, CPU, RAM y disco por tramo. Conserva también tiempos UTC de inicio y fin, configuración de lote, captura de las gráficas y el JSON de un espectro:

```powershell
$ui = ((Select-String -LiteralPath config/producer.env -Pattern '^UI_PUBLIC_URL=').Line -split '=',2)[1]
$body = @{measure_point='MOCK_GE_MU_4800';scope='latest'} | ConvertTo-Json -Compress
Invoke-RestMethod -Uri "$ui/api/v1/harmonics/stored" -Method Post -ContentType 'application/json' -Body $body |
    ConvertTo-Json -Depth 12 | Set-Content -Encoding UTF8 .\evidencia-lab\espectro.json
```

## Retirar la infraestructura

Exporta lo necesario antes de ejecutar:

```powershell
.\scripts\destroy.ps1
```

El script identifica la pila y el bucket gestionado con `deploy/.state.json` y pide escribir `DELETE`. `-Yes` omite esa confirmación cuando autorizas explícitamente la operación. Eliminar la pila elimina sus discos de datos. Comprueba el estado final y los recursos de facturación desde tu cuenta AWS.
