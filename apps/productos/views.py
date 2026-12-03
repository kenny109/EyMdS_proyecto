from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.generic import CreateView, DeleteView, DetailView, ListView, UpdateView

from home.permissions import StaffRequiredMixin

from . import models
from .forms import CategoriaForm, ProductosForm, ResenaForm
from .models import Categoria, Productos, Resena

PRODUCTOS_POR_PAGINA = 12

# MR-122: opciones de orden del catálogo -> (texto visible, campos de orden)
ORDENES = {
    "nombre": ("Nombre (A-Z)", ("nombre",)),
    "precio_asc": ("Precio: menor a mayor", ("precio", "nombre")),
    "precio_desc": ("Precio: mayor a menor", ("-precio", "nombre")),
    "nuevos": ("Más nuevos", ("-fecha_ingreso", "-id")),
    # MR-133: primero los de mejor promedio en reseñas; sin reseñas, al final
    "valorados": ("Mejor valorados", (F("resenas_promedio").desc(nulls_last=True), F("resenas_total").desc(), "nombre")),
}


# --------------------------------------------------------------------------- #
#  Catálogo público (MR-114)
# --------------------------------------------------------------------------- #
def index(request: HttpRequest) -> HttpResponse:
    """Catálogo público con búsqueda, filtro por categoría, orden (MR-122) y paginación."""
    orden = request.GET.get("orden", "nombre")
    if orden not in ORDENES:
        orden = "nombre"
    productos = Productos.objects.con_disponible().con_resenas().select_related("categoria").order_by(*ORDENES[orden][1])

    solo_stock = request.GET.get("stock") == "1"
    if solo_stock:
        productos = productos.filter(stock_disponible__gt=0)

    consulta = request.GET.get("q", "").strip()
    if consulta:
        productos = productos.filter(
            Q(nombre__icontains=consulta) | Q(categoria__nombre__icontains=consulta)
        )

    categoria_activa = None
    categoria_id = request.GET.get("categoria", "")
    if categoria_id.isdigit():
        categoria_activa = Categoria.objects.filter(pk=categoria_id).first()
        if categoria_activa:
            productos = productos.filter(categoria=categoria_activa)

    paginador = Paginator(productos, PRODUCTOS_POR_PAGINA)
    page_obj = paginador.get_page(request.GET.get("page"))

    # Parámetros actuales sin "page", para armar los enlaces de paginación
    params = request.GET.copy()
    params.pop("page", None)
    # Para los chips de categoría: conserva búsqueda, orden y filtro de stock (MR-122)
    sin_categoria = params.copy()
    sin_categoria.pop("categoria", None)

    contexto = {
        "productos": page_obj.object_list,
        "page_obj": page_obj,
        "categorias": Categoria.objects.order_by("nombre"),
        "categoria_activa": categoria_activa,
        "consulta": consulta,
        "total_resultados": paginador.count,
        "query_sin_pagina": params.urlencode(),
        "query_sin_categoria": sin_categoria.urlencode(),
        "orden": orden,
        "ordenes": [(clave, texto) for clave, (texto, _) in ORDENES.items()],
        "solo_stock": solo_stock,
        "hay_filtros": bool(consulta or categoria_activa or solo_stock or orden != "nombre"),
    }
    return render(request, "productos/index.html", contexto)


def producto_publico(request: HttpRequest, pk: int) -> HttpResponse:
    """Ficha pública de un producto, con productos relacionados de su categoría y sus reseñas (MR-133)."""
    producto = get_object_or_404(Productos.objects.con_disponible().con_resenas().select_related("categoria"), pk=pk)

    mi_resena = Resena.objects.filter(producto=producto, usuario=request.user).first() if request.user.is_authenticated else None
    puede = Resena.puede_resenar(request.user, producto)
    form = None
    if puede:
        if request.method == "POST":
            form = ResenaForm(request.POST, instance=mi_resena)
            if form.is_valid():
                resena = form.save(commit=False)
                resena.producto, resena.usuario = producto, request.user
                resena.estado, resena.creada = Resena.Estado.PENDIENTE, timezone.now()  # editar la vuelve a revisión
                resena.save()
                messages.success(request, "¡Gracias por tu reseña! Se publicará cuando la tienda la revise.")
                return redirect(f"{reverse('productos:producto_publico', args=[producto.pk])}#resenas")
        else:
            form = ResenaForm(instance=mi_resena)
    resenas = producto.resenas.filter(estado=Resena.Estado.APROBADA).select_related("usuario")
    relacionados = (
        Productos.objects.con_disponible().con_resenas().filter(categoria=producto.categoria)
        .exclude(pk=producto.pk)
        .order_by("-cantidad")[:4]
    )
    return render(
        request,
        "productos/producto_publico.html",
        {"producto": producto, "relacionados": relacionados, "resenas": resenas, "form_resena": form,
         "mi_resena": mi_resena, "puede_resenar": puede,
         "distribucion": _distribucion(resenas)},
    )


