from django.db import models
from django.db.models import ExpressionWrapper, F, IntegerField, Q, Sum, Value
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
