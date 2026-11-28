# Proyecto 1 — Entrega 4
## Monitoreo continuo con New Relic sobre AWS Fargate

**Programa:** Maestría en Inteligencia Artificial (MAIA)

**Universidad de los Andes**

**Autor:** Jesús Daniel Lorduy — j.lorduy@uniandes.edu.co

**Fecha:** 28 de noviembre de 2026

---

## Enlaces de la entrega

| Recurso | Enlace |
|---|---|
| Repositorio GitHub | https://github.com/LorduyANDES/blacklist-microservice |
| Aplicación sobre Fargate | http://blacklist-alb-1630846931.us-east-2.elb.amazonaws.com |
| Documentación publicada de Postman | https://documenter.getpostman.com/view/59043927/2sBYHSy11e |
| Video de sustentación | `[COMPLETAR: URL del video, máximo 10 minutos]` |

---

## 1. Alcance de esta entrega

Las tres entregas anteriores construyeron el microservicio, lo pusieron bajo integración
continua y lo llevaron a despliegue continuo sobre contenedores. Esta cuarta no cambia
ninguna de esas tres cosas: **añade la capacidad de ver qué hace el servicio cuando ya
está en producción.**

El trabajo tiene dos mitades. La primera es instrumentar la aplicación con el agente de
New Relic y comprobar que los eventos llegan desde los dos ambientes, el de desarrollo y
el de la nube. La segunda es someter el servicio desplegado a una prueba de carga y
analizar, con datos reales y no con capturas de una aplicación en reposo, qué ofrece la
herramienta en cuatro frentes: desempeño de la aplicación, Apdex, registro de errores y
configuración de alertas.

El microservicio en sí no se tocó: el mismo código, los mismos tres endpoints y las
mismas 25 pruebas unitarias.

---

## 2. Arquitectura del monitoreo

```
                        ┌──────────────────────────┐
  Maquina local         │  newrelic-admin          │
  python application.py─┤  run-program             ├──┐
  NEW_RELIC_APP_NAME =  │  (agente 14.3.0)         │  │
  "...(desarrollo)"     └──────────────────────────┘  │
                                                      │
                                                      ▼
                                           ┌─────────────────────┐
                                           │  collector.         │
                                           │  newrelic.com       │
                                           └─────────────────────┘
                                                      ▲
  AWS Fargate                                         │
  ┌────────────────────────────────────────────────┐  │
  │ Tarea ECS  blacklist-task:11                   │  │
  │                                                │  │
  │  newrelic-admin run-program gunicorn ──────────┼──┘
  │  NEW_RELIC_APP_NAME = "...(produccion)"        │
  │  NEW_RELIC_LICENSE_KEY ◄── Parameter Store     │
  │                            (SecureString)      │
  └────────────────────────────────────────────────┘
            ▲
            │  despliegue azul/verde
  CodePipeline → CodeBuild → ECR → CodeDeploy
```

El agente no se invoca desde el código. Se carga envolviendo el proceso servidor con
`newrelic-admin run-program`, que inicializa la instrumentación antes de importar la
aplicación. Así, el mismo `application.py` de la entrega 1 queda instrumentado sin una
sola línea añadida, y las pruebas unitarias —que no pasan por ese arranque— siguen
ejecutándose sin agente.

---

## 3. Configuración de New Relic

### 3.1 Cuenta

Se creó una cuenta gratuita en la región de datos de Estados Unidos. El plan sin costo
admite 100 GB mensuales de ingesta, muy por encima de lo que consume este proyecto.

### 3.2 Configuración en el repositorio

Cuatro archivos cambiaron:

| Archivo | Cambio |
|---|---|
| `requirements.txt` | Se fija `newrelic==14.3.0` |
| `newrelic.ini` | Nuevo: configuración del agente, **sin clave de licencia** |
| `Dockerfile` | `gunicorn` pasa a arrancar bajo `newrelic-admin run-program` |
| `taskdef.json` | Tercer secreto por ARN y cinco variables de entorno |

El `CMD` del contenedor quedó así:

```dockerfile
CMD ["newrelic-admin", "run-program", \
     "gunicorn", "--bind", "0.0.0.0:8000", \
     "--workers", "3", "--threads", "2", "--timeout", "60", \
     "--access-logfile", "-", "--error-logfile", "-", \
     "application:application"]
```