def _distribucion(resenas):
    """Cantidad y porcentaje de reseñas por estrella (5 a 1) para las barras de la ficha."""
    total = len(resenas)
    conteo = {i: 0 for i in range(1, 6)}
    for r in resenas:
        conteo[r.calificacion] += 1
    return [{"estrellas": i, "n": conteo[i], "pct": round(100 * conteo[i] / total) if total else 0} for i in range(5, 0, -1)]


def buscar_productos(request: HttpRequest) -> HttpResponse:
    """Ruta antigua de búsqueda (POST). Se mantiene por compatibilidad y redirige
    al catálogo, que ahora busca por GET (MR-114)."""
    termino = (request.POST.get("termino_busqueda") or request.GET.get("q") or "").strip()
    url = reverse("productos:index")
    if termino:
        url = f"{url}?{urlencode({'q': termino})}"
    return redirect(url)


def ingreso_productos(request: HttpRequest) -> HttpResponse:
    """Ruta antigua: su plantilla no existía (error 500). Ahora lleva al formulario
    de creación, que está protegido para el personal (MR-110)."""
    return redirect("productos:productos_create")


# --------------------------------------------------------------------------- #
#  Gestión de categorías (lectura pública, escritura solo personal - MR-110)
# --------------------------------------------------------------------------- #
class CategoriaList(ListView):
    model = models.Categoria
    ordering = ("nombre",)


class CategoriaCreate(StaffRequiredMixin, CreateView):
    model = models.Categoria
    form_class = CategoriaForm
    success_url = reverse_lazy("productos:categoria_list")


class CategoriaDetail(DetailView):
    model = models.Categoria


class CategoriaUpdate(StaffRequiredMixin, UpdateView):
    model = models.Categoria
    form_class = CategoriaForm
    success_url = reverse_lazy("productos:categoria_list")


class CategoriaDelete(StaffRequiredMixin, DeleteView):
    model = models.Categoria
    success_url = reverse_lazy("productos:categoria_list")


# --------------------------------------------------------------------------- #
#  Gestión de productos (lectura pública, escritura solo personal - MR-110)
# --------------------------------------------------------------------------- #
class ProductosList(ListView):
    model = models.Productos

    def get_queryset(self):
        object_list = models.Productos.objects.select_related("categoria").order_by("nombre")
        consulta = self.request.GET.get("consulta")
        if consulta:
            object_list = object_list.filter(nombre__icontains=consulta)
        return object_list  ## Es un objeto Query Set


class ProductosCreate(StaffRequiredMixin, CreateView):
    model = models.Productos
    form_class = ProductosForm
    success_url = reverse_lazy("productos:productos_list")


class ProductosDetail(DetailView):
    model = models.Productos


class ProductosUpdate(StaffRequiredMixin, UpdateView):
    model = models.Productos
    form_class = ProductosForm
    success_url = reverse_lazy("productos:productos_list")


class ProductosDelete(StaffRequiredMixin, DeleteView):
    model = models.Productos
    success_url = reverse_lazy("productos:productos_list")


def enviar_notificacion_stock_bajo(producto):
    subject = 'Notificación de stock bajo'
    message = (
        f'El stock del producto {producto.nombre} ha caído por debajo del umbral mínimo.\n'
        f'El stock actual es de: {producto.cantidad} \n\n ¡Reabastece este producto!'
    )
    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [settings.STORE_EMAIL],
        fail_silently=False,
    )
