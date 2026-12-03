import csv
import logging
import smtplib
from datetime import datetime, time, timedelta

import requests
from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.core import signing
from django.http import Http404, HttpResponse
from django.contrib.auth.decorators import permission_required
from django.utils import timezone
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from carrito.cart import Carrito
from carrito.comprobante import codigo_desde, generar_pdf, url_comprobante, url_qr
from carrito.models import DetalleReserva, HistorialReserva, Reserva, StockInsuficiente, unidades_apartadas
from home.models import Tienda
from productos.models import Resena
from productos.models import Productos

logger = logging.getLogger(__name__)

RECAPTCHA_VERIFY_URL = "https://www.google.com/recaptcha/api/siteverify"
MENSAJE_SIN_STOCK = "No hay mas stock de este producto."


def _volver(request, por_defecto="productos:index"):
    """Redirige a ?next= si es una URL segura del propio sitio; si no, a `por_defecto`."""
    siguiente = request.GET.get("next") or request.POST.get("next")
    if siguiente and url_has_allowed_host_and_scheme(
        siguiente, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(siguiente)
    return redirect(por_defecto)


def _tienda_sugerida(request):
    """MR-128: preselecciona la tienda de la última reserva del cliente."""
    cliente = getattr(request.user, "cliente", None) if request.user.is_authenticated else None
    if cliente:
        ultima = cliente.reservas.exclude(tienda=None).values_list("tienda_id", flat=True).first()
        if ultima:
            return ultima
    return None


def carrito(request):
    """Página del carrito con el formulario de reserva."""
    return render(request, "carrito/index.html", {
        "tiendas": Tienda.objects.filter(activa=True),
        "tienda_sugerida": _tienda_sugerida(request),
    })


def agregar_producto(request, producto_id):
    carrito = Carrito(request)
    producto = get_object_or_404(Productos, id=producto_id)

    mensaje = carrito.agregar_prod(producto)
    if mensaje == MENSAJE_SIN_STOCK:
        # Antes se renderizaba productos/index.html sin productos (página vacía)
        messages.warning(request, f"No hay más stock disponible de «{producto.nombre}».")
    else:
        messages.success(request, f"«{producto.nombre}» se agregó al carrito.")
    return _volver(request)


def eliminar_producto(request, producto_id):
    carrito = Carrito(request)
    producto = get_object_or_404(Productos, id=producto_id)
    carrito.eliminar(producto)
    return _volver(request, "carrito:index")


def restar_producto(request, producto_id):
    carrito = Carrito(request)
    producto = get_object_or_404(Productos, id=producto_id)
    carrito.restar(producto)
    return _volver(request, "carrito:index")


def limpiar_carrito(request):
    carrito = Carrito(request)
    carrito.limpiar()
    messages.info(request, "Vaciaste el carrito.")
    return _volver(request, "carrito:index")


def verificar_recaptcha(token, ip=None):
    """Valida el token contra Google. Devuelve True solo si Google responde success=True."""
    if not token:
        return False
    data = {"secret": settings.RECAPTCHA_PRIVATE_KEY, "response": token}
    if ip:
        data["remoteip"] = ip
    try:
        respuesta = requests.post(RECAPTCHA_VERIFY_URL, data=data, timeout=5)
        resultado = respuesta.json()
    except (requests.RequestException, ValueError):
        logger.exception("No se pudo verificar reCAPTCHA")
        return False
    return bool(resultado.get("success"))


@require_POST
def enviar_correo(request):
    carrito_sesion = request.session.get("carrito") or {}
    if not carrito_sesion:
        messages.error(request, "No puedes reservar un carrito vacío.")
        return redirect("carrito:index")

    # 1. Correo válido
    correo = (request.POST.get("correo") or "").strip()
    try:
        validate_email(correo)
    except ValidationError:
        messages.error(request, "Ingresa un correo electrónico válido.")
        return redirect("carrito:index")

    # 1b. Tienda de retiro (MR-128): obligatoria si hay tiendas activas
    tienda = None
    if Tienda.objects.filter(activa=True).exists():
        tienda = Tienda.objects.filter(activa=True, pk=request.POST.get("tienda") or None).first() \
            if (request.POST.get("tienda") or "").isdigit() else None
        if tienda is None:
            messages.error(request, "Elige la tienda donde retirarás tu reserva.")
            return redirect("carrito:index")

    # 2. reCAPTCHA: ahora se comprueba la respuesta de Google (antes se ignoraba)
    if not verificar_recaptcha(request.POST.get("g-recaptcha-response"), request.META.get("REMOTE_ADDR")):
        messages.error(request, "No pudimos verificar que no eres un robot. Inténtalo de nuevo.")
        return redirect("carrito:index")

    # 3 y 4. Revalidar stock y precio contra la base de datos y registrar la reserva (MR-116, MR-126).
    #    Todo ocurre dentro de una sola transacción corta: la comprobación del stock disponible
    #    y la creación de la reserva no pueden separarse, o dos clientes podrían apartar la
    #    misma última unidad. No se mantiene abierta mientras se envían los correos.
    cliente = getattr(request.user, "cliente", None) if request.user.is_authenticated else None
    ids = [int(k) for k in carrito_sesion.keys()]
    with transaction.atomic():
        en_bd = {p.id: p for p in Productos.objects.select_for_update().filter(id__in=ids)}
        apartadas = unidades_apartadas(ids)
        problemas, precio_cambiado = [], False
        for key, item in carrito_sesion.items():
            producto = en_bd.get(int(key))
            nombre = item.get("nombre", "un producto")
            if producto is None:
                problemas.append(f"«{nombre}» ya no está disponible")
                continue
            disponible = max(producto.cantidad - apartadas.get(producto.id, 0), 0)
            if item["cantidad"] > disponible:
                problemas.append(
                    f"de «{nombre}» quedan {disponible} unidad{'es' if disponible != 1 else ''} disponible{'s' if disponible != 1 else ''}"
                )
            if item["precio"] != producto.precio:
                # El precio de la sesión quedó desactualizado: se corrige y se avisa antes de reservar
                messages.warning(request, f"El precio de «{nombre}» cambió de ${item['precio']} a ${producto.precio}.")
                item["precio"] = producto.precio
                item["acumulado"] = producto.precio * item["cantidad"]
                precio_cambiado = True
        if problemas or precio_cambiado:
            Carrito(request).guardar_carrito()
            if problemas:
                messages.error(request, "No pudimos reservar: " + "; ".join(problemas) + ". Ajusta tu carrito.")
            else:
                messages.info(request, "Actualizamos tu carrito con los precios vigentes. Revísalo y vuelve a enviar.")
            return redirect("carrito:index")

        reserva = Reserva.objects.create(cliente=cliente, correo=correo, tienda=tienda)
        total = 0
        for key, item in carrito_sesion.items():
            producto = en_bd[int(key)]
            DetalleReserva.objects.create(
                reserva=reserva, producto=producto, nombre=producto.nombre,
                precio=producto.precio, cantidad=item["cantidad"],
            )
            total += producto.precio * item["cantidad"]
        reserva.total = total
        reserva.save(update_fields=["total"])
        HistorialReserva.objects.create(  # MR-124
            reserva=reserva, estado_nuevo=Reserva.Estado.PENDIENTE,
            usuario=request.user if request.user.is_authenticated else None,
            origen=HistorialReserva.Origen.CLIENTE, nota="Solicitud enviada desde el carrito.",
        )

    # 5. Enviar los correos. Si fallan, la reserva se elimina y el carrito se conserva.
    try:
        _enviar_correos_reserva(reserva, request)
    except (smtplib.SMTPException, OSError) as error:
        logger.exception("Error al enviar el correo de reserva")
        reserva.delete()
        mensaje = "No pudimos enviar el correo en este momento. Tu carrito se mantuvo; inténtalo más tarde."
        if settings.DEBUG:
            # Solo en desarrollo: muestra la causa para diagnosticar la configuración SMTP del .env
            detalle = "credenciales de correo rechazadas (revisa EMAIL_HOST_USER y EMAIL_HOST_PASSWORD en .env)" \
                if isinstance(error, smtplib.SMTPAuthenticationError) else f"{type(error).__name__}: {error}"
            mensaje += f" [DEBUG: {detalle}]"
        messages.error(request, mensaje)
        return redirect("carrito:index")

    Carrito(request).limpiar()
    return render(request, "carrito/confirmacion.html", {"reserva": reserva, "correo": correo, "total": reserva.total,
                                                         "url_comprobante": url_comprobante(reserva)})


def _detalle_texto(reserva):
    lineas = ""
    for d in reserva.detalles.all():
        lineas += f"Producto: {d.nombre}\nPrecio: ${d.precio}\nCantidad: {d.cantidad}\nSubtotal: ${d.subtotal}\n\n"
    return lineas


def _enviar_correos_reserva(reserva, request):
    """Envía el detalle al cliente y el aviso a la tienda. El remitente es siempre la tienda (MR-112)."""
    detalle = _detalle_texto(reserva)
    vence = timezone.localtime(reserva.vence).strftime("%d/%m/%Y %H:%M")
    t = reserva.tienda
    tienda = (f"\nRetiro en: {t.nombre} — {t.direccion}, {t.ciudad}\n"
              f"Horario: lunes a viernes {t.horario_semana} · sábados {t.horario_sabado} · domingos {t.horario_domingo}\n"
              f"Cómo llegar: {t.como_llegar_url}\n") if t else ""
    mensaje_cliente = (
        f"Tu código de reserva es: {reserva.codigo}\n\n"
        f"Tus productos escogidos son: \n\n{detalle} \n Total de tu reserva: ${reserva.total} \n{tienda}"
        f" ¡Tienes hasta el {vence} para acercarte al local, mostrar tu código y pagar para obtener tus productos!\n\n"
        f"Adjuntamos tu comprobante en PDF. También puedes descargarlo aquí: {url_comprobante(reserva, request)}"
    )
    mensaje_tienda = (
        f"Reserva {reserva.codigo}\n"
        f"El cliente de correo: {reserva.correo}"
        + (f" (cliente registrado: {reserva.cliente})" if reserva.cliente else "")
        + f", solicitó la reserva de los siguientes productos: \n\n{detalle} \n Total de la reserva: ${reserva.total} \n"
        + (f" Tienda de retiro: {t.nombre} ({t.ciudad})\n" if t else "")
        + f" Vence el {vence}. Gestiónala en el panel de reservas."
    )
    correo_cliente = EmailMessage(
        f"Reserva {reserva.codigo} - Minimarket Los Tios",
        mensaje_cliente,
        settings.DEFAULT_FROM_EMAIL,
        [reserva.correo],
    )
    # MR-134: comprobante con QR adjunto
    correo_cliente.attach(f"Reserva_{reserva.codigo}.pdf", generar_pdf(reserva, url_qr(reserva, request)), "application/pdf")
    correo_cliente.send(fail_silently=False)
    EmailMessage(
        f"¡Nueva reserva {reserva.codigo}!" + (f" · {t.nombre}" if t else ""),
        mensaje_tienda,
        settings.DEFAULT_FROM_EMAIL,
        [settings.STORE_EMAIL],
        reply_to=[reserva.correo],
    ).send(fail_silently=False)


# --------------------------------------------------------------------------- #
#  Panel de reservas del personal (MR-116)
#  Ver: permiso carrito.view_reserva · Cambiar estado: carrito.gestionar_reservas
# --------------------------------------------------------------------------- #
@permission_required("carrito.view_reserva", raise_exception=True)
def panel_reservas(request):
    Reserva.vencer_pendientes()  # MR-121
    Reserva.enviar_recordatorios()  # MR-129
    reservas = Reserva.objects.select_related("cliente__usuario", "tienda").prefetch_related("detalles")
    estado = request.GET.get("estado", "")
    if estado in Reserva.Estado.values:
        reservas = reservas.filter(estado=estado)
    tienda_activa = _tienda_filtro(request)  # MR-128
    base = Reserva.objects.all()
    if tienda_activa:
        reservas = reservas.filter(tienda=tienda_activa)
        base = base.filter(tienda=tienda_activa)
    consulta = request.GET.get("q", "").strip()
    if consulta:
        reservas = reservas.filter(Q(codigo__icontains=consulta) | Q(correo__icontains=consulta))
    conteo = {e: base.filter(estado=e).count() for e in Reserva.Estado.values}
    return render(request, "carrito/panel_reservas.html", {
        "reservas": reservas[:200],
        "tiendas": Tienda.objects.all(),
        "tienda_activa": tienda_activa,
        "estados": Reserva.Estado.choices,
        "estado_activo": estado,
        "consulta": consulta,
        "conteo": conteo,
        "por_vencer": sum(1 for r in base.filter(estado=Reserva.Estado.PENDIENTE) if r.esta_vencida),
        "resenas_pendientes": Resena.objects.filter(estado=Resena.Estado.PENDIENTE).count(),  # MR-133
    })


def _tienda_filtro(request):
    """MR-128: lee ?tienda=<id> para filtrar panel y reportes."""
    valor = request.GET.get("tienda", "")
    return Tienda.objects.filter(pk=valor).first() if valor.isdigit() else None


@permission_required("carrito.view_reserva", raise_exception=True)
def detalle_reserva(request, codigo):
    reserva = get_object_or_404(
        Reserva.objects.select_related("tienda").prefetch_related("detalles", "historial__usuario"), codigo=codigo)
    return render(request, "carrito/detalle_reserva.html", {"reserva": reserva, "estados": Reserva.Estado.choices,
                                                            "url_comprobante": url_comprobante(reserva)})


TRANSICIONES = {
    Reserva.Estado.PENDIENTE: {Reserva.Estado.RETIRADA, Reserva.Estado.CANCELADA, Reserva.Estado.VENCIDA},
    Reserva.Estado.VENCIDA: {Reserva.Estado.RETIRADA, Reserva.Estado.CANCELADA},
}


@require_POST
@permission_required("carrito.gestionar_reservas", raise_exception=True)
def cambiar_estado_reserva(request, codigo):
    reserva = get_object_or_404(Reserva, codigo=codigo)
    nuevo = request.POST.get("estado")
    if nuevo not in TRANSICIONES.get(reserva.estado, set()):
        messages.error(request, f"La reserva {reserva.codigo} no puede pasar de «{reserva.get_estado_display()}» a ese estado.")
    else:
        nota = (request.POST.get("nota") or "").strip()[:200]
        try:
            reserva.cambiar_estado(nuevo, usuario=request.user, origen=HistorialReserva.Origen.PERSONAL, nota=nota)  # MR-124
        except StockInsuficiente as error:  # MR-127: no se entrega lo que no hay
            messages.error(request, f"Reserva {reserva.codigo}: {error} Ajusta el stock o cancela la reserva.")
        else:
            texto = f"Reserva {reserva.codigo}: {reserva.get_estado_display()}."
            if nuevo == Reserva.Estado.RETIRADA:
                texto += f" Se registró la venta #{reserva.venta.id} y se descontó el stock."
            messages.success(request, texto)
    return _volver(request, "carrito:panel_reservas")


# --------------------------------------------------------------------------- #
#  Reportes de reservas para el vendedor (MR-125)
# --------------------------------------------------------------------------- #
def _rango_fechas(request):
    """Lee ?desde=AAAA-MM-DD&hasta=AAAA-MM-DD. Por defecto, los últimos 30 días."""
    hoy = timezone.localdate()

    def leer(nombre, defecto):
        try:
            return datetime.strptime(request.GET.get(nombre, ""), "%Y-%m-%d").date()
        except ValueError:
            return defecto

    desde = leer("desde", hoy - timedelta(days=29))
    hasta = leer("hasta", hoy)
    if desde > hasta:
        desde, hasta = hasta, desde
    tz = timezone.get_current_timezone()
    inicio = timezone.make_aware(datetime.combine(desde, time.min), tz)
    fin = timezone.make_aware(datetime.combine(hasta + timedelta(days=1), time.min), tz)
    return desde, hasta, inicio, fin


@permission_required("carrito.view_reserva", raise_exception=True)
def reportes(request):
    Reserva.vencer_pendientes()
    desde, hasta, inicio, fin = _rango_fechas(request)
    reservas = Reserva.objects.filter(creada__gte=inicio, creada__lt=fin)
    tienda_activa = _tienda_filtro(request)  # MR-128
    if tienda_activa:
        reservas = reservas.filter(tienda=tienda_activa)

    if request.GET.get("formato") == "csv":
        return _reservas_csv(reservas, desde, hasta)

    por_estado = dict(reservas.values_list("estado").annotate(n=Count("id")))
    montos = dict(reservas.values_list("estado").annotate(m=Sum("total")))
    total = sum(por_estado.values())
    cerradas = sum(por_estado.get(e, 0) for e in ("retirada", "vencida", "cancelada"))
    tasa_retiro = round(100 * por_estado.get("retirada", 0) / cerradas) if cerradas else None

    # Reservas por día (para el gráfico de barras)
    conteo_dia = {}
    for creada in reservas.values_list("creada", flat=True):
        dia = timezone.localtime(creada).date()
        conteo_dia[dia] = conteo_dia.get(dia, 0) + 1
    dias, d = [], desde
    while d <= hasta:
        dias.append({"fecha": d, "n": conteo_dia.get(d, 0)})
        d += timedelta(days=1)
    maximo = max([x["n"] for x in dias] + [1])
    for x in dias:
        x["alto"] = round(100 * x["n"] / maximo)

    top = (
        DetalleReserva.objects.filter(reserva__in=reservas)
        .values("nombre")
        .annotate(unidades=Sum("cantidad"), reservas=Count("reserva", distinct=True))
        .order_by("-unidades", "nombre")[:5]
    )
    return render(request, "carrito/reportes.html", {
        "desde": desde, "hasta": hasta, "total": total,
        "estados": [
            {"valor": v, "nombre": n, "n": por_estado.get(v, 0), "monto": montos.get(v) or 0,
             "pct": round(100 * por_estado.get(v, 0) / total) if total else 0}
            for v, n in Reserva.Estado.choices
        ],
        "monto_reservado": sum(m or 0 for m in montos.values()),
        "monto_retirado": montos.get("retirada") or 0,
        "tasa_retiro": tasa_retiro,
        "dias": dias, "maximo": maximo,
        "top": top,
        "tiendas": Tienda.objects.all(),
        "tienda_activa": tienda_activa,
        "por_tienda": list(reservas.values("tienda__nombre").annotate(n=Count("id"), monto=Sum("total")).order_by("-n")),
        "rangos": [(texto, timezone.localdate() - timedelta(days=n), timezone.localdate())
                   for texto, n in (("7 días", 6), ("30 días", 29), ("90 días", 89))],
    })


def _reservas_csv(reservas, desde, hasta):
    """Descarga para Excel: separador «;» y BOM UTF-8 para que se vean bien las tildes."""
    respuesta = HttpResponse(content_type="text/csv; charset=utf-8")
    respuesta["Content-Disposition"] = f'attachment; filename="reservas_{desde:%Y%m%d}_{hasta:%Y%m%d}.csv"'
    respuesta.write("\ufeff")
    w = csv.writer(respuesta, delimiter=";")
    w.writerow(["Código", "Creada", "Vence", "Estado", "Tienda", "Correo", "Cliente", "Productos", "Unidades", "Total",
                "Gestionada por"])
    for r in reservas.select_related("cliente__usuario", "gestionada_por", "tienda").prefetch_related("detalles").order_by("creada"):
        detalles = list(r.detalles.all())
        w.writerow([
            r.codigo,
            timezone.localtime(r.creada).strftime("%d/%m/%Y %H:%M"),
            timezone.localtime(r.vence).strftime("%d/%m/%Y %H:%M"),
            r.get_estado_display(),
            r.tienda.nombre if r.tienda else "",
            r.correo,
            str(r.cliente) if r.cliente else "",
            ", ".join(f"{d.cantidad} x {d.nombre}" for d in detalles),
            sum(d.cantidad for d in detalles),
            r.total,
            r.gestionada_por.username if r.gestionada_por else "",
        ])
    return respuesta



# --------------------------------------------------------------------------- #
#  Comprobante PDF con QR (MR-134)
# --------------------------------------------------------------------------- #
def comprobante(request, token):
    """Descarga el comprobante. El token firmado evita que se adivinen comprobantes ajenos."""
    try:
        codigo = codigo_desde(token)
    except signing.BadSignature:
        raise Http404("Comprobante no válido")
    reserva = get_object_or_404(Reserva.objects.select_related("tienda", "cliente__usuario").prefetch_related("detalles"),
                                codigo=codigo)
    respuesta = HttpResponse(generar_pdf(reserva, url_qr(reserva, request)), content_type="application/pdf")
    modo = "attachment" if request.GET.get("descargar") else "inline"
    respuesta["Content-Disposition"] = f'{modo}; filename="Reserva_{reserva.codigo}.pdf"'
    return respuesta