### 3.3 La clave de licencia nunca entra al repositorio

El repositorio es público desde la entrega 1, de modo que la clave de licencia recibió
el mismo tratamiento que la cadena de conexión a la base de datos y el token Bearer: vive
en **AWS Systems Manager Parameter Store como SecureString**, y la definición de tarea la
referencia por ARN.

```json
"secrets": [
  { "name": "DATABASE_URL",          "valueFrom": "...parameter/blacklist/database_url" },
  { "name": "STATIC_BEARER_TOKEN",   "valueFrom": "...parameter/blacklist/static_bearer_token" },
  { "name": "NEW_RELIC_LICENSE_KEY", "valueFrom": "...parameter/blacklist/new_relic_license_key" }
]
```

El rol de ejecución de la tarea ya tenía permiso sobre `parameter/blacklist/*`, así que
el parámetro nuevo quedó cubierto sin tocar políticas. En desarrollo, la misma variable
se lee de un archivo `.env` que está excluido del control de versiones.

### 3.4 Separación de los dos ambientes

Los dos ambientes reportan a **entidades distintas**, con nombres distintos, fijados por
la variable `NEW_RELIC_APP_NAME`: `blacklist-microservice (desarrollo)` en la máquina
local y `blacklist-microservice (produccion)` en la tarea de Fargate.

No es un detalle cosmético. Si compartieran nombre, las métricas de una sesión de
desarrollo en un portátil se promediarían con las del servicio real y ninguna de las dos
series sería interpretable. La sección 9 cuenta cómo descubrimos esto por las malas.

> **Figura 1** — Las dos aplicaciones en el explorador de entidades, con la de producción
> recibiendo 628 peticiones por minuto y la de desarrollo en reposo. En el mismo panel se
> ve el incidente crítico abierto por una de las condiciones de alerta.

La verificación de que los eventos llegan desde cada ambiente se hizo leyendo la línea
que el propio agente escribe al conectar:

```
newrelic.core.agent_protocol INFO - Reporting to:
https://one.newrelic.com/redirect/entity/...
```

En desarrollo aparece en la consola del proceso local; en la nube, en el flujo de
CloudWatch del contenedor. Comprobarlo en el registro del contenedor, y no solo en la
interfaz de New Relic, es lo que permitió detectar que ambos ambientes estaban llegando
a la misma entidad.

---

## 4. Escenario de la prueba de estrés

Los análisis de las secciones 5 a 8 se apoyan en una prueba de carga ejecutada con
**Locust 2.47.0** contra el balanceador del servicio en Fargate. El escenario está
versionado en `stress/locustfile.py`, fuera de la imagen del contenedor y con sus
dependencias separadas de las de desarrollo, para no alargar cada construcción en
CodeBuild con una herramienta que las pruebas unitarias no necesitan.

El escenario define dos tipos de usuario, repartidos nueve a uno:

**El cliente correcto** reproduce el uso esperado del API, consultando mucho más de lo
que escribe: diez partes de *health check*, seis de consultar un correo que sí está en la
lista, cuatro de consultar uno que no, y tres de dar de alta. Las dos consultas se miden
por separado a propósito: recorren el mismo índice pero una devuelve fila y la otra no, y
no tienen por qué costar lo mismo.

**El cliente mal programado** genera peticiones sin token, con correo inválido y con
altas repetidas. No es ruido artificial: un API expuesto recibe exactamente ese tráfico,
y sin errores reales en la ventana de medición el análisis de la sección 7 no tendría
nada que observar.

Se ejecutaron dos corridas:

| | Primera | Segunda |
|---|---|---|
| Usuarios simulados | 30 | 40 |
| Tiempo de reflexión | 0,5 – 2,0 s | 0,1 – 0,4 s |
| Duración | 10 min | 8 min |
| Peticiones | 11.598 | 21.861 |
| Peticiones por segundo | 19,4 | **45,6** |
| Tiempo en el servidor | 6 ms | **69 ms** |
| Respuestas fallidas | 0 | 7 (HTTP 502) |

