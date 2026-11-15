"""MR-124: crea la entrada «Reserva creada» para las reservas que ya existían antes del historial.

Si la reserva ya no está pendiente, agrega además su estado actual (con la fecha de su
última actualización), para que la línea de tiempo no quede vacía.
"""
from django.db import migrations


def crear_historial(apps, schema_editor):
    Reserva = apps.get_model("carrito", "Reserva")
    Historial = apps.get_model("carrito", "HistorialReserva")
    nuevos = []
    for r in Reserva.objects.filter(historial__isnull=True):
        nuevos.append(Historial(reserva=r, estado_anterior="", estado_nuevo="pendiente", origen="cliente",
                                fecha=r.creada, nota="Registrado al actualizar el sistema."))
        if r.estado != "pendiente":
            nuevos.append(Historial(reserva=r, estado_anterior="pendiente", estado_nuevo=r.estado,
                                    usuario=r.gestionada_por,
                                    origen="personal" if r.gestionada_por_id else "sistema",
                                    fecha=r.actualizada, nota="Registrado al actualizar el sistema."))
    Historial.objects.bulk_create(nuevos)


class Migration(migrations.Migration):
    dependencies = [("carrito", "0003_historialreserva")]
    operations = [migrations.RunPython(crear_historial, migrations.RunPython.noop)]
