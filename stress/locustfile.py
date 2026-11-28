"""Prueba de estres del microservicio de lista negra.

El enunciado de la entrega 4 pide monitorear el comportamiento del servicio
bajo carga, no en reposo. Este archivo define el escenario que genera esa
carga contra el ambiente desplegado en Fargate.

Uso:

    pip install -r stress/requirements.txt
    set STATIC_BEARER_TOKEN=...            (export en Linux o macOS)
    locust -f stress/locustfile.py --host http://<balanceador>

La interfaz web queda en http://localhost:8089. Para una corrida sin
interfaz, util cuando se quiere una ventana de tiempo exacta en New Relic:

    locust -f stress/locustfile.py --host http://<balanceador> \\
        --headless --users 40 --spawn-rate 4 --run-time 10m

El token nunca se escribe aqui: se lee del entorno, igual que en la
aplicacion. Sin el, el 90% de las peticiones responderia 401 y la medicion
no serviria de nada.
"""
import os
import random
import time
import uuid

from locust import HttpUser, between, events, tag, task

TOKEN = os.environ.get("STATIC_BEARER_TOKEN", "")
APP_UUID = os.environ.get("APP_UUID", "3f0c1b9a-6d2e-4a1b-9c8d-5e7f2a1b3c4d")

# Tiempo de reflexion entre peticiones de un mismo usuario, en segundos.
# Se deja configurable porque es la palanca que de verdad aprieta al
# contenedor: subir el numero de usuarios desde una sola maquina y a traves
# de internet choca contra la latencia de ida y vuelta mucho antes de que el
# servicio se inmute. Acortando la espera, cada usuario pide mas seguido.
ESPERA_MIN = float(os.environ.get("ESPERA_MIN", "0.5"))
ESPERA_MAX = float(os.environ.get("ESPERA_MAX", "2.0"))

# Prefijo de los correos que crea la prueba. Sirve para distinguirlos de los
# datos reales y para poder borrarlos despues de la corrida.
PREFIJO = "carga"


@events.test_start.add_listener
def _avisar_si_falta_token(environment, **_kwargs):
    if not TOKEN:
        print(
            "AVISO: STATIC_BEARER_TOKEN no esta definido. Todas las "
            "peticiones autenticadas van a responder 401."
        )


def _correo_nuevo() -> str:
    """Un correo distinto por peticion, para que el alta nunca choque."""
    return "%s-%s@example.com" % (PREFIJO, uuid.uuid4().hex[:12])


class UsuarioNormal(HttpUser):
    """Trafico representativo del uso esperado del API.

    La mezcla imita lo que hace un cliente real: consulta mucho mas de lo
    que escribe. Los pesos de cada tarea definen esa proporcion.
    """

    wait_time = between(ESPERA_MIN, ESPERA_MAX)
    # Nueve de cada diez usuarios simulados son clientes bien programados.
    # Sin este peso Locust repartiria la mitad a cada clase y la tasa de
    # error quedaria en un 50% irreal.
    weight = 9

    def on_start(self):
        self.cabeceras = {"Authorization": "Bearer %s" % TOKEN}
        # Correos dados de alta por este usuario, para consultarlos despues
        # y que la consulta acierte en lugar de devolver siempre false.
        self.creados = []

    @task(10)
    def health_check(self):
        """GET / — sin autorizacion. Es lo que consulta el balanceador."""
        self.client.get("/", name="GET /")

    @task(6)
    def consultar_en_lista(self):
        """GET /blacklists/<email> de un correo que si existe."""
        if not self.creados:
            self.dar_de_alta()
            return
        correo = random.choice(self.creados)
        self.client.get(
            "/blacklists/%s" % correo,
            headers=self.cabeceras,
            name="GET /blacklists/[email] (en lista)",
        )

    @task(4)
    def consultar_fuera_de_lista(self):
        """GET /blacklists/<email> de un correo que no existe.

        Interesa medirlo aparte: recorre el mismo indice pero no devuelve
        fila, y el tiempo de base de datos no tiene por que ser igual.
        """
        self.client.get(
            "/blacklists/%s" % _correo_nuevo(),
            headers=self.cabeceras,
            name="GET /blacklists/[email] (fuera de lista)",
        )

    @task(3)
    def dar_de_alta(self):
        """POST /blacklists — la unica operacion que escribe."""
        correo = _correo_nuevo()
        with self.client.post(
            "/blacklists",
            json={
                "email": correo,
                "app_uuid": APP_UUID,
                "blocked_reason": "Alta generada por la prueba de carga",
            },
            headers=self.cabeceras,
            name="POST /blacklists",
            catch_response=True,
        ) as respuesta:
            if respuesta.status_code == 201:
                respuesta.success()
                if len(self.creados) < 50:
                    self.creados.append(correo)
            else:
                respuesta.failure("esperaba 201, llego %s" % respuesta.status_code)


