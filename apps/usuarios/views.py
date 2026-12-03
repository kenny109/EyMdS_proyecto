from django.conf import settings
from django.contrib import messages
import json

from django.contrib.auth import login, logout
from django.db import transaction
from django.utils import timezone
from django.contrib.auth.decorators import login_required
from django.core.mail import send_mail
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from carrito.comprobante import url_comprobante
from carrito.models import HistorialReserva, Reserva
from productos.models import Productos
from home.permissions import staff_required

from .forms import EliminarCuentaForm, PerfilClienteForm, RegistroClienteForm, UsuarioForm
from .models import Cliente, Favorito, Usuario


# --------------------------------------------------------------------------- #
#  Portal interno del personal (MR-110)
# --------------------------------------------------------------------------- #
@staff_required
def home(request):
    usuarios_registrados = Usuario.objects.all()
    contexto = {"usuarios": usuarios_registrados, "total_clientes": Cliente.objects.count()}
    return render(request, "usuarios/index.html", contexto)


####### Formulario Crear Usuarios###
@staff_required
def crear_usuarios(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        form = UsuarioForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect("usuarios:home")
    else:
        form = UsuarioForm()
    return render(request, "usuarios/crear_usuarios.html", {"form": form})


####### Busqueda de Usuarios ####
@staff_required
def buscar_usuarios(request: HttpRequest) -> HttpResponse:
    if request.method == 'POST':
        termino_busqueda = request.POST.get('termino_busqueda')
        usuario = Usuario.objects.filter(nombre__icontains=termino_busqueda)
        context = {'usuarios': usuario}
        return render(request, 'usuarios/buscar_usuarios.html', context)
    else:
        return render(request, 'usuarios/buscar_usuarios.html')


# --------------------------------------------------------------------------- #
#  Cuentas de cliente (MR-115)
# --------------------------------------------------------------------------- #
def registro_cliente(request: HttpRequest) -> HttpResponse:
    """Registro público: crea el usuario + su ficha de cliente e inicia sesión."""
    if request.user.is_authenticated:
        return redirect("usuarios:mi_cuenta")

    siguiente = request.POST.get("next") or request.GET.get("next") or ""
    if request.method == "POST":
        form = RegistroClienteForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            messages.success(request, f"¡Bienvenido, {user.first_name}! Tu cuenta de cliente quedó creada.")
            if siguiente and url_has_allowed_host_and_scheme(
                siguiente, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return redirect(siguiente)
            return redirect("productos:index")
    else:
        form = RegistroClienteForm()
    return render(request, "usuarios/registro_cliente.html", {"form": form, "next": siguiente})


def _cliente_de(request):
    """Devuelve el Cliente del usuario conectado (lo crea si la cuenta no tenía ficha)."""
    cliente, _ = Cliente.objects.get_or_create(usuario=request.user)
    return cliente


@login_required
def mi_cuenta(request: HttpRequest) -> HttpResponse:
    Reserva.vencer_pendientes()  # MR-121
    cliente = _cliente_de(request)
    if request.method == "POST":
        form = PerfilClienteForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Tus datos se actualizaron.")
            return redirect("usuarios:mi_cuenta")
    else:
        form = PerfilClienteForm(instance=request.user)
    ultimas = cliente.reservas.prefetch_related("detalles")[:3]
    return render(request, "usuarios/mi_cuenta.html", {
        "form": form, "cliente": cliente, "ultimas": ultimas,
        "total_favoritos": request.user.favoritos.count(),
        "form_eliminar": EliminarCuentaForm(request.user),
    })


@login_required
def mis_reservas(request: HttpRequest) -> HttpResponse:
    Reserva.vencer_pendientes()  # MR-121
    cliente = _cliente_de(request)
    reservas = cliente.reservas.select_related("tienda").prefetch_related("detalles")
    return render(request, "usuarios/mis_reservas.html", {"reservas": reservas})


@login_required
def mi_reserva(request: HttpRequest, codigo: str) -> HttpResponse:
    Reserva.vencer_pendientes()  # MR-121
    # Permiso (MR-116): un cliente solo puede ver sus propias reservas; las de otros dan 404.
    reserva = get_object_or_404(
        Reserva.objects.select_related("tienda").prefetch_related("detalles", "historial"), codigo=codigo, cliente__usuario=request.user
    )
    return render(request, "usuarios/mi_reserva.html", {"reserva": reserva, "url_comprobante": url_comprobante(reserva)})


@require_POST
@login_required
def cancelar_mi_reserva(request: HttpRequest, codigo: str) -> HttpResponse:
    """MR-121: el cliente cancela una reserva propia que siga pendiente y dentro de plazo."""
    reserva = get_object_or_404(Reserva, codigo=codigo, cliente__usuario=request.user)
    if not reserva.puede_cancelar_cliente:
        messages.error(request, "Esta reserva ya no se puede cancelar.")
        return redirect("usuarios:mi_reserva", codigo=codigo)
    reserva.cambiar_estado(Reserva.Estado.CANCELADA, usuario=request.user, origen=HistorialReserva.Origen.CLIENTE,
                           nota="Cancelada por el cliente desde su cuenta.")  # MR-124
    # Aviso a la tienda; si el correo falla, la cancelación igual queda registrada
    send_mail(
        f"Reserva {reserva.codigo} cancelada por el cliente",
        f"El cliente {reserva.cliente} ({reserva.correo}) canceló la reserva {reserva.codigo} "
        f"por ${reserva.total}. Ya no es necesario apartar sus productos.",
        settings.DEFAULT_FROM_EMAIL,
        [settings.STORE_EMAIL],
        fail_silently=True,
    )
    messages.success(request, f"Cancelaste la reserva {reserva.codigo}.")
    return redirect("usuarios:mi_reserva", codigo=codigo)


# --------------------------------------------------------------------------- #
#  Favoritos (MR-123)
# --------------------------------------------------------------------------- #
@login_required
def mis_favoritos(request: HttpRequest) -> HttpResponse:
    ids = request.user.favoritos.values_list("producto_id", flat=True)
    productos = Productos.objects.con_disponible().con_resenas().select_related("categoria").filter(id__in=ids).order_by("nombre")
    return render(request, "usuarios/mis_favoritos.html", {"productos": productos})


@require_POST
@login_required
def alternar_favorito(request: HttpRequest, producto_id: int) -> HttpResponse:
    """Agrega el producto a favoritos o lo quita si ya estaba."""
    producto = get_object_or_404(Productos, pk=producto_id)
    favorito, creado = Favorito.objects.get_or_create(usuario=request.user, producto=producto)
    if creado:
        messages.success(request, f"«{producto.nombre}» se guardó en tus favoritos.")
    else:
        favorito.delete()
        messages.info(request, f"Quitaste «{producto.nombre}» de tus favoritos.")
    siguiente = request.POST.get("next") or ""
    if siguiente and url_has_allowed_host_and_scheme(
        siguiente, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(siguiente)
    return redirect("usuarios:mis_favoritos")


# --------------------------------------------------------------------------- #
#  Privacidad de los datos del cliente (MR-132)
# --------------------------------------------------------------------------- #
def _fecha(valor):
    return timezone.localtime(valor).strftime("%Y-%m-%d %H:%M") if valor else None


@login_required
def descargar_mis_datos(request: HttpRequest) -> HttpResponse:
    """Entrega en un archivo JSON todos los datos personales que la tienda guarda del usuario."""
    user = request.user
    cliente = getattr(user, "cliente", None)
    reservas = cliente.reservas.select_related("tienda").prefetch_related("detalles", "historial") if cliente else []
    datos = {
        "generado": _fecha(timezone.now()),
        "cuenta": {
            "usuario": user.username, "nombre": user.first_name, "apellido": user.last_name, "correo": user.email,
            "telefono": cliente.telefono if cliente else "", "registrado": _fecha(user.date_joined),
            "ultimo_acceso": _fecha(user.last_login),
            "acepto_privacidad": _fecha(cliente.acepto_privacidad) if cliente else None,
        },
        "reservas": [{
            "codigo": r.codigo, "estado": r.get_estado_display(), "creada": _fecha(r.creada), "total": r.total,
            "correo": r.correo, "tienda": r.tienda.nombre if r.tienda else None,
            "productos": [{"nombre": d.nombre, "cantidad": d.cantidad, "precio": d.precio} for d in r.detalles.all()],
            "historial": [{"fecha": _fecha(h.fecha), "cambio": h.descripcion, "nota": h.nota} for h in r.historial.all()],
        } for r in reservas],
        "favoritos": [f.producto.nombre for f in user.favoritos.select_related("producto")],
        "resenas": [{"producto": r.producto.nombre, "calificacion": r.calificacion, "comentario": r.comentario,
                     "estado": r.get_estado_display(), "fecha": _fecha(r.creada)}
                    for r in user.resenas.select_related("producto")],  # MR-133
    }
    respuesta = HttpResponse(json.dumps(datos, ensure_ascii=False, indent=2), content_type="application/json; charset=utf-8")
    respuesta["Content-Disposition"] = f'attachment; filename="mis_datos_{user.username}.json"'
    return respuesta


@require_POST
@login_required
def eliminar_mi_cuenta(request: HttpRequest) -> HttpResponse:
    """Borra la cuenta del cliente. Sus reservas pendientes se cancelan y las demás se conservan
    para la contabilidad de la tienda, pero sin datos que lo identifiquen."""
    user = request.user
    if user.is_staff or user.is_superuser:
        messages.error(request, "Las cuentas del personal se eliminan desde el panel de administración.")
        return redirect("usuarios:mi_cuenta")
    form = EliminarCuentaForm(user, request.POST)
    if not form.is_valid():
        messages.error(request, "No eliminamos tu cuenta: " + " ".join(form.errors.get("password", [])))
        return redirect("usuarios:mi_cuenta")

    cliente = getattr(user, "cliente", None)
    with transaction.atomic():
        if cliente:
            for reserva in cliente.reservas.filter(estado=Reserva.Estado.PENDIENTE):
                reserva.cambiar_estado(Reserva.Estado.CANCELADA, usuario=user, origen=HistorialReserva.Origen.CLIENTE,
                                       nota="Cancelada al eliminar la cuenta del cliente.")
            # Anonimizar: la tienda conserva qué se vendió, pero no a quién
            cliente.reservas.update(correo="cuenta-eliminada@anonimo.invalid", cliente=None)
        from home.models import IntentoFallido
        IntentoFallido.objects.filter(usuario__iexact=user.username).delete()
        HistorialReserva.objects.filter(usuario=user).update(usuario=None)
        usuario = user.username
        logout(request)
        user.delete()  # borra también su ficha de cliente, sus favoritos y sus reseñas
    messages.success(request, "Tu cuenta y tus datos personales se eliminaron. Gracias por haber comprado con nosotros.")
    import logging
    logging.getLogger("usuarios").info("Cuenta de cliente eliminada a pedido del titular: %s", usuario)
    return redirect("Home:home")
