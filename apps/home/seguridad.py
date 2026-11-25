"""MR-130: bloqueo temporal del inicio de sesión tras varios intentos fallidos.

Se cuenta por usuario + IP: así un atacante no puede probar contraseñas sin límite,
y tampoco puede dejar bloqueado a un cliente legítimo desde otra conexión.
Los intentos quedan guardados en la base de datos (visibles en el admin).
"""
import logging
import math
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver
from django.utils import timezone

from .models import IntentoFallido

logger = logging.getLogger("seguridad")


def ip_de(request):
    # Solo REMOTE_ADDR: X-Forwarded-For lo puede falsificar cualquiera si no hay un proxy de confianza
    return request.META.get("REMOTE_ADDR") if request is not None else None


def _ventana():
    return timedelta(minutes=settings.LOGIN_BLOQUEO_MINUTOS)


def minutos_de_bloqueo(usuario, ip):
    """Minutos que faltan para poder intentar de nuevo (0 si no está bloqueado)."""
    if not usuario:
        return 0
    recientes = IntentoFallido.objects.filter(
        usuario__iexact=usuario, ip=ip, fecha__gte=timezone.now() - _ventana()
    ).order_by("-fecha")
    if recientes.count() < settings.LOGIN_MAX_INTENTOS:
        return 0
    restante = recientes.first().fecha + _ventana() - timezone.now()
    return max(1, math.ceil(restante.total_seconds() / 60))


@receiver(user_login_failed)
def registrar_fallo(sender, credentials, request=None, **kwargs):
    usuario = (credentials or {}).get("username") or ""
    if not usuario or request is None:
        return
    ip = ip_de(request)
    IntentoFallido.objects.create(usuario=usuario[:150], ip=ip)
    if minutos_de_bloqueo(usuario, ip):
        logger.warning("Inicio de sesión bloqueado para «%s» desde %s tras %s intentos fallidos",
                       usuario, ip, settings.LOGIN_MAX_INTENTOS)


@receiver(user_logged_in)
def limpiar_fallos(sender, request, user, **kwargs):
    IntentoFallido.objects.filter(usuario__iexact=user.get_username(), ip=ip_de(request)).delete()


class BloqueoLoginMixin:
    """Se agrega a un AuthenticationForm: rechaza el intento sin probar la contraseña
    mientras el usuario esté bloqueado desde esa IP."""

    error_bloqueo = ("Demasiados intentos fallidos. Por seguridad, espera {minutos} minuto{s} "
                     "antes de volver a intentarlo o recupera tu contraseña.")

    def clean(self):
        from django.core.exceptions import ValidationError
        usuario = self.data.get("username", "")
        minutos = minutos_de_bloqueo(usuario, ip_de(self.request))
        if minutos:
            raise ValidationError(self.error_bloqueo.format(minutos=minutos, s="" if minutos == 1 else "s"),
                                  code="bloqueado")
        return super().clean()