La diferencia entre las dos corridas enseña algo sobre cómo se hace una prueba de carga
desde una sola máquina y a través de internet. Subir el número de usuarios no sirve de
mucho: cada usuario simulado no puede pedir más rápido que el viaje de ida y vuelta hasta
la región de Ohio, que ronda los 100 ms. La palanca que de verdad aprieta al servidor es
**acortar el tiempo de reflexión entre peticiones**. Al bajarlo de 0,5–2 s a 0,1–0,4 s,
las peticiones por segundo se multiplicaron por 2,4 con solo diez usuarios más, y el
tiempo dentro del servidor pasó de 6 a 69 milisegundos.

---

## 5. Análisis 1 — Monitoreo del desempeño de la aplicación

### 5.1 Tiempo de respuesta de los servicios

La vista de resumen de New Relic presenta el tiempo de respuesta como una serie temporal
**descompuesta por capa**, no como un número único. En la gráfica de transacciones web se
distinguen dos bandas: el tiempo gastado en código Python y el gastado esperando a
PostgreSQL.

> **Figura 2** — Resumen de la aplicación en producción durante la prueba. El tiempo de
> transacciones web alcanza 69 ms de media en el servidor, repartido entre Python y
> Postgres; el rendimiento llega a 764 peticiones por minuto y la tasa de error se
> estabiliza en 3,27%.

Esa descomposición es la capacidad más útil de la vista, porque responde a la primera
pregunta que uno se hace cuando un servicio se pone lento: *¿está esperando a la base de
datos o está calculando?* En nuestra prueba la respuesta es la primera; el detalle está
en la sección siguiente.

Hay una observación importante sobre qué mide cada herramienta. Locust reportó 597 ms de
media y 1.100 ms en el percentil 95, mientras New Relic reportaba 69 ms. **No se
contradicen: miden cosas distintas.** Locust mide desde el cliente, en Colombia, e incluye
la latencia de red hasta Ohio y la espera en su propia cola; el valor mínimo de toda la
corrida fueron 97 ms, que es prácticamente latencia pura. New Relic mide dentro del
servidor. La diferencia entre ambas cifras —unos 500 ms— no es tiempo de servicio: es
red y encolamiento del generador de carga.

Esto tiene una consecuencia práctica que afectó al diseño de las alertas: **los umbrales
hay que ponerlos sobre lo que mide el agente, no sobre lo que percibe el cliente.**

El desglose por transacción, que la herramienta también ofrece, se muestra en la figura 4
junto con el análisis del Apdex: tres transacciones concentran el tiempo, encabezadas por
la consulta de un correo concreto con un 52,76%.

### 5.2 Tiempo de respuesta de la base de datos

La vista de bases de datos desglosa el tiempo por operación, con tres gráficas
complementarias: por tiempo total consumido, por tiempo medio de consulta y por
rendimiento. New Relic obtiene este detalle instrumentando automáticamente SQLAlchemy y
`psycopg2`, sin configuración adicional.

> **Figura 3** — Operaciones de base de datos ordenadas por tiempo consumido. Las cinco
> primeras concentran el trabajo: dos *select*, el *rollback*, el *insert* y el *commit*.

El reparto durante la prueba fue:

| Operación | Porcentaje del tiempo de base de datos |
|---|---|
| `select` sobre `blacklist_entries` | 35,76% |
| `select` (genérico) | 32,87% |
| **`rollback`** | **21,46%** |
| `insert` sobre `blacklist_entries` | 5,11% |
| `commit` | 4,79% |

El dato que salta a la vista es el tercero. **Una quinta parte del tiempo de base de
datos se gasta deshaciendo transacciones.** El origen está en el escenario de carga: el
cliente mal programado intenta dar de alta un correo que ya existe, la restricción de
unicidad lo rechaza y la transacción se revierte. Es trabajo que la base de datos hace
para nada.

En una aplicación real esto sería un hallazgo accionable: comprobar la existencia antes
de insertar, o manejar el conflicto con `INSERT ... ON CONFLICT DO NOTHING`, convertiría
ese 21% en casi nada. Conviene subrayar que **este desglose no se habría visto sin el
agente**: desde fuera, esas peticiones son simplemente respuestas 409 rápidas.

Las consultas se envían **ofuscadas**, con los literales reemplazados por marcadores. Es
una decisión deliberada que se explica en la sección 10.

