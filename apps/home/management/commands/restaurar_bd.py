"""MR-131: restaura la base de datos desde un respaldo creado con respaldar_bd.

Uso (con el servidor detenido):
    python manage.py restaurar_bd respaldos\\db_20261203_020000.sqlite3 --confirmar

Antes de restaurar guarda una copia de la base actual («antes_de_restaurar_...»), por si
hay que volver atrás.
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from home.sqlite_util import conectar


class Command(BaseCommand):
    help = "Reemplaza la base de datos actual por un respaldo (guarda antes una copia de la actual)."

    def add_arguments(self, parser):
        parser.add_argument("archivo", help="Ruta del respaldo .sqlite3")
        parser.add_argument("--confirmar", action="store_true", help="Obligatorio: confirma que quieres reemplazar los datos.")

    def handle(self, *args, archivo, confirmar, **opciones):
        respaldo = Path(archivo)
        if not respaldo.is_file():
            raise CommandError(f"No existe el archivo {respaldo}.")
        with conectar(respaldo) as c:
            if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise CommandError("El respaldo está dañado; no se restauró nada.")
        if not confirmar:
            raise CommandError("Esto reemplaza TODOS los datos actuales. Repite el comando agregando --confirmar.")

        actual = Path(settings.DATABASES["default"]["NAME"])
        destino = Path(settings.RESPALDO_DIR)
        destino.mkdir(parents=True, exist_ok=True)
        seguridad = destino / f"antes_de_restaurar_{timezone.localtime():%Y%m%d_%H%M%S}.sqlite3"
        connection.close()
        with conectar(actual) as fuente, conectar(seguridad) as copia:
            fuente.backup(copia)
        with conectar(respaldo) as fuente, conectar(actual) as base:
            fuente.backup(base)
        self.stdout.write(self.style.SUCCESS(
            f"Base restaurada desde {respaldo.name}. La base anterior quedó guardada en {seguridad.name} (carpeta de respaldos)."))
