# IEC 61850 Sampled Values | Cloud-Native EC2 | Refactor V2.1 (correccion AWS CLI/login)

**Fecha de versión:** 26 de noviembre de 2026. **Estado:** pruebas locales parciales correctas; infraestructura AWS **NO desplegada ni validada**. Este entregable conserva los algoritmos de la tesis y se concentra en refactor de carpetas, transporte por lotes, observabilidad y automatización del laboratorio.

## 1. Arquitectura y condiciones obligatorias

```text
LABORATORIO, COMPUTADOR WINDOWS (NUNCA EN AWS)
  Merging Unit GE/Reason -- SV 0x88BA --> sv_consumer_generic.py
  o PCAP/CSV/COMTRADE/DUMMY -----------^        | 4.800 muestras eléctricas/s
                                               | Kafka TCP/9093 (IPv4 pública actual)
AWS: VPC, 8 EC2 independientes                 v
  EC2 1: Kafka + ZooKeeper + observer-hub  -> tópico CWSproyect + iec-observer
              | Kafka privado 9092                | eventos observador
              +--> EC2 2: Storage ----------------+--> EC2 6: Loki + proxy BasicAuth
              +--> EC2 3: Clarke -----------------+
              +--> EC2 4: Armónicos --------------+
              +--> EC2 5: IA histórico -----------+
                     | InfluxDB 8086 privado      |
              EC2 7: InfluxDB <-------------------+
              EC2 8: interfaz web 8080, backend interno
```

**Agrupación:** `--batch-size N` indica **N muestras eléctricas dentro de cada mensaje Kafka**. No cambia la señal ni su frecuencia lógica. Por ejemplo, a 4.800 muestras/s:

| `--batch-size` | Muestras eléctricas/s | Mensajes Kafka/s esperados |
|---:|---:|---:|
| 1 | 4.800 | 4.800 |
| 100 | 4.800 | 48 |
| 480 | 4.800 | 10 |
| 4.800 | 4.800 | 1 |

Las tasas son **objetivos nominales**, no garantías físicas. Windows, Python, Internet, Kafka y los consumidores pueden introducir jitter, cola o pérdida. La tasa real se mide por el observador y por la persistencia. Un único lote de 4.800 demora aproximadamente un segundo en completarse y puede aumentar la latencia; se aumentó el límite de tamaño de mensaje de Kafka para admitirlo. Un lote parcial al terminar se publica igualmente. `--batch-size 1` conserva el JSON de muestra individual; los demás usan `iec61850.samples.batch.v1`, cuyo campo `samples` contiene los registros originales. El único cambio común de los consumidores es expandir ese sobre y realizar escrituras por lote.

**Costos y seguridad:** se crean 8 EC2 con IPv4 **dinámicas**, no Elastic IP, NAT Gateway, ALB, MSK ni ECS. Todas las IPv4 públicas asignadas **generan cargos**, aunque cambien. AWS indica USD 0,005 por IPv4/hora, de modo que solo las ocho IP suponen USD 0,04/h, además de ocho EC2, EBS, tráfico y S3. Las instancias se encuentran en una subred pública para instalar Docker sin NAT. Los SG solo admiten tráfico público en Kafka TCP/9093 desde el `/32` del productor y web TCP/8080 desde el `/32` del lector; InfluxDB, Loki y Kafka 9092 solo usan enlaces privados. **Kafka no tiene TLS ni autenticación** y la interfaz usa HTTP; esto es un laboratorio con señales sintéticas, NO una infraestructura apta para datos sensibles ni control/protección en tiempo real.

## 2. Primer uso en Windows / PowerShell

Descomprime el ZIP y abre PowerShell **en la carpeta** `IEC61850_Cloud_Refactor_2026`. Todas las siguientes rutas son relativas a esa carpeta.

### 2.1 Instalar AWS CLI v2 y Python

Instala AWS CLI v2 con el script incluido (usa `winget`):

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\deploy\install-awscli.ps1
```

Alternativa oficial:

```powershell
winget install --id Amazon.AWSCLI --exact
```

Si no tienes `winget`, descarga el MSI **oficial** de `https://awscli.amazonaws.com/AWSCLIV2.msi` y ejecútalo. **Cierra y reabre PowerShell** después de instalar AWS CLI, y comprueba:

```powershell
aws --version
```

Instala Python 3.12 si no está disponible:

```powershell
winget install --id Python.Python.3.12 --exact
python --version
```