---

## 6. Análisis 2 — Monitoreo del Apdex

El Apdex resume la experiencia del usuario en un número entre 0 y 1, clasificando cada
petición en tres cubos a partir de un umbral **T**: satisfactoria por debajo de T,
tolerable hasta 4T, e insatisfactoria por encima.

En este proyecto **T se fijó explícitamente en 0,5 segundos** en `newrelic.ini`, en lugar
de dejar el valor por omisión. Para un API de consulta de listas negras, medio segundo es
un techo razonable: por encima de eso, el sistema que consulta la lista empieza a notarlo.

> **Figura 4** — Vista de transacciones durante la prueba. El panel superior resume la
> transacción más costosa, el tiempo medio más alto, la tasa de error máxima y el Apdex
> de la transacción más insatisfactoria.

Durante la prueba el Apdex del servidor se mantuvo en **0,97**, y la transacción peor
clasificada conservó un 99,81% de peticiones satisfactorias. Es decir: aunque el tiempo
de respuesta se multiplicó por diez respecto al reposo, **la experiencia seguía siendo
buena**, porque 69 ms están muy lejos del umbral de 500.

Esa es, precisamente, la capacidad que aporta el Apdex frente a la media: **traduce
milisegundos en satisfacción**. Un salto de 6 a 69 ms parece alarmante en una gráfica de
tiempo de respuesta y resulta irrelevante en términos de experiencia. La métrica de
tiempo sin el Apdex invita a actuar sobre una degradación que el usuario no percibe.

New Relic distingue además el Apdex del servidor (*App server*) del Apdex extremo a
extremo (*End user*), que requiere instrumentar el navegador. En este servicio solo
aplica el primero, porque es un API: no sirve páginas, y la instrumentación de navegador
se dejó explícitamente desactivada.

---

## 7. Análisis 3 — Registro y monitoreo de errores

La bandeja de errores agrupa los errores por **grupo**, no por aparición: reúne las que
comparten tipo de excepción y mensaje, cuenta sus ocurrencias, muestra su evolución
temporal y permite marcarlas como resueltas o ignoradas. Para cada grupo se conserva la
traza, los atributos de la transacción y el momento de la primera y la última aparición.

> **Figura 5** — Bandeja de errores durante la prueba: un único grupo,
> `werkzeug.exceptions:Unauthorized`, con 802 ocurrencias, su conteo en el tiempo y la
> tasa de error de la aplicación.

Y aquí aparece **el hallazgo más importante de este análisis**, que no esperábamos.

La prueba de carga generó **806 respuestas de error** repartidas en tres tipos: 319 con
código 401 por falta de token, 299 con código 400 por correo mal formado y 188 con código
409 por alta duplicada. Sin embargo, New Relic registró **un solo grupo de errores**, el
de las 401, y la tasa de error que reporta —2,68% en la primera corrida— corresponde
exactamente a ese subconjunto: `319 / 11.598 = 2,75%`.

La razón es que **el agente registra excepciones que se propagan, no códigos de respuesta
HTTP.** El 401 lo produce `flask-jwt-extended` lanzando una excepción de Werkzeug, que
sube por la pila y el agente intercepta. El 400 y el 409, en cambio, los construye la
propia aplicación como respuesta JSON normal, mediante un `return` con su código: para el
agente son transacciones que terminaron bien y devolvieron un 4xx.

Las implicaciones son concretas:

1. **La tasa de error de New Relic no es la tasa de respuestas 4xx/5xx.** Leerla como tal
   lleva a subestimar los problemas del cliente. En nuestro caso, la mitad largo de los
   errores reales era invisible.
2. **Es, en cambio, una buena señal de salud del servidor**, porque filtra el ruido de
   clientes mal programados y deja ver lo que de verdad se rompe.
3. Si se quisiera vigilar también los 4xx devueltos deliberadamente, habría que
   registrarlos de forma explícita —con `newrelic.agent.notice_error()`— o construir la
   métrica con NRQL sobre los atributos de la transacción.

El parámetro `error_collector.ignore_status_codes` se configuró con `404 405`, para que
el barrido de rutas inexistente no contamine la tasa de error. Resultó irrelevante por lo
que acabamos de explicar, pero documenta la intención.

