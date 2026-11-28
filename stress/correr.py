# -*- coding: utf-8 -*-
"""Lanza la prueba de carga contra el ambiente desplegado.

    python stress/correr.py              # 8 minutos, carga de saturacion
    python stress/correr.py 3m           # duracion a medida

Existe para no tener que exportar el token en la linea de comandos: lo lee de
.env, que no esta versionado, y nunca lo imprime. Tambien deja escrita la
ventana exacta de la corrida, que es lo que hace falta para encuadrar las
graficas de New Relic despues.
"""
import datetime
import os
import pathlib
import subprocess
import sys

RAIZ = pathlib.Path(__file__).resolve().parent.parent
BALANCEADOR = os.environ.get(
    "BASE_URL", "http://blacklist-alb-1630846931.us-east-2.elb.amazonaws.com")
USUARIOS = os.environ.get("USUARIOS", "40")
ARRANQUE = os.environ.get("ARRANQUE", "4")
DURACION = sys.argv[1] if len(sys.argv) > 1 else "8m"

entorno = dict(os.environ)
archivo_env = RAIZ / ".env"
if archivo_env.exists():
    for linea in archivo_env.read_text(encoding="utf-8-sig").splitlines():
        linea = linea.strip()
        if linea and not linea.startswith("#") and "=" in linea:
            clave, valor = linea.split("=", 1)
            entorno.setdefault(clave.strip(), valor.strip())

if not entorno.get("STATIC_BEARER_TOKEN"):
    raise SystemExit("falta STATIC_BEARER_TOKEN: copie .env.example como .env")

# Tiempo de reflexion corto: es la palanca que aprieta al servidor desde una
# sola maquina, mucho mas que subir el numero de usuarios.
entorno.setdefault("ESPERA_MIN", "0.1")
entorno.setdefault("ESPERA_MAX", "0.4")

inicio = datetime.datetime.now()
print("=" * 60)
print("inicio: %s" % inicio.strftime("%H:%M:%S"))
print("usuarios: %s | arranque: %s/s | duracion: %s" % (USUARIOS, ARRANQUE, DURACION))
print("destino: %s" % BALANCEADOR)
print("=" * 60, flush=True)

resultado = subprocess.run(
    ["locust", "-f", str(RAIZ / "stress" / "locustfile.py"),
     "--host", BALANCEADOR, "--headless",
     "--users", USUARIOS, "--spawn-rate", ARRANQUE,
     "--run-time", DURACION, "--only-summary"],
    cwd=str(RAIZ), env=entorno,
)

fin = datetime.datetime.now()
print("=" * 60)
print("ventana para New Relic: %s a %s"
      % (inicio.strftime("%H:%M"), fin.strftime("%H:%M")))
print("=" * 60)
sys.exit(resultado.returncode)
