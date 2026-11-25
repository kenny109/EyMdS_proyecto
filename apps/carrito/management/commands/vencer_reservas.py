"""MR-121: marca como vencidas las reservas pendientes con el plazo de 24 h cumplido.
MR-129: además envía el recordatorio a las que vencen pronto y avisa a los clientes de las vencidas.

Uso:  python manage.py vencer_reservas
Conviene programarlo cada hora en el Programador de tareas de Windows (o cron en Linux).
"""
from django.core.management.base import BaseCommand

from carrito.models import Reserva


class Command(BaseCommand):
    help = "Vence las reservas con el plazo cumplido y envía recordatorios a las que vencen pronto."

    def handle(self, *args, **options):
        vencidas = Reserva.vencer_pendientes()
        recordatorios = Reserva.enviar_recordatorios()
        self.stdout.write(self.style.SUCCESS(
            f"{vencidas} reserva(s) marcada(s) como vencida(s). {recordatorios} recordatorio(s) enviado(s)."))