---

## 8. Análisis 4 — Configuración de alertas

New Relic ofrece tres formas de definir el umbral de una condición: **estático**, con un
valor fijo; **de anomalía**, donde el umbral lo calcula un modelo del comportamiento
histórico de la señal; y **de valores atípicos**, para detectar miembros de un grupo que
se desvían del resto. También permite construir la condición en modo guiado, eligiendo
una métrica de una lista, o escribiendo la consulta directamente en NRQL.

Para esta entrega se crearon **dos condiciones estáticas en modo NRQL**, agrupadas en una
política llamada `blacklist-microservice`:

| Condición | Consulta | Umbral crítico |
|---|---|---|
| Tasa de error por encima del 1% | `SELECT percentage(count(*), WHERE error IS true) FROM Transaction WHERE appName = 'blacklist-microservice (produccion)'` | > 1 durante 2 min |
| Percentil 95 por encima de 20 ms | `SELECT percentile(duration, 95) FROM Transaction WHERE appName = 'blacklist-microservice (produccion)'` | > 0,02 durante 2 min |

**Los umbrales no se eligieron a priori, y esa es la parte interesante.** Los primeros
valores que se configuraron —5% de error y 100 ms de media— no se dispararon nunca, por
dos motivos distintos que solo se vieron al mirar los datos:

- El umbral de tiempo estaba puesto sobre la cifra del cliente (200 ms) cuando el servidor
  medía 6 ms: quince veces por encima de lo que podía ocurrir.
- El umbral de error estaba sobre el 6,95% de respuestas 4xx, cuando el agente solo
  contaba el 2,68% explicado en la sección anterior.

Corregir esto exigió **medir primero la línea base y fijar los umbrales después**. El
valor final de 20 ms es aproximadamente cuatro veces el percentil 95 en reposo, y el 1%
de error está justo por debajo del 2,68% observado. Es el procedimiento honesto cuando no
existe un objetivo de nivel de servicio acordado: el umbral se deriva del comportamiento
medido, no de una cifra redonda.

Se eligió además **el percentil 95 en lugar de la media** para el tiempo de respuesta. La
media se diluye con los *health checks* del balanceador, que llegan cada diez segundos,
no tocan la base de datos y tardan un milisegundo; el percentil 95 mira la cola de la
distribución, que es donde se manifiesta la saturación.

> **Figura 6** — El incidente abierto durante la prueba: estado activo, prioridad crítica
> y dos eventos de alerta agrupados bajo la misma política.

> **Figura 7** — Detalle del incidente. Se ven los dos eventos que lo componen, cada uno
> con su condición, su consulta NRQL y la ventana de evaluación.

La política se configuró para **agrupar los eventos en un solo incidente**. Es una
decisión deliberada: cuando un servicio se degrada, el tiempo de respuesta y la tasa de
error suelen cruzar sus umbrales a la vez, y recibir dos avisos separados por la misma
causa multiplica el ruido sin añadir información. New Relic ofrece las tres políticas de
agrupación —una por política, una por condición, y una por condición y señal— y la
primera es la adecuada para un servicio de este tamaño.

Lo que **no** se configuró es la notificación hacia un destino externo (correo, Slack o
PagerDuty). El incidente se abre y queda registrado en la consola, que es lo que esta
entrega necesita demostrar; conectar un flujo de trabajo de notificación es inmediato
desde la misma política, pero enviar correos reales desde una cuenta de prueba no aporta
nada al análisis.

---

## 9. Hallazgo principal: el archivo de configuración manda sobre el entorno

Durante la puesta en marcha, el agente arrancó, instrumentó la aplicación y empezó a
reportar... con el nombre equivocado. La tarea desplegada en Fargate enviaba sus métricas
a la entidad `blacklist-microservice (desarrollo)`, la misma que la instancia local, pese
a que la definición de tarea fijaba `NEW_RELIC_APP_NAME` con el valor de producción.

La causa es una característica del agente de Python que conviene conocer: **cuando una
opción está escrita en `newrelic.ini`, el archivo tiene prioridad sobre la variable de
entorno equivalente.** No al revés, que es lo que uno esperaría viniendo del mundo de los
contenedores, donde el entorno es el mecanismo normal de configuración por ambiente.

