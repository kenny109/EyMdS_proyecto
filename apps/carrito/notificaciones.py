"""MR-129: correos al cliente cuando cambia su reserva y recordatorio antes de que venza.

Un fallo del servidor de correo nunca debe impedir cambiar el estado de una reserva:
se registra en el log y la función devuelve False.
"""
import logging
import smtplib

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone

logger = logging.getLogger(__name__)


def _tienda_texto(reserva):
    t = reserva.tienda
    if not t:
        return ""
    return (f"\nTienda de retiro: {t.nombre} — {t.direccion}, {t.ciudad}.\n"
            f"Horario: lunes a viernes {t.horario_semana} · sábados {t.horario_sabado} · domingos {t.horario_domingo}.\n")


def _resumen(reserva):
    lineas = "".join(f"  - {d.cantidad} x {d.nombre}: ${d.subtotal}\n" for d in reserva.detalles.all())
    return f"{lineas}  Total: ${reserva.total}\n"


def _enviar(reserva, asunto, cuerpo):
    try:
        EmailMessage(
            f"{asunto} · Reserva {reserva.codigo}",
            cuerpo + "\n\nAlmacén Los Tíos",
            settings.DEFAULT_FROM_EMAIL,
            [reserva.correo],
            reply_to=[settings.STORE_EMAIL],
        ).send(fail_silently=False)
        return True
    except (smtplib.SMTPException, OSError):
        logger.exception("No se pudo enviar el aviso de la reserva %s", reserva.codigo)
        return False


def avisar_cambio_estado(reserva, estado, origen, nota=""):
    """Avisa al cliente cuando la tienda o el sistema cambian su reserva.
    Si el cambio lo hizo el propio cliente (cancelar desde su cuenta) no se le escribe."""
    if origen == "cliente":
        return False
    motivo = f"\nNota de la tienda: {nota}\n" if nota else ""
    if estado == "retirada":
        return _enviar(reserva, "¡Gracias por tu compra!", (
            f"Hola, confirmamos que retiraste y pagaste tu reserva {reserva.codigo}.\n\n"
            f"{_resumen(reserva)}{_tienda_texto(reserva)}{motivo}\n¡Te esperamos pronto!"))
    if estado == "cancelada":
        return _enviar(reserva, "Tu reserva fue cancelada", (
            f"Hola, la tienda canceló tu reserva {reserva.codigo}.\n{motivo}\n"
            "Los productos volvieron a estar disponibles. Si tienes dudas, responde este correo "
            "o escríbenos por WhatsApp. Puedes hacer una nueva reserva cuando quieras."))
    if estado == "vencida":
        return _enviar(reserva, "Tu reserva venció", (
            f"Hola, tu reserva {reserva.codigo} venció porque pasaron 24 horas sin retiro.\n{motivo}\n"
            "Los productos volvieron a estar disponibles. Si aún los necesitas, puedes hacer una nueva reserva."))
    return False


def avisar_recordatorio(reserva):
    vence = timezone.localtime(reserva.vence).strftime("%d/%m/%Y a las %H:%M")
    return _enviar(reserva, "Tu reserva vence pronto", (
        f"Hola, te recordamos que tu reserva {reserva.codigo} vence el {vence}.\n\n"
        f"{_resumen(reserva)}{_tienda_texto(reserva)}\n"
        "Muestra tu código en la tienda para pagar y retirar. Si ya no la necesitas, puedes cancelarla desde tu cuenta."))
