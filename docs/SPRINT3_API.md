# API del Sprint 3: biblioteca, informes y operación

Fecha: 29 de noviembre de 2026. Candidato local sobre `fd021e410ffa00a09dfce6d7bc805556a6a4ac0d`.
El alcance es la API del piloto de Sprint 3; la interfaz web y la operación real de UCT tienen verificaciones independientes.
La [matriz de evidencias](SPRINT3_API_EVIDENCE.md) distingue esas partes.

## Servicios y límites de arquitectura

Core (`apps/api`) autentica, consulta membresías, publica el contrato y conserva biblioteca e informes en PostgreSQL.
Satellite y Scientific son dependencias internas detrás del Gateway; sus credenciales internas permanecen en el servidor.
La adquisición Sentinel-2 usa una cola persistente y un worker opcional, descritos en [SATELLITE_ACQUISITION.md](SATELLITE_ACQUISITION.md).
Las reglas están en `domain`, los casos de uso en `application`, SQL/proveedores en `infrastructure` y HTTP en `app`.
Las escrituras de biblioteca se serializan con un bloqueo transaccional para preservar revisiones, numeración y cuotas en varias réplicas.
Esto es una decisión para el volumen del piloto; requiere revisión antes de una carga masiva.

La biblioteca usa el esquema `library`; citar, revisar o publicar un documento nunca publica una versión de Dataset.
Los cuatro endpoints heredados de candidatos/manifiesto/validación/publicación de Dataset siguen devolviendo 501 (S2-105).
No son parte de este flujo mínimo de biblioteca ni se declaran implementados en esta entrega.

## Contrato de biblioteca

Todas las rutas siguientes requieren una sesión válida. `public` permite lectura a otras cuentas autenticadas; no crea una descarga anónima.
Los identificadores son UUID. Los listados aplican autorización antes de paginar y admiten hasta 100 elementos.
El contrato exacto, tipos y ejemplos se entrega en `apps/api/contracts/openapi.json` y en `/openapi.json` del candidato.

| Operación | Ruta |
| --- | --- |
| Crear / listar (filtro `lake_id`) | `POST /api/v1/library/resources`, `GET /api/v1/library/resources` |
| Ficha autorizada / versiones | `GET /resources/{resource_id}`, `GET /resources/{resource_id}/versions` |
| Nueva versión | `POST /resources/{resource_id}/versions` |
| Consultar / editar borrador | `GET`, `PATCH /resources/{resource_id}/versions/{version_id}` |
| Subir / descargar / retirar archivo de borrador | `PUT`, `GET`, `DELETE /resources/{resource_id}/versions/{version_id}/file` |
| Solicitar revisión / historial | `POST`, `GET /resources/{resource_id}/versions/{version_id}/reviews` |
| Decidir / retirar solicitud | `POST /reviews/{review_id}/decision`, `POST /resources/{resource_id}/versions/{version_id}/withdraw` |
| Publicar aprobada | `POST /resources/{resource_id}/versions/{version_id}/publish` |
| Auditoría de recurso | `GET /resources/{resource_id}/audit` |
| Reportar contenido / listar reportes | `POST /resources/{resource_id}/versions/{version_id}/reports`, `GET /resources/{resource_id}/reports` |
| Resolver reporte | `POST /resource-reports/{report_id}/resolve` |

En la tabla, las rutas abreviadas comparten el prefijo `/api/v1/library`.
Crear exige `organization_id`, título, tipo (`article`, `report`, `protocol`, `data_reference`), licencia, procedencia HTTPS, lago y visibilidad.
El autor es opcional; la atribución indica «Autor desconocido» cuando falta. La atribución incluye autor, licencia, número de versión y procedencia.
No se descarga la URL de procedencia; no se admiten credenciales, consulta ni fragmentos en ella.

| Actor | Permisos |
| --- | --- |
| Investigador/supervisor/administrador con membresía activa `member` o `admin` | Crear; editar y versionar sus propios recursos |
| Supervisor/administrador de la misma organización, o su miembro `admin` | Revisar; siempre otra persona distinta del autor |
| Miembro `admin` de la organización | Publicar aprobadas, consultar auditoría y resolver moderación |
| Lector con membresía activa | Ver publicaciones de su organización según visibilidad; reportar las que puede leer |
| Cuenta de otra organización | Solo publicaciones `public`; no borradores, informes ajenos ni funciones de moderación |

