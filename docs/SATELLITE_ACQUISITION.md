# Descarga y nuevas estimaciones Sentinel-2

Implementación local del 29 de noviembre de 2026; comprobación real del proveedor
el 30 de noviembre de 2026. **No publicada ni activada en Kubero por esta entrega.**
Las pruebas iniciales fueron aisladas. La comprobación posterior con credenciales
privadas aprobó OAuth, catálogo, descarga y generación de una estimación real.
La activación y el recorrido HTTP del candidato en UCT siguen pendientes.

## Comprobación real del 30 de noviembre

La estación DGA `09422003-3`, Lago Huilipilún, se consultó para noviembre de 2026.
La escena `S2C_MSIL2A_20261128T143741_N0513_R096_T18HYB_20261128T174610.SAFE`
corresponde al 28 de noviembre a las 14:53:49.915 UTC. El recorte aprobado conserva
27 de 27 píxeles válidos y genera 1,498155848986036 µg/L de clorofila-a experimental
con el modelo `mlp-evaluado-127-v1`, dentro de su intervalo de ajuste.
Es una predicción satelital; no hay medición contemporánea de terreno ni validación
externa nueva de su exactitud.

La prueba detectó que Process devuelve solo el TIFF cuando no se negocia la
respuesta. Se añadió `Accept: application/tar` para obtener también `userdata` y
mantener la comprobación estricta de escena. La regresión exige esa negociación
y rechaza un TIFF aislado sin procedencia. Se conserva soporte acotado para TAR
y multipart sin extraer archivos al sistema.

Evidencia sin credenciales: [verification.json](evidence/copernicus-live-2026-11-30/verification.json).
Las credenciales están fuera del repositorio y de las entregas, con permisos
privados. El token solo existe en memoria. La prueba no modifica producción,
no inserta resultados en la base de UCT ni demuestra el recorrido completo de su worker.

Referencias oficiales: [autenticación](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Overview/Authentication.html)
y [negociación de respuestas Process](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/ApiReference.html).

## Comportamiento

La app permite solicitar un período de hasta 31 días por lago. La API guarda un
trabajo duradero en PostgreSQL; un worker descarga y procesa recortes de las
estaciones activas. Se examinan las tres escenas más recientes por estación del
período, sin filtro de nubosidad global. Si esas tres no sirven, no se busca
indefinidamente una anterior. Una búsqueda sin escenas o con calidad insuficiente
termina con cero estimaciones y un resumen explícito.

Las nuevas predicciones se consultan en la ruta existente de estimaciones, antes
de las históricas, ordenadas por adquisición. Se muestran hasta 500 nuevas y
2.000 históricas por consulta. No se generan mediciones de terreno, pronósticos,
ejemplos sintéticos ni superficies continuas del lago. La app actualiza resultados
al finalizar; consulta el estado hasta 150 veces y después permite actualización
manual. El proceso del servidor continúa aunque se cierre la app.

Auditores pueden consultar. Solicitar descargas exige rol investigador,
supervisor o administrador, comprobado en servidor. No se modificaron cuentas.

## Procesamiento y trazabilidad

Se conserva el procedimiento usado para obtener las bandas del modelo:

- Catalog y Process de Copernicus Data Space; escena exacta verificada contra
  metadatos devueltos, sin mosaico temporal.
- Malla EPSG:32718 de 41 × 41 píxeles a 20 m, vecino más próximo, BOA FLOAT32 y
  `harmonizeValues=false`, conservando reflectancia negativa.
- SCL=6 y dataMask=1, radio de 60 m, buffer interior de 60 m respecto de celdas
  no acuáticas, centro de agua, al menos nueve píxeles y 80 % del radio válido.
  Se conservan los controles de denominadores espectrales del experimento.
- Medianas B02–B06 e inferencia JSON `mlp-evaluado-127-v1`, con checksum verificado.
  No se reentrena el modelo.
- Procedencia con escena, instante, estación, calidad, versión de procesamiento,
  SHA-256 del GeoTIFF, versión del proveedor/modelo y advertencias.