El mismo mecanismo había provocado antes un fallo distinto y más desconcertante. El
archivo incluía la línea `license_key =` sin valor, escrita con la intención de dejar
constancia de que la clave llegaba por otro canal. El efecto real fue imponer una clave
vacía: el agente arrancaba, reintentaba cada quince segundos y el colector respondía
`incorrect license key`. El diagnóstico llegó al imprimir lo que el agente veía de verdad:

```python
settings = newrelic.agent.global_settings()
print(len(settings.license_key or ""))   # 0, con la variable de entorno bien puesta
```

Ambos fallos comparten tres rasgos que los hacen caros:

- **Son silenciosos.** El agente no advierte de que una variable de entorno está siendo
  ignorada. Arranca con normalidad.
- **El síntoma está lejos de la causa.** El del nombre no produce ningún error: produce
  datos correctos en el sitio equivocado, y solo se nota si uno compara el identificador
  de entidad en los registros del contenedor con el de la máquina local.
- **La consola no ayuda.** En la interfaz de New Relic todo se veía bien; había una
  aplicación recibiendo datos. Faltaba la segunda, y una aplicación que no existe no
  aparece en ninguna lista.

La corrección fue retirar ambas claves del archivo y dejar que el entorno las fije, con un
comentario explicando por qué esas dos líneas no deben volver:

```ini
; license_key no se declara aqui, ni siquiera vacio: un valor escrito en este
; archivo tiene prioridad sobre la variable de entorno.
; app_name tampoco, por el mismo motivo.
```

La verificación no se dio por buena hasta reproducirla al revés: forzando
`NEW_RELIC_APP_NAME=prueba-de-precedencia`, el agente resolvió ese valor, lo que demuestra
que el entorno pasó a mandar.

---

## 10. Decisiones de privacidad en la instrumentación

Instrumentar un servicio significa enviar información sobre su funcionamiento a un
tercero. En este caso el servicio maneja **direcciones de correo electrónico**, que son
datos personales, y aparecen en tres sitios por los que el agente pasa de forma natural:

| Dónde aparece el correo | Decisión | Configuración |
|---|---|---|
| Literales de las consultas SQL | Ofuscar | `transaction_tracer.record_sql = obfuscated` |
| Ruta de la petición, en `GET /blacklists/<email>` | Excluir el atributo | `attributes.exclude = request.uri` |
| Bitácora de acceso de gunicorn | No reenviar registros | `application_logging.forwarding.enabled = false` |

Las tres decisiones tienen un costo en capacidad de diagnóstico y se tomaron a
conciencia. Excluir `request.uri` impide ver qué correo concreto provocó una traza lenta;
a cambio, ninguna dirección real sale hacia New Relic. El nombre de la transacción
conserva la ruta con su marcador —`views:blacklistemailresource`—, que es lo que hace
falta para medir desempeño por endpoint, como se ve en la figura 4.

Se mantuvieron activas las **métricas** de volumen de registros, que cuentan líneas sin
transportar su contenido.

---

## 11. Otros hallazgos

**El techo de esta configuración está cerca de 46 peticiones por segundo.** En la segunda
corrida, 7 de 21.861 peticiones recibieron un HTTP 502: el balanceador no obtuvo respuesta
del contenedor. Es el 0,03%, de modo que el servicio degradó sin caerse, pero marca dónde
empieza a saturar una tarea de 0,25 vCPU con tres trabajadores de gunicorn. Subir la
capacidad es cambiar un número en `taskdef.json`; saber cuál es el número exige
precisamente esta medición.

**El rendimiento observado por New Relic (764 rpm) es mayor que el generado por Locust
(45,6 req/s ≈ 2.736 rpm).** La diferencia se explica porque la métrica de New Relic
promedia sobre la ventana completa, que incluye minutos de reposo antes y después de la
corrida, mientras Locust promedia solo sobre su propia ejecución. Es un recordatorio de
que las cifras agregadas dependen de la ventana elegida, y de que al tomar capturas hay
que encuadrar el rango de tiempo sobre el periodo de interés.

**El escenario de carga quedó parametrizado.** El tiempo de reflexión se lee de las
variables `ESPERA_MIN` y `ESPERA_MAX`, de modo que la misma definición sirve para una
carga realista y para una de saturación sin editar el archivo.