Crea un entorno virtual solo en tu computador:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r producer\requirements.txt
python -m pip install pytest
```

`producer/requirements.txt` incluye Scapy, confluent-kafka y el lector de COMTRADE. Npcap y ejecución como Administrador solo son necesarios para captura **SV física**, no para mock/COMTRADE/CSV. Para un PC conectado a la Merging Unit, seleccionar la interfaz Ethernet con `python sv_consumer_generic.py --list-ifaces`.

### 2.2 Configurar AWS / iniciar sesión

Necesitas una cuenta AWS con permisos de CloudFormation, EC2, IAM (crear rol y `iam:PassRole`), VPC, S3 y Systems Manager. Recomendado: permisos delegados mediante **IAM Identity Center (SSO)**, no claves root.

```powershell
# Opcional: comprueba la sesion actual antes de desplegar
aws sts get-caller-identity --profile opendss-deployer

# Si NO tienes sesion, despliega directamente; el script abre aws login
.\deploy\deploy.ps1

# Alternativa manual para login con navegador de consola AWS
aws login --profile opendss-deployer

# Si tu perfil usa IAM Identity Center, se utiliza aws sso login
```

Los scripts `deploy.ps1`, `destroy.ps1`, `status.ps1` y `smoke.ps1` llaman a `ensure-auth.ps1`, que localiza AWS CLI aunque Windows no haya actualizado PATH, comprueba la identidad y, si la sesion esta vencida, abre el navegador por `aws login --profile opendss-deployer`. Para perfiles previamente configurados con IAM Identity Center usa `aws sso login` (si aun no esta configurado, ejecuta `aws configure sso --profile opendss-deployer`). No se guardan credenciales AWS en el ZIP. **El perfil predeterminado es `opendss-deployer` y puede cambiarse con `-Profile`.**

### 2.3 Pruebas locales gratuitas

```powershell
python sv_consumer_generic.py --self-test
python -m pytest -q tests\test_batch_and_comtrade_v2.py
```

No requieren AWS. Puedes inspeccionar las tres parejas COMTRADE aportadas en `producer/comtrades/`; admite tantas parejas `.cfg/.dat` adicionales como coloques allí.

## 3. Crear todas las EC2 desde CLI

**ANTES:** verifica precios de EC2/EBS y cuotas; necesitarás VPC por defecto con subred pública y ruta a Internet Gateway. El script detecta automáticamente la IP pública del computador y establece las reglas de entrada de los grupos de seguridad. Si la cuenta no tiene VPC por defecto, añade `-VpcId vpc-... -SubnetId subnet-...` (subred **pública** de esa VPC).

```powershell
.\deploy\deploy.ps1 -Profile opendss-deployer -Region us-east-1
```

Esto hace lo siguiente: revisa credenciales, genera contraseñas y token **nuevos y locales**, crea bucket S3 privado temporal, empaqueta **solo los servicios cloud** (el productor y sus grabaciones no se suben), lanza CloudFormation `deploy/aws-ec2-stack.yaml` y crea ocho EC2; `UserData` descarga el paquete privado y `systemd` ejecuta los perfiles de `deploy/compose.aws.yml`. El despliegue genera costos **desde que se crean los recursos**.

Tras el despliegue (las construcciones Docker pueden continuar):

```powershell
.\deploy\status.ps1
```

**Resultado:** imprime el enlace de la interfaz `http://IP_ACTUAL:8080` y el destino de Kafka `IP_ACTUAL:9093`. **Además crea/actualiza `config/producer.env`** en tu PC. Todos los productores `sv_consumer_generic.py` lo leen al iniciarse, sin tener que escribir ni guardar la IP a mano.

Para inspeccionar por AWS CLI sin usar SSH:

```powershell
aws cloudformation describe-stacks --stack-name iec61850-lab-2026 --region us-east-1 --profile opendss-deployer
aws ec2 describe-instances --filters "Name=tag:ResearchRole,Values=kafka" --profile opendss-deployer --region us-east-1
aws ssm describe-instance-information --profile opendss-deployer --region us-east-1
```

Para verificar qué puertos se abrieron:

```powershell
aws cloudformation describe-stack-resources --stack-name iec61850-lab-2026 --profile opendss-deployer --region us-east-1
```

Los SG creados son `KafkaSG` (9093 público por `/32` y 9092 privado), `InterfaceSG` (8080 público por `/32`), `InfluxSG` (8086 solo SG internos) y `LokiSG` (3101 solo SG de consumidores y Kafka). Ninguna entrada SSH/22 está permitida. El puerto Kafka **interno** es 9092 y el **externo para productor local** es 9093.

Si cambia la IP pública del PC después del despliegue, actualiza **Kafka y la web** al `/32` actual sin destruir EC2:

