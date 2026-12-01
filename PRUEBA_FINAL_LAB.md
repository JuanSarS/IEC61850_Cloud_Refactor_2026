# Prueba física IEC 61850

## Paso 1. Verificar y actualizar el stack existente

En PowerShell 5.1, desde la raíz del repositorio, con Npcap instalado en Windows.

```powershell
python -m pip install -r producer/requirements.txt
. .\scripts\ensure-auth.ps1
Ensure-AwsSession -Profile opendss-deployer -Region us-east-2
.\scripts\check-aws.ps1 -Profile opendss-deployer -Region us-east-2
.\scripts\update-services.ps1 -Services Storage,Harmonics,Interface
```

## Paso 2. Iniciar el monitor web

```powershell
.\scripts\start-monitor-web.ps1
# Mantener abierta esta consola. El panel abre en el navegador y muestra la ruta a metrics.ndjson.
```

## Paso 3. Iniciar el productor Sampled Values

En una segunda consola del repositorio.

```powershell
.\scripts\run-producer.ps1 -Mode SV -ListAdapters
$adaptador = Read-Host 'Adaptador Scapy conectado a la Merging Unit'
.\scripts\run-producer.ps1 -Mode SV -Interface $adaptador -AppId '0x4001' -SvId MU01_MU01 -BatchSize 960 -QueueSeconds 15 -Duration 300 -NoRefresh
# Para adquisición continua, omitir -Duration 300. Verificar queue_dropped_frames, npcap_drops y delivery_errors.
# En producer-rate comprobar que samples_captured, samples_offered y samples_acked aumentan.
```

## Paso 4. Visualizar y tomar evidencias

```powershell
# Monitor > Abrir interfaz eléctrica > Measurements > MeasurePoint de la MU > Raw > Consultar.
# Revisar tensión y corriente. En ClarkeMeasurements volver a seleccionar el punto y consultar.
# Revisar planos y componentes. Seleccionar A y B y fijar el intervalo.
# Armónicos calculados > seleccionar el punto > Calcular A–B.
# Armónicos almacenados > seleccionar alcance > Consultar espectro.
# Guardar evidencias. Comprobar la ruta, el número de imágenes y las omisiones de metadata.json.
# Monitor > Guardar evidencia.
```

## Paso 5. Detener y verificar

```powershell
# Consola del productor: Ctrl+C. Comprobar el último producer-rate y sus ACK.
# Monitor: esperar Lag_messages = 0 en cada partición de storage, metrics y harmonics con estado ACTIVE.
# Guardar evidencia del monitor y comprobar que aparezca la ruta.
Get-ChildItem .\outputs -Recurse -File | Select-Object FullName,Length
# Abrir los PNG y revisar metadata.json, panel.json y metrics.ndjson. Después, Ctrl+C en el monitor.
```

## Paso 6. Destruir AWS

Solo después de verificar las evidencias.

```powershell
. .\scripts\deployment-state.ps1
$ensayo = Get-Content (Get-DeploymentStatePath) -Raw | ConvertFrom-Json
.\scripts\destroy.ps1
# Introducir DELETE cuando lo solicite y esperar "Limpieza terminada".
aws ec2 describe-instances --profile opendss-deployer --region us-east-2 --filters "Name=tag:aws:cloudformation:stack-name,Values=$($ensayo.Stack)" --query "Reservations[].Instances[].[InstanceId,State.Name]"
aws ec2 describe-volumes --profile opendss-deployer --region us-east-2 --filters "Name=tag:aws:cloudformation:stack-name,Values=$($ensayo.Stack)" --query "Volumes[].VolumeId"
# Revisar EC2 > Volúmenes, instantáneas y direcciones IP; S3 > bucket temporal; Billing > cargos por servicio.
```