---

## 12. Estado de la entrega

| Requisito del enunciado | Estado |
|---|---|
| Cuenta en New Relic | Creada, plan gratuito, región de Estados Unidos |
| Configuración en el repositorio | `newrelic.ini`, `Dockerfile`, `taskdef.json`, `requirements.txt` |
| Eventos desde el ambiente de desarrollo | Verificado por la línea *Reporting to* del agente local |
| Despliegue por el pipeline de CI/CD | Dos despliegues azul/verde completos; revisión 11 en servicio |
| Eventos desde el ambiente cloud | Entidad `(produccion)` separada, recibiendo métricas |
| Tiempo de respuesta de los servicios | Sección 5.1 |
| Tiempo de respuesta de la base de datos | Sección 5.2 |
| Monitoreo del Apdex | Sección 6 |
| Registro de errores | Sección 7 |
| Configuración de alertas | Sección 8, con dos condiciones y un incidente real |
| Pruebas de estrés sobre el ambiente cloud | Dos corridas, 33.459 peticiones en total |

---

## 13. Conclusiones

El valor del monitoreo no está en las gráficas, sino en las preguntas que permite
responder y que antes no tenían respuesta. Las tres entregas anteriores dejaron un
servicio que se construye, se prueba y se despliega solo; ninguna permitía saber **si el
servicio estaba bien** una vez desplegado.

Tres conclusiones concretas de este trabajo:

**La instrumentación automática llega más lejos de lo esperado.** Sin tocar una línea del
código de la aplicación, el agente desglosa el tiempo entre Python y PostgreSQL, atribuye
el consumo a cada operación de base de datos y detecta que un 21% del trabajo de la base
son reversiones. Ese dato era invisible desde fuera.

**Las métricas significan cosas distintas según dónde se midan.** La diferencia entre los
597 ms de Locust y los 69 ms de New Relic no es un error de ninguna de las dos
herramientas: es la red. Confundirlas lleva a poner umbrales imposibles, que fue
exactamente lo que ocurrió en el primer intento de configurar las alertas.

**Un umbral de alerta sin una línea base medida es una conjetura.** Las dos condiciones
solo empezaron a ser útiles cuando sus valores se derivaron de datos reales del servicio
en carga. Antes de eso estaban activas, bien escritas y eran inservibles, que es la peor
combinación posible: dan sensación de cobertura sin proporcionarla. Es la misma lección
que dejó la entrega anterior con la reversión automática sin alarmas conectadas.

---

## 14. Declaración de uso de inteligencia artificial

Este trabajo se desarrolló con apoyo de Claude (Anthropic) como asistente de
programación, usado para redactar el escenario de prueba de carga, configurar el agente,
operar la consola de New Relic y redactar este documento. Las decisiones técnicas —el
tratamiento de los secretos, las decisiones de privacidad de la sección 10, la elección
de umbrales y la interpretación de los resultados— fueron revisadas y validadas por el
autor. Los datos de las secciones 4 a 11 proceden de ejecuciones reales cuyas capturas se
incluyen.

---

## Anexo A — Archivos añadidos o modificados

| Archivo | Contenido |
|---|---|
| `newrelic.ini` | Configuración del agente: Apdex, trazas, errores, privacidad |
| `Dockerfile` | Arranque de gunicorn bajo `newrelic-admin run-program` |
| `taskdef.json` | Secreto `NEW_RELIC_LICENSE_KEY` y variables del agente |
| `requirements.txt` | `newrelic==14.3.0` |
| `.env.example` | Variables del agente para desarrollo |
| `stress/locustfile.py` | Escenario de carga con dos perfiles de usuario |
| `stress/requirements.txt` | `locust==2.47.0` |
| `.dockerignore` | Exclusión de `stress/` de la imagen |

## Anexo B — Ejecución de la prueba de carga

```bash
pip install -r stress/requirements.txt

# El token se lee del entorno; nunca se escribe en el archivo del escenario.
locust -f stress/locustfile.py \
    --host http://blacklist-alb-1630846931.us-east-2.elb.amazonaws.com \
    --headless --users 40 --spawn-rate 4 --run-time 8m
```