```powershell
.\deploy\update-allowlist.ps1
.\deploy\status.ps1
```

Si una EC2 cambia su IPv4 pública por reinicio, `status.ps1` descubre la nueva. El broker necesita reiniciarse para anunciar el nuevo listener; `start-node.sh` lo hace al arrancar la máquina. No se garantiza IP estable ni DNS persistente.

## 4. Prueba smoke de infraestructura + extremo a extremo

Primer paso: permite a las EC2 terminar de instalar Docker y dependencias. `smoke.ps1` comprueba por Systems Manager, **una máquina a la vez**, que estén levantados Kafka/ZooKeeper/hub, InfluxDB, Loki/proxy, los cuatro consumidores/sidecars y la interfaz; prueba HTTP de la API, ejecuta el productor local, consulta InfluxDB y confirma en Loki observaciones del productor y consumidores.

```powershell
.\deploy\smoke.ps1 -ProducerMode Mock -BatchSize 100 -Duration 3
```

La prueba genera 14.400 muestras lógicas con 3 segundos de señal a 4.800/s y un evento sintético de fase A entre los segundos 2,00 y 2,25. Para verificar un lote de un segundo:

```powershell
.\deploy\smoke.ps1 -ProducerMode Mock -BatchSize 4800 -Duration 3
```

Prueba *solo infraestructura* sin enviar señales:

```powershell
.\deploy\smoke.ps1 -ProducerMode None
```

La prueba declara **FAIL** si faltan servicios, si no hay registros en Influx o no llega telemetría a Loki. Un PASS no demuestra latencia baja ni que los cuatro consumidores sostengan 4.800 muestras/s indefinidamente; examina `samples_per_s`, `kafka_messages_per_s`, backlog y contadores de errores.

## 5. Productores (siempre locales)

Puedes lanzar los modos con un mismo script:

```powershell
# 4.800 muestras/s; un mensaje Kafka cada 100 muestras
.\deploy\run-producer.ps1 -Mode Mock -BatchSize 100 -Duration 10 -Scenario mixed

# 4.800 muestras/s; un mensaje Kafka con 4.800 muestras (aprox. 1 mensaje/s)
.\deploy\run-producer.ps1 -Mode Mock -BatchSize 4800 -Duration 10 -Scenario harmonics

# Onda trifásica con caída de fase A + sobrecorriente sintética
.\deploy\run-producer.ps1 -Mode Mock -BatchSize 100 -Duration 10 -Scenario fault

# Seleccionar por menú uno de TODOS los .cfg/.dat en producer/comtrades
.\deploy\run-producer.ps1 -Mode Comtrade -BatchSize 100

# Elegir COMTRADE directamente por archivo sin preguntar
.\deploy\run-producer.ps1 -Mode Comtrade -BatchSize 100 -File resultadosHCS.cfg

# Captura de tramas IEC 61850 desde equipo físico (requiere Npcap y Admin)
.\deploy\run-producer.ps1 -Mode SV -BatchSize 100 -Interface 'Ethernet'

# Reproducir PCAP/PCAPNG y CSV
.\deploy\run-producer.ps1 -Mode PCAP -BatchSize 100 -File .\capturas\mu01.pcapng
.\deploy\run-producer.ps1 -Mode CSV -BatchSize 100 -File .\producer\demo.csv
```

Opcionalmente, usar directamente Python; descubre el broker desde `config/producer.env`:

```powershell
python sv_consumer_generic.py --dummy-4800 --dummy-duration 10 --batch-size 100 --dummy-scenario mixed
python sv_consumer_generic.py --comtrade --batch-size 480 --comtrade-dir .\producer\comtrades
```

La grabación COMTRADE conserva la escala de canales según la librería, el origen de datos y los offsets temporales nativos. **El replay a 4.800 registros/s NO equivale a que el archivo original estuviera muestreado a 4.800 Hz**: no se interpola, se reproducen sus muestras a otra cadencia si las frecuencias difieren. Los timestamps emitidos se construyen para el replay. El selector valida que haya `.cfg` junto a `.dat`; de lo contrario no ofrece ese par. Para automatizar pruebas smoke COMTRADE, debes indicar archivo:

```powershell
.\deploy\smoke.ps1 -ProducerMode Comtrade -ComtradeFile resultadosHCS.cfg -BatchSize 100
```

**No se generan ni se etiquetan fallas reales**: `is_test=true` en ambos modos sintéticos/replay. Para el mock: `MeasurePoint=MOCK_GE_MU_4800`. Para COMTRADE: `MeasurePoint=COMTRADE_<nombre_archivo>`.

## 6. Observabilidad externa con Loki (sin registrar cada muestra)