La cuenta global de administrador no evita la comprobación de organización.
Una publicación privada continúa limitada a su dueño; un borrador puede ser visto por sus revisores de la organización.
Los recursos de una organización inactiva dejan de estar disponibles.

Flujo: `draft → in_review → approved/rejected`; el autor puede retirar una revisión pendiente y volver a borrador.
Solo un `approved` seleccionado se publica. Editar un rechazado vuelve a borrador e incrementa `revision`.
Ediciones, cargas, borrado de archivo y revisión llevan `expected_revision`; publicar añade `expected_selected_version_id`.
Un conflicto devuelve 409 y exige volver a consultar. Una aprobación antigua nunca selecciona o reemplaza un borrador nuevo.
Las versiones publicadas y su documento son inmutables. Crear otra versión conserva la publicación anterior para el lector.
Los UUID de los borradores inaccesibles no aparecen en la ficha de un lector.

La carga usa el cuerpo de la petición, no multipart: `Content-Type: text/plain`, `text/markdown` o `application/octet-stream`, con `filename` y `expected_revision` en la consulta.
Se autoriza antes de leer el documento. Solo `.md`/`.txt`, nombre ASCII simple, texto UTF-8 sin controles y entre 1 byte y 1 MiB.
Se conserva en PostgreSQL como bytes con SHA-256; la descarga vuelve a comprobarlo y usa attachment, `nosniff` y `no-store`.
No se renderizan documentos ni se aceptan PDF, Office, HTML como tipo ejecutable, XML o archivos comprimidos.
Máximos del piloto: 500 recursos y 500 informes por organización, 100 versiones por recurso, 100 reportes de moderación por versión,
100 MiB de documentos por organización y 1 GiB total. La cuota considera las versiones conservadas; ante agotamiento se rechaza la escritura.

## Informes y trazabilidad

`POST /api/v1/reports` recibe organización, `estimate_id`, título, método, limitaciones, visibilidad `private`/`organization`
y hasta diez `resource_version_ids` publicados, sin duplicados. `expected_dataset_version` permite rechazar con 409 un resultado de otra versión.
El servidor resuelve la estimación persistida: el cliente no impone valores, modelos o escenas.
El informe conserva una instantánea de resultado, escena, Dataset, modelo, versión de procesamiento y trabajo cuando esos datos existen.
Las referencias ausentes se declaran con `available: false`; no se inventan ni se reemplazan por el último dato disponible.

`GET /api/v1/reports` lista los permitidos; `GET /{id}` consulta; `DELETE /{id}` elimina solo un informe propio.
`GET /{id}/export` descarga Markdown como texto, con checksum.
`GET /{id}/references` descarga el índice JSON; `GET /{id}/references/{kind}` consulta una referencia autorizada.
El índice enlaza los documentos citados con su versión y checksum. No equivale a una descarga de escenas originales ni del modelo binario.
La lectura privada exige propietario y membresía activa; la organizacional exige membresía activa.
Un informe organizacional no puede revelar un documento privado ni de otra organización con visibilidad restringida.
El HTML y las construcciones Markdown de texto ingresado se escapan en la exportación; nunca se ejecutan como código.

Todos los informes advierten que la clorofila-a es experimental y no acredita toxicidad, potabilidad o pronóstico.
No se presenta la dispersión de redes como incertidumbre calibrada.
Las métricas MAE/RMSE/R² disponibles para el modelo histórico reproducen sus 35 muestras de prueba temporal originales:
son referencia del modelo, no una evaluación externa nueva ni exactitud del punto consultado.
Los informes permanecen hasta que el propietario los borra, con la cuota anterior; no se activa un borrado automático de evidencia científica.

## Protección y operación

En producción, decisiones, publicaciones, resolución y todas las eliminaciones requieren sesión con MFA personal verificado y autenticación de los últimos cinco minutos.
El propietario debe activar su segundo factor mediante el flujo existente; preparar estas rutas no activa MFA de ninguna cuenta.
Cada escritura de biblioteca/informes y cada escritura del Gateway admite 60 solicitudes por cuenta y 180 por dirección en 15 minutos,
con contadores persistentes y claves derivadas mediante hash. Los dos ámbitos de consumo son independientes.
Se mantienen los límites de cuerpo, restricciones de origen, autenticación y autorización anteriores.