Los períodos son días de America/Santiago, incluido horario de verano; la
adquisición se guarda en UTC. Se conservan las coordenadas y su datum presunto.
SCL y el buffer pueden excluir floraciones intensas. BOA no incorpora corrección
atmosférica acuática específica; el modelo sigue siendo experimental.

## Arquitectura

| Parte | Archivo dentro de `apps/api` |
| --- | --- |
| Reglas de calidad y resultado | `domain/satellite_acquisition.py` |
| Caso de uso sin HTTP/DB | `application/acquire_satellite.py` |
| OAuth, Catalog, Process y GeoTIFF | `infrastructure/copernicus.py` |
| Cola, cuotas, leases y transacciones | `infrastructure/satellite_jobs.py` |
| HTTP autenticado | `app/satellite_acquisition.py` |
| Worker | `app/satellite_worker.py` |
| Migración aditiva | `migrations/006_satellite_acquisition.sql` |

El worker de estimaciones reutiliza la imagen API, que ya contiene Rasterio,
PostgreSQL, el modelo auditado y dependencias fijadas. No se añaden dependencias.
Se conservan Satellite y su worker Redis anteriores. La cola nueva reside en
PostgreSQL: no hay escritura dividida DB/Redis ni pérdida de un trabajo aceptado
si se reinicia la API.

## HTTP

Todas las rutas requieren sesión. Las escrituras administrativas conservan MFA
y reautenticación de cinco minutos.

- `GET /api/v1/satellite-acquisition/status`: disponibilidad, permiso, fechas
  sugeridas y UUID de idempotencia. El UUID no concede acceso ni reemplaza sesión.
- `POST /api/v1/lakes/{lake_id}/satellite-jobs`: `start_date` y `end_date` en JSON,
  cabecera UUID `X-Idempotency-Key`; devuelve 202 con el trabajo.
- `GET /api/v1/lakes/{lake_id}/satellite-jobs`: últimos veinte trabajos, sin
  solicitante, IP, claves internas o archivos.
- `GET /api/v1/lakes/{lake_id}/estimates?include_satellite=true`: incorpora predicciones y el alcance
  `historical_and_satellite_points`, con mediciones históricas separadas y no-store.
  Sin ese parámetro conserva la respuesta histórica para las apps anteriores.

Estados: queued, running, succeeded, failed. Errores: 401 sin sesión, 403 sin
permiso, 409 trabajo activo/clave reutilizada con parámetros distintos, 422 fechas,
429 cuota, 503 función deshabilitada o worker sin señal reciente.

## Seguridad, límites y recuperación

- OAuth client credentials solo en worker y token en memoria hasta vencimiento.
  HTTPS fijo con certificado verificado, sin redirecciones, proxies heredados
  ni URLs del usuario. No se guardan respuestas de error del proveedor en logs.
- Hasta veinte estaciones, tres escenas por estación, cinco páginas de cien
  escenas por búsqueda, 2 MiB por respuesta, 24 MiB descargados y diez minutos
  por intento. TIFF máximo 1 MiB y malla/CRS/tipo/dimensiones comprobados antes
  de leer píxeles. TAR sin compresión, enlaces o extracción al sistema de archivos.
- Cuatro trabajos por cuenta, ocho por IP y veinticuatro globales cada 24 horas;
  ocho pendientes como máximo y una ejecución simultánea. Contadores en DB,
  coherentes entre procesos/reinicios. No se confía en X-Forwarded-For; el ingress
  puede agrupar IP hasta verificar su topología y proxies de confianza.
- Idempotencia por cuenta/parámetros y exclusión de trabajo activo por lago.
  Lease de quince minutos, token de fencing y tres intentos como máximo. Red,
  429 y errores transitorios reintentan después de un minuto. Un worker anterior
  no puede publicar tras recuperarse el trabajo en otro intento.
- Publicación atómica de resultados/finalización; ningún error deja predicciones
  parciales. Escenas ya procesadas no se descargan nuevamente. Cambiar modelo o
  protocolo requiere una versión de procesamiento nueva, explícita.
- GeoTIFF privado en PostgreSQL, límite agregado de 1 GiB. Se retiran bytes a los
  treinta días, hash de IP al día e identidad del solicitante a los noventa días;
  quedan hash, calidad y procedencia científica. La limpieza corre con el worker:
  si se desactiva, aplicarla antes de reabrir o acordar una tarea independiente.
