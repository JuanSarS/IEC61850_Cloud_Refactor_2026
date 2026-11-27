Los archivos `.env` reales son privados y Git los ignora. Usa los archivos
`.env.example` como referencias. Si los tres archivos de servicios están
ausentes, `scripts/deploy.ps1` los inicia con credenciales nuevas compartidas
entre InfluxDB, consumidores e interfaz. Los archivos existentes se conservan.
En una configuración parcial, los archivos faltantes reutilizan el token,
la organización y el bucket de los archivos existentes.

`scripts/status.ps1` descubre las direcciones vigentes, actualiza
`config/nodes.env` y guarda el destino del productor en `config/producer.env`.
El paquete privado de EC2 incluye únicamente `influx.env`, `consumers.env`
e `interface.env` de esta carpeta.