El Gateway tiene un plazo total configurable de 0,1 a 15 segundos (`GATEWAY_TIMEOUT_SECONDS`, valor inicial 5),
2 MiB máximos de respuesta, sin redirecciones ni respuestas comprimidas. No reenvía cookies de las dependencias.
Los fallos de red/proveedor producen errores controlados 502/504 sin trazas internas.
`GET /api/v1/gateway/health` autentica y consulta Core, Satellite y Scientific en paralelo; incluye worker cuando está habilitado y el SHA de imagen.
`/health/live` y `/api/v1/health` mantienen su función anterior.

Cada petición recibe `X-Correlation-ID` UUID; solo se acepta un UUID válido del cliente.
La salida de eventos contiene ruta de plantilla, método, estado y duración; no URL completa, consultas, cabeceras, documentos o trazas.
La auditoría persistente de biblioteca y creación/borrado de informes registra identificadores, actor, acción y correlación sin copiar motivos o contenido.
Las escrituras depuran esos eventos con más de 90 días; en ausencia de escrituras no hay una tarea programada de limpieza.
Los registros del contenedor necesitan acceso restringido y retención configurados en el hosting. No se declara eso activado por modificar código.

Configuración nueva sin secretos: `LIBRARY_ENABLED=true`, `GATEWAY_TIMEOUT_SECONDS=5`, `PUBLIC_API_ORIGIN=https://api-aquabloom.inf.uct.cl`.
`APP_REVISION` admite solo SHA completo o valor desconocido. Los secretos de servicio, PostgreSQL, JWT, MFA y Copernicus se configuran de manera privada.
La adquisición sigue apagada en la configuración privada preparada para pruebas. Se comprobó localmente una descarga y estimación real con Copernicus el 30 de noviembre; su activación y generación de resultados en UCT siguen pendientes.

## Validación, despliegue y recuperación

Desde `apps/api`, instalar runtime y pruebas con sus locks y ejecutar:

```sh
python -m pip install --require-hashes -r requirements.lock
python -m pip install --require-hashes -r requirements-test.lock
python -m tools.check_contract --export contracts/openapi.json
python -m tools.scan_public_artifacts
python -m pytest -q
```

La comparación de contrato detecta rutas duplicadas, rutas/respuestas retiradas, parámetros obligatorios nuevos y ciertos cambios de esquema.
No sustituye una revisión semántica completa; la integración también valida respuestas reales contra JSON Schema y conserva la consulta histórica por defecto.
El escáner detecta patrones de claves privadas y tokens conocidos; la comprobación local de entrega también compara valores privados sin copiarlos ni imprimirlos.
Ningún escáner garantiza la ausencia de cualquier clase posible de secreto.

Las pruebas PostgreSQL requieren una base nueva desechable, `TEST_DATABASE_URL`, `AQUABLOOM_DISPOSABLE_TESTS=1`
y herramientas PostgreSQL compatibles (`TEST_POSTGRES_BIN` local o `TEST_POSTGRES_CONTAINER` en CI).
Las contraseñas van en un servicio privado libpq o `PGPASSWORD`, nunca en el DSN del comando.
El ensayo crea una base `api_restore_*`, compara catálogo, bytes de documentos, checksums e informes/referencias y verifica que no se restauren sesiones ni credenciales MFA.
El dump de prueba permanece en memoria, no elimina ninguna base ni modifica el origen. No es un sistema de respaldo de producción.

La migración 007 agrega tablas e índices sin modificar las versiones oficiales de Dataset.
La 006 incorpora la cola satelital. El arranque usa el mecanismo previo de migraciones con checksum y bloqueo; no modificar migraciones ya aplicadas.
Antes de publicar: copia consistente cifrada, espacio suficiente, roles mínimos, origen HTTPS, secretos y compatibilidad de la imagen anterior.
Probar primero sobre una copia aislada y comprobar `/api/v1/health`, revisión, catálogo, login/MFA, biblioteca e informes con dos organizaciones.
Conservar el digest anterior y volver a esa imagen ante fallo, dejando las tablas aditivas si es compatible; no borrar datos con SQL inverso improvisado.
El rollback y el recorrido real posterior al despliegue de este candidato siguen pendientes en staging/UCT.
La CI del PR ejecuta API, Satellite y Scientific, construye y audita los tres contenedores; solo `main` publica imágenes.

Referencias oficiales revisadas: [autorización](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html),
[cargas de archivos](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html),
[registros](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html).
