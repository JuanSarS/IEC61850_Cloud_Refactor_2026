# Influx: comandos conservados y operación
El proyecto original traía `influx/entrypoint.sh` y `influx/Dockerfile`, conservados como referencia. El script original ejecuta `influx setup` pero no inicia `influxd`; **no se utiliza como entrypoint en esta versión**. El contenedor oficial `influxdb:2.1.1` gestiona `DOCKER_INFLUXDB_INIT_*` al arrancar.

## Validar y consultar desde el host EC2 de Influx
```bash
docker compose -f deploy/compose.aws.yml --profile influx ps
docker logs influxdb --tail 100
docker exec influxdb influx bucket list --org CWS --token 'TU_TOKEN'
docker exec influxdb influx auth list --org CWS --token 'TU_TOKEN'
docker exec influxdb influx ping
```
La carpeta de persistencia está en el volumen Docker `influxdb-storage` de esa EC2. No elimines el volumen si necesitas conservar mediciones. `DOCKER_INFLUXDB_INIT_*` no reconfigura una base ya inicializada.

## Actualización para el despliegue EC2 de esta carpeta
La imagen `influxdb:2.1.1` se inicia con el perfil `influx`. Por defecto, sin `container_name`, Docker Compose nombra el contenedor `iec61850-influxdb-1`, no `influxdb`.

```bash
cd /opt/iec61850/IEC61850_Cloud_Refactor_2026
docker compose -f deploy/compose.aws.yml --profile influx ps
docker logs iec61850-influxdb-1 --tail 100
source config/influx.env
docker exec iec61850-influxdb-1 influx bucket list --org "$DOCKER_INFLUXDB_INIT_ORG" --token "$DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"
docker exec iec61850-influxdb-1 influx ping
bash deploy/check-ingestion.sh
```
El bucket actual para pruebas es `metrics` de la organización `research`; no `CWS`. Los comandos históricos anteriores permanecen como referencia, pero esos valores son antiguos.