- Logs mínimos con UUID/códigos cerrados, sin claves, tokens, DSN, cuerpos del
  proveedor ni excepciones completas. Restringir acceso/retención en el hosting.

Antes de publicar: respaldo consistente cifrado de PostgreSQL, restauración
comprobada y revisión de imagen anterior conservada. La migración es aditiva.
Para detener: desactivar el indicador y parar el worker. No borrar tablas,
volúmenes o datos históricos como rollback. Un lease abandonado puede recuperarse
con otro worker compatible. Mantener compatibilidad del contrato móvil al revertir.

## Activación por el propietario

1. Crear un cliente OAuth **exclusivo de AquaBloom** en el
   [dashboard CDSE](https://shapps.dataspace.copernicus.eu/dashboard/). Configurar
   los secretos directamente en el almacén privado del hosting, sin chat, código,
   argumentos de consola o móvil. El código no crea suscripciones ni contrata costes.
2. Publicar la nueva imagen API y ejecutar su arranque normal para migrar a 006.
   En API habilitar `SATELLITE_ACQUISITION_ENABLED=true`.
3. Worker de estimaciones con la misma imagen API y comando
   `python -m app.satellite_worker`, sin puerto/dominio ni healthcheck HTTP.
   Variables: `SATELLITE_ACQUISITION_ENABLED=true`, `DATABASE_URL`,
   `COPERNICUS_CLIENT_ID`, `COPERNICUS_CLIENT_SECRET`. Usar un usuario de DB con
   permisos mínimos en catálogo y tablas de adquisición. No requiere
   secretos JWT/MFA de usuarios ni volumen compartido de archivos.
4. Compose incluye el perfil optativo `satellite-acquisition`; no se inicia el
   worker por defecto. Usa `SATELLITE_WORKER_DATABASE_URL` con el usuario de
   permisos mínimos; sin esa variable no arranca. La API y el worker necesitan
   el mismo indicador habilitado. El usuario del worker requiere USAGE en los
   esquemas public/satellite, SELECT en public.lakes/public.stations y
   SELECT/INSERT/UPDATE en las tres tablas satellite.acquisition_*; no necesita
   acceso a usuarios, sesiones, contraseñas, archivos ni el resto del esquema.
5. Instalar/publicar el móvil actualizado. Comprobar disponibilidad con sesión,
   solicitar un período pequeño con permiso investigador y seguir hasta finalizar.
   Contrastar ID/fecha/calidad con Copernicus y verificar 401/403 y conservación de
   las mediciones. Preparar código no acredita esta activación ni una descarga real.

## Validación

Evidencia en [verification.json](evidence/satellite-acquisition-2026-11-29/verification.json):
suite general de 188 pruebas y 32 regresiones finales aprobadas. Se contrastó la
extracción con los 162 GeoTIFF originales: mismos píxeles/medianas y diferencia
máxima cero. El móvil aprobó 391 pruebas Jest, 32 SQLite, dos de permisos, cinco
de arquitectura y exportación Android. La prueba heredada de replay TOTP ahora
reutiliza el código confirmado para evitar depender del cambio de intervalo;
no se cambió la autenticación de producción.

Las pruebas usan respuestas controladas del proveedor con GeoTIFF de ensayo,
controles de calidad y errores, autenticación/autorización HTTP, interfaz móvil y
PostgreSQL 17.12 desechable para idempotencia, concurrencia, leases, inferencia,
lectura y cuotas. No son una validación científica externa del modelo.

Ejecutar `python -m pytest -q` desde `apps/api`. Para integración definir
`TEST_DATABASE_URL` solo contra una base nueva y desechable: se insertan usuarios
y datos de ensayo. Para móvil, `pnpm check` y `pnpm export:android`.

Documentación oficial revisada:
[OAuth](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Overview/Authentication.html),
[L2A/SCL/reflectancia](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Data/S2L2A.html),
[Catalog](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Catalog.html),
[Process](https://documentation.dataspace.copernicus.eu/APIs/SentinelHub/Process/Examples/S2L2A.html).