- Productor local: `KafkaOutput` cuenta muestras ofertadas, Kafka envelopes y confirmaciones. **Una telemetría por segundo**, en tópico `iec-observer`; `observer-hub` la reenvía por VPC privada a Loki, sin abrir públicamente Loki.
- Cada consumidor: `consumers/common.py` contabiliza muestras procesadas y mensajes Kafka y escribe **una pequeña instantánea JSON por segundo** en volumen compartido. Un proceso `observer-<servicio>` separado, que no procesa ondas, consulta esa instantánea cada 2 segundos y envía a Loki `active`, `samples_per_s`, `kafka_messages_per_s` y errores. Cuando deja de actualizarse, el observador reporta `active=false`.
- Registros por muestra hacia Loki quedan desactivados con `IEC_LIGHT_LOGS=1`; se conserva la capacidad de volver a activarlos en laboratorio, no recomendada a 4.800/s.
- Los observadores **no eliminan totalmente el overhead**: introducen una actualización de archivo/segundo o un evento Kafka/segundo, pero evitan una llamada de red por muestra.
- `samples_per_s` del productor representa muestras **ofertadas**, `acked_samples_per_s` las reconocidas por Kafka, y el valor del consumidor representa muestras **procesadas**. No son idénticos por definición, especialmente cuando hay cola.

Consulta observaciones y persistencia desde PC con AWS SSM:

```powershell
.\deploy\verify-observer.ps1
.\deploy\verify-ingestion.ps1
```

`verify-ingestion.ps1` busca datos del **mock**; `smoke.ps1` también soporta el punto de medición COMTRADE seleccionado. Loki recibe únicamente tasas/estados, no voltajes, corrientes ni payloads completos.

## 7. Detener y eliminar TODO al acabar

```powershell
.\deploy\destroy.ps1
```

El script usa `deploy/.state.json` para recuperar perfil, región y pila; si SSO expiró, hace login. Exige escribir `DELETE` para confirmar. Elimina stack CloudFormation y espera su eliminación, luego elimina el bucket S3 temporal. Las EC2, discos y grupos de seguridad gestionados por la pila desaparecerán. **Los datos no exportados se pierden**. Si deseas omitir la confirmación:

```powershell
.\deploy\destroy.ps1 -Yes
```

Verifica también en consola Billing y EC2 que no queden recursos externos a la pila. **No borres `deploy/.state.json` antes de destruir la pila**. Este script no elimina tu productor ni archivos locales.

## 8. Inventario mínimo

```text
sv_consumer_generic.py                Captura SV/PCAP y dispatcher local; parser IEC no reescrito
producer/dummy_4800.py               Señal trifásica 60 Hz, armónicos, evento de prueba
producer/comtrade_source.py           Selección, lectura y replay COMTRADE (helper histórico reutilizado)
producer/comtrades/*.{cfg,dat}        Tres pares de ejemplo originales
producer/batching.py                 Sobre Kafka en batches con compatibilidad N=1
producer/runtime_config.py           Carga config/producer.env local
deploy/install-awscli.ps1             Instalación AWS CLI v2 Windows
deploy/ensure-auth.ps1                Login automático si la sesión expiró
deploy/deploy.ps1                     Montaje CloudFormation
deploy/status.ps1                     IP actuales; URL interfaz; productor.env
deploy/update-allowlist.ps1           Actualizar /32 local si cambia IP
deploy/smoke.ps1                      Prueba AWS + productores + Influx + Loki
deploy/run-producer.ps1               Ejecución local unificada
deploy/verify-observer.ps1            Validación Loki
deploy/destroy.ps1                    Eliminación y limpieza
deploy/aws-ec2-stack.yaml            Ocho EC2, IAM roles, SG y comandos bootstrap
deploy/compose.aws.yml               16 servicios, perfiles para cada EC2
monitor/sidecar.py                    Observa snapshot de consumidor (no cada registro)
monitor/hub.py                        Relé Kafka -> Loki para observadores locales
consumers/common.py                  Única adaptación común a batches + observabilidad
consumers/consumer_*.py              Funciones de cálculo originales sin cambios
interface/*                           Backend/JS originales
```

**Validación pendiente:** esta sesión no dispone de las credenciales del usuario, Docker ni un entorno PowerShell/AWS para ejecutar el despliegue; tampoco se pudo descargar la dependencia `comtrade` por ausencia de salida de red en el entorno de compilación. Por tanto los scripts de PowerShell, Docker y los COMTRADE reales necesitan la primera ejecución en tu PC/AWS. La guía de resultados está en `VALIDACION.md`.
