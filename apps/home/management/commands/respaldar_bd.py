"""MR-131: copia de seguridad de la base de datos SQLite.

Uso:
    python manage.py respaldar_bd                 # crea una copia nueva
    python manage.py respaldar_bd --media         # además comprime las imágenes (carpeta media)
    python manage.py respaldar_bd --conservar 30  # cuántas copias guardar (por defecto RESPALDO_CONSERVAR)
    python manage.py respaldar_bd --listar        # muestra las copias existentes

Usa la API de respaldo de SQLite, así que la copia es consistente aunque el sitio esté funcionando.
Conviene programarlo una vez al día con el Programador de tareas de Windows.
"""
import logging
import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.utils import timezone

from home.sqlite_util import conectar

logger = logging.getLogger("respaldos")
PATRON = "db_*.sqlite3"


def _ruta(ruta):
    """Muestra la ruta relativa a la carpeta del proyecto cuando está dentro de ella."""
    try:
        return str(Path(ruta).resolve().relative_to(Path(settings.BASE_DIR).resolve()))
    except ValueError:
        return str(ruta)


def _tamano(ruta):
    kb = Path(ruta).stat().st_size / 1024
    return f"{kb / 1024:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"


class Command(BaseCommand):
    help = "Crea una copia de seguridad de la base de datos y borra las más antiguas."

    def add_arguments(self, parser):
        parser.add_argument("--conservar", type=int, default=None, help="Cantidad de copias a conservar.")
        parser.add_argument("--media", action="store_true", help="También comprime la carpeta media (imágenes).")
        parser.add_argument("--listar", action="store_true", help="Solo lista las copias existentes.")

    def handle(self, *args, **opciones):
        if connection.vendor != "sqlite":
            raise CommandError("Este comando respalda SQLite. Con otra base de datos usa su herramienta propia "
                               "o «python manage.py dumpdata».")
        destino = Path(settings.RESPALDO_DIR)
        destino.mkdir(parents=True, exist_ok=True)

        if opciones["listar"]:
            copias = sorted(destino.glob(PATRON), reverse=True)
            if not copias:
                self.stdout.write("Todavía no hay respaldos en " + _ruta(destino))
            for c in copias:
                self.stdout.write(f"  {c.name}  ({_tamano(c)})")
            return

        origen = Path(settings.DATABASES["default"]["NAME"])
        sello = timezone.localtime().strftime("%Y%m%d_%H%M%S")
        archivo = destino / f"db_{sello}.sqlite3"

        with conectar(origen) as fuente, conectar(archivo) as copia:
            fuente.backup(copia)
        with conectar(archivo) as copia:
            resultado = copia.execute("PRAGMA integrity_check").fetchone()[0]
        if resultado != "ok":
            archivo.unlink(missing_ok=True)
            logger.error("El respaldo %s salió dañado (%s) y se descartó", archivo.name, resultado)
            raise CommandError(f"La copia no pasó la verificación de integridad ({resultado}).")
        self.stdout.write(self.style.SUCCESS(f"Respaldo creado: {_ruta(archivo)} ({_tamano(archivo)}), integridad verificada."))

        if opciones["media"] and Path(settings.MEDIA_ROOT).exists():
            zip_media = shutil.make_archive(str(destino / f"media_{sello}"), "zip", settings.MEDIA_ROOT)
            self.stdout.write(self.style.SUCCESS(f"Imágenes comprimidas: {_ruta(zip_media)} ({_tamano(zip_media)})."))

        conservar = opciones["conservar"] or settings.RESPALDO_CONSERVAR
        for patron in (PATRON, "media_*.zip"):
            antiguas = sorted(destino.glob(patron), reverse=True)[conservar:]
            for vieja in antiguas:
                vieja.unlink()
            if antiguas and patron == PATRON:
                self.stdout.write(f"Se borraron {len(antiguas)} respaldo(s) antiguo(s); se conservan los últimos {conservar}.")
        logger.info("Respaldo creado: %s", archivo.name)
