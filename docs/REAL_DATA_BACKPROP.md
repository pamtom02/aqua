# Catálogo real, contornos y MLP backprop

Preparado el 29 de noviembre de 2026. La publicación y la carga remota se registran
por separado al verificarlas; la presencia de estos archivos no prueba un despliegue.

## Datos y procedencia

El conjunto original de AquaBloom contiene 975 mediciones históricas DGA,
39 estaciones y 14 lagos. Las coordenadas de las estaciones tienen datum
`no_declarado`: se conservan como WGS84 presunto, sin desplazarlas al interior
de los polígonos. `status=active` permite consultar el catálogo y no acredita
que una estación siga operando en terreno.

Se incluyeron los contornos de Budi, Caburga, Calafquén, Colico, Huilipilún,
Neltume, Panguipulli, Pellaifa, Pirihueico, Pullinque, Ranco, Riñihue,
Tinquilco y Villarrica. Ningún contorno es un rectángulo de ejemplo.

- Trece provienen del [catastro DGA/MOP](https://geoportal.cl/geoportal/catalog/35252/catastro-de-lagos),
  publicado el 1 de septiembre de 2020, descargado como `Lagos.zip`.
  Conversión EPSG:32719 a EPSG:4326 con orden longitud/latitud, conservando
  vértices e islas. El registro `LAGUNA PULLINGUE` corresponde a Pullinque;
  se conserva ese nombre original en la procedencia.
- Tinquilco no figura en ese ZIP. Se empleó el polígono de la
  [relación OSM 18458964](https://www.openstreetmap.org/relation/18458964),
  consultado el 29 de noviembre de 2026 mediante Nominatim. Metadatos de la
  relación: versión 2, modificación 2025-02-24T07:04:28Z.
  **© OpenStreetMap contributors**, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/).
  El contorno OSM y sus adaptaciones se distribuyen bajo ODbL; el código tiene
  la licencia del proyecto. Mantener la atribución al mostrar/exportar este dato.

Los SHA-256 de las fuentes, pesos y particiones están en
`apps/api/resources/real-dga-v1/catalog.json`. Cada lago lleva su procedencia y la
descripción pública incluye la atribución. La app muestra esa descripción al
seleccionar el lago. Cinco estaciones quedan fuera del contorno disponible:
Caburga `09417006-0`, Colico `09405006-5`, Neltume `10103004-0`, Tinquilco
`09416005-7` y Villarrica `09420013-K` (revisar datum y
cartografía antes de corregir). Las distancias en EPSG:32719 se conservan en
`shoreline_check` y la descripción advierte el desfase.

## Arquitectura

- **Dominio:** `apps/api/domain/backprop.py` interpreta exclusivamente matrices
  JSON acotadas, escala cinco bandas BOA y ejecuta la red tanh y su salida lineal.
  No depende de FastAPI, PostgreSQL ni sklearn.
- **Aplicación:** `apps/api/application/backprop.py` construye estimaciones por
  muestra con identidad estable, fecha de escena, medición, estación y advertencias.
- **Infraestructura:** `apps/api/infrastructure/real_dataset.py` valida el bundle
  y lo carga en PostgreSQL en una transacción, con bloqueo entre procesos y
  registro de versión/checksum. Repetir la misma carga no duplica datos.
- **Presentación HTTP:** `apps/api/app/backprop.py` expone
  `GET /api/v1/lakes/{lake_id}/estimates` con autenticación existente y `no-store`.
- **Conversión fuera del servidor HTTP:** `apps/api/tools/build_real_dataset.py`.
  Requiere pyshp 3.1.9 y pyproj 3.7.2; no se añaden al runtime del servidor.

El bundle se incluye en `/app/resources/real-dga-v1`, separado del volumen
privado `/app/data` para que el montaje persistente no oculte los datos de carga.
El arranque aplica `005_real_catalog_backprop.sql` y carga el bundle incluido
en la imagen. Inserta 14 lagos, 39 estaciones, un modelo y 162 estimaciones si
no existen. Conserva usuarios, permisos, sesiones, archivos y registros EVAL.
Un lago existente con el mismo nombre se reutiliza sin sobrescribir ediciones;
un conflicto de identidad o checksum aborta la carga completa. Para actualizar
un bundle ya importado se debe preparar una nueva versión explícita.

## Modelo y límites

Se usa `mlp-evaluado-127-v1`, artefacto JSON del experimento existente, con
cinco redes de cuatro neuronas ocultas, ajuste mediante backprop y L-BFGS,
cinco bandas Sentinel-2 BOA B02–B06 y promedio en µg/L limitado inferiormente
a cero. No se reentrenó ni sustituyó por el refit de 162 muestras.

Las 162 parejas terreno/escena abarcan 12 lagos y 26 estaciones. Riñihue y
Tinquilco tienen catálogo y estaciones, pero carecen de parejas espectrales:
su respuesta no inventa predicciones. Budi no estuvo representado en las 127
muestras de ajuste; sus resultados incluyen la advertencia correspondiente.
La medición conserva su fecha sin inventar una hora de muestreo. La escena
tiene fecha/hora UTC. La dispersión entre redes no es un intervalo de confianza.

La equivalencia numérica se contrasta con las 35 predicciones temporales del
experimento original (tolerancia 1e-10). Esto verifica la implementación y no
constituye una validación ciega nueva. El modelo es experimental: MAE de
validación cruzada aproximado 0,647 y temporal 1,846 µg/L, sin superioridad
consistente sobre Huber. No acredita toxicidad, agua segura ni pronósticos.
Solo se publican estimaciones históricas en puntos; no se genera una superficie
continua del lago sin imágenes y validación espacial apropiadas.

## Seguridad y recuperación

Pesos JSON acotados y checksum verificado; no pickle ni ejecución de objetos
serializados. Consultas parametrizadas, transacciones, límites de registros,
geometrías válidas en Chile y relaciones estación/lago comprobadas. No hay
credenciales, cuentas nuevas ni cambios de roles. Se mantiene MFA y autorización
del servidor. La importación no llama servicios externos ni descarga datos al
arrancar. Las pruebas de integración usan una base PostgreSQL desechable.

Antes de actualizar la imagen, conservar la revisión anterior y realizar un
respaldo consistente privado de PostgreSQL. Una reversión de imagen conserva
las tablas añadidas; no se deben borrar datos o volúmenes. Eliminar el conjunto
requiere revisar referencias e identificadores y una operación explícita.
Quedan pendientes de validación científica el datum, las estaciones fuera del
borde, la cobertura espacial por lago y una evaluación externa del modelo.

## Evidencia técnica y estado de publicación

El [workflow 46283270627](https://github.com/pamtom02/aqua/actions/runs/46283270627)
del commit `e32769c7849e83b048aba3ddd319f58d51544910` aprobó 168 pruebas de API,
incluida PostgreSQL real (migraciones, importación repetida, conservación de
ediciones y usuarios, lectura autenticada). También pasaron los servicios de
procesamiento, las tres construcciones de imagen y sus auditorías de dependencias.
No se incorporaron dependencias nuevas al runtime HTTP.

La rama `deploy/backprop-real-catalog` está publicada con autor y committer
Pamtom21 e integrada mediante avance directo en `main`. La release
`1e15379da7a9fd6a5c66f50e4510994605fc1ac9` está activa en
`https://api-aquabloom.inf.uct.cl`; health comprueba esa revisión y PostgreSQL.
Los workflows de [construcción](https://github.com/pamtom02/aqua/actions/runs/46284306378)
y [despliegue](https://github.com/pamtom02/aqua/actions/runs/46284511343)
terminaron correctamente el 29 de noviembre de 2026.

Verificado después de publicar:

- Los 14 contornos entregados por HTTP coinciden exactamente con los GeoJSON
  preparados; las 39 estaciones mantienen códigos, coordenadas y lago original.
- PostgreSQL contiene 40 lagos y 117 estaciones: los 26 y 78 anteriores se
  conservaron sin cambios, incluidos los dos lagos de evaluación inactivos.
  El catálogo público muestra 38 activos (24 de evaluación y 14 reales).
- Las 162 estimaciones almacenadas coinciden con la inferencia del artefacto
  auditado; el servicio devuelve sus mediciones y alcance histórico por lago.
- Repetir la importación produjo cero inserciones. Consultar estimaciones sin
  autenticación devuelve 401; el login y MFA existentes no se modificaron.
  El acceso autenticado está probado en CI, sin crear sesiones ni cuentas nuevas
  para la comprobación de producción.
- Antes de actualizar se tomó un snapshot consistente de `lakes` y `stations`,
  cifrado con una clave nueva exclusiva. Su restauración se comprobó en tablas
  temporales y después se contrastaron los registros originales con la base
  publicada. Los directorios privados tienen modo 0700 y los archivos 0600.
  El respaldo está en `/app/data/backups` y su clave en `/app/data/backup-keys`;
  no se imprimió ni exportó su contenido. No es un respaldo completo de cuentas,
  archivos o toda PostgreSQL. Falta una copia externa con custodia separada y
  acordar retención/RPO/RTO; no se contrató ni activó otro servicio.