class UsuarioQueSeEquivoca(HttpUser):
    """Clientes mal programados: generan los errores que se van a analizar.

    No es ruido artificial. Un API publico recibe exactamente este trafico, y
    el analisis de registro de errores de la entrega necesita que existan
    errores reales en la ventana de medicion. Los 404 y 405 quedan fuera a
    proposito porque el agente los ignora: son barrido de rutas, no fallos
    del servicio.
    """

    wait_time = between(ESPERA_MIN * 2, ESPERA_MAX * 1.5)
    # Peso bajo frente al trafico normal: se instancia con --class-picker o
    # dejando que Locust reparta usuarios entre las dos clases.
    weight = 1

    def on_start(self):
        self.cabeceras = {"Authorization": "Bearer %s" % TOKEN}

    @tag("errores")
    @task(3)
    def sin_token(self):
        """401 — el cliente olvido la cabecera de autorizacion."""
        with self.client.post(
            "/blacklists",
            json={"email": _correo_nuevo(), "app_uuid": APP_UUID},
            name="POST /blacklists (sin token)",
            catch_response=True,
        ) as respuesta:
            if respuesta.status_code == 401:
                respuesta.success()

    @tag("errores")
    @task(3)
    def correo_invalido(self):
        """400 — el cuerpo no pasa la validacion del esquema."""
        with self.client.post(
            "/blacklists",
            json={"email": "esto-no-es-un-correo", "app_uuid": APP_UUID},
            headers=self.cabeceras,
            name="POST /blacklists (correo invalido)",
            catch_response=True,
        ) as respuesta:
            if respuesta.status_code == 400:
                respuesta.success()

    @tag("errores")
    @task(2)
    def alta_duplicada(self):
        """409 — el correo ya estaba en la lista."""
        correo = "%s-duplicado-fijo@example.com" % PREFIJO
        cuerpo = {
            "email": correo,
            "app_uuid": APP_UUID,
            "blocked_reason": "Alta repetida a proposito",
        }
        # La primera vez crea; de ahi en adelante choca, que es el objetivo.
        with self.client.post(
            "/blacklists",
            json=cuerpo,
            headers=self.cabeceras,
            name="POST /blacklists (duplicado)",
            catch_response=True,
        ) as respuesta:
            if respuesta.status_code in (201, 409):
                respuesta.success()


@events.quitting.add_listener
def _resumen(environment, **_kwargs):
    """Deja en consola la ventana exacta de la corrida.

    Las graficas de New Relic se leen por rango de tiempo, y tener el inicio
    y el fin anotados evita adivinar al tomar las capturas del documento.
    """
    estadisticas = environment.stats.total
    print("\n--- ventana de la corrida ---")
    print("fin (hora local): %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    print("peticiones: %d, fallos: %d" % (estadisticas.num_requests,
                                          estadisticas.num_failures))
    if estadisticas.num_requests:
        print("mediana: %s ms, p95: %s ms"
              % (estadisticas.median_response_time,
                 estadisticas.get_response_time_percentile(0.95)))
