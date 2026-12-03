from django.db import models
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db.models import Avg, Count, ExpressionWrapper, F, IntegerField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

# Create your models here.

class Categoria (models.Model):
    nombre = models.CharField(max_length=20, null=False)
    descripcion = models.CharField(max_length=20, null=True)
    imagen = models.ImageField(upload_to="imgprod",blank=False, null=True)

    def __str__(self):
        return self.nombre
        

class ProductosQuerySet(models.QuerySet):
    def con_disponible(self):
        """MR-126: anota `stock_disponible` = stock físico menos las unidades apartadas en
        reservas pendientes y dentro de plazo. Es lo que realmente se puede reservar."""
        apartado = Coalesce(
            Sum(
                "detallereserva__cantidad",
                filter=Q(detallereserva__reserva__estado="pendiente",
                         detallereserva__reserva__vence__gte=timezone.now()),
            ),
            Value(0),
            output_field=IntegerField(),
        )
        return self.annotate(stock_apartado=apartado).annotate(
            stock_disponible=ExpressionWrapper(F("cantidad") - F("stock_apartado"), output_field=IntegerField())
        )

    def con_resenas(self):
        """MR-133: promedio y cantidad de reseñas aprobadas de cada producto.
        Se usan subconsultas para no mezclarse con las sumas de con_disponible()."""
        from django.db.models import OuterRef, Subquery
        aprobadas = Resena.objects.filter(producto=OuterRef("pk"), estado=Resena.Estado.APROBADA).values("producto")
        return self.annotate(
            resenas_promedio=Subquery(aprobadas.annotate(v=Avg("calificacion")).values("v")[:1]),
            resenas_total=Coalesce(Subquery(aprobadas.annotate(n=Count("id")).values("n")[:1]), Value(0)),
        )


class Productos(models.Model):
    nombre = models.CharField(max_length=50, null=False)
    precio = models.PositiveIntegerField(null=False)
    cantidad = models.PositiveIntegerField(null=False)
    fecha_ingreso = models.DateField(default=timezone.now, null=False)
    categoria = models.ForeignKey(Categoria, on_delete=models.PROTECT)
    umbral_minimo = models.PositiveIntegerField(null=True, blank=False)
    imagen = models.ImageField(upload_to="imgprod",blank=False, null=True)
    
    def __str__(self):
        return f'{self.nombre} - ${self.precio}.'

    objects = ProductosQuerySet.as_manager()

    @property
    def disponible(self):
        """Unidades que todavía se pueden reservar (nunca negativo). MR-126."""
        valor = getattr(self, "stock_disponible", None)
        if valor is None:
            from carrito.models import unidades_apartadas  # import diferido: evita ciclo productos <-> carrito
            valor = self.cantidad - unidades_apartadas([self.pk]).get(self.pk, 0)
        return max(valor, 0)



class Resena(models.Model):
    """MR-133: calificación y comentario de un cliente que ya retiró el producto.
    Se publica solo cuando la tienda la aprueba."""

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente de revisión"
        APROBADA = "aprobada", "Publicada"
        RECHAZADA = "rechazada", "Rechazada"

    producto = models.ForeignKey(Productos, on_delete=models.CASCADE, related_name="resenas")
    usuario = models.ForeignKey("auth.User", on_delete=models.CASCADE, related_name="resenas")
    calificacion = models.PositiveSmallIntegerField(
        "calificación", validators=[MinValueValidator(1), MaxValueValidator(5)])
    comentario = models.TextField(max_length=500, blank=True)
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PENDIENTE)
    creada = models.DateTimeField(default=timezone.now)
    revisada_por = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name="+", editable=False)

    class Meta:
        verbose_name = "reseña"
        verbose_name_plural = "reseñas"
        ordering = ("-creada",)
        constraints = [models.UniqueConstraint(fields=["producto", "usuario"], name="una_resena_por_producto")]

    def __str__(self):
        return f"{self.producto.nombre} · {self.calificacion}★ · {self.usuario.username}"

    @property
    def estrellas(self):
        return "★" * self.calificacion + "☆" * (5 - self.calificacion)

    @property
    def autor(self):
        """Nombre público: nombre + inicial del apellido (nunca el correo)."""
        u = self.usuario
        if u.first_name:
            return f"{u.first_name} {u.last_name[:1]}.".strip() if u.last_name else u.first_name
        return u.username

    @staticmethod
    def puede_resenar(usuario, producto):
        """Solo quien retiró el producto en alguna reserva (compra verificada)."""
        if not usuario.is_authenticated:
            return False
        from carrito.models import DetalleReserva
        return DetalleReserva.objects.filter(
            producto=producto, reserva__estado="retirada", reserva__cliente__usuario=usuario).exists()
