# Correccion de despliegue AWS (26-11-2026)

**Perfil predeterminado: `opendss-deployer`**. Se conserva el proyecto: productor solo local y los servicios en ocho EC2. No se han creado recursos AWS.

## Pasos directos (PowerShell 5.1+)

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\scripts\install-awscli.ps1  # Solo si no esta instalado
.\scripts\check-aws.ps1       # Preflight sin crear recursos (inicia sesion si hace falta)
.\scripts\deploy.ps1          # Inicia sesion si hace falta
.\scripts\status.ps1          # Descubre la IP dinamica de Kafka y la URL web
.\scripts\smoke.ps1 -ProducerMode Mock -BatchSize 100 -Duration 3
.\scripts\destroy.ps1         # Al terminar, evita cargos continuos
```

El script `deploy.ps1` ahora puede usar `aws login --profile opendss-deployer` (AWS CLI 2.32+) y la sesion de AWS Console; si el perfil tiene configuracion SSO utiliza `aws sso login`. No es necesario abrir una sesion antes de iniciar `deploy.ps1`.

El archivo original usaba una funcion `Aws([string[]]$a)` y pasaba un arreglo sin asignarlo explicitamente. Se sustituyo por `Invoke-Aws -Arguments @(...)`. La misma correccion se aplico a `smoke.ps1`. Se agrego deteccion de AWS CLI instalado en Program Files o LocalAppData para PowerShell que sigue con un PATH anterior.

**No borres `deploy/.state.json` manualmente** si ya se creo un bucket privado o una pila parcial. Usa `destroy.ps1` para limpiar los recursos, incluso si el stack no llego a crearse. Verifica previamente la cuenta mostrada por `get-caller-identity`.

**Limitacion:** No se han probado estos scripts en Windows ni ejecutado el despliegue real AWS desde este entorno. Los chequeos son estaticos y locales. El despliegue crea ocho EC2 y genera costos.
