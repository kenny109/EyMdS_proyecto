"""MR-131: abrir una base SQLite y cerrarla siempre al terminar.

`with sqlite3.connect(...)` solo confirma la transacción, no cierra la conexión; en
Windows el archivo queda bloqueado y no se puede mover ni borrar (por ejemplo, al
limpiar respaldos antiguos). Este ayudante confirma y cierra.
"""
import sqlite3
from contextlib import contextmanager


@contextmanager
def conectar(ruta):
    conexion = sqlite3.connect(ruta)
    try:
        yield conexion
        conexion.commit()
    finally:
        conexion.close()
