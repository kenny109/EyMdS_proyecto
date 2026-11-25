import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models, transaction
from django.db.models import Sum
from django.utils import timezone

PLAZO_RETIRO = timedelta(hours=24)


class StockInsuficiente(Exception):
    """MR-127: no hay stock físico suficiente para entregar la reserva."""


def generar_codigo():
    """Código corto y legible para que el cliente lo muestre en la tienda: LT-7F3K9Q."""
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O ni 1/I para evitar confusiones
    return "LT-" + "".join(secrets.choice(alfabeto) for _ in range(6))


class Reserva(models.Model):
    """Registro de cada solicitud de reserva enviada desde el carrito (MR-116)."""

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente de retiro"
        RETIRADA = "retirada", "Retirada"
        CANCELADA = "cancelada", "Cancelada"
        VENCIDA = "vencida", "Vencida"

    codigo = models.CharField("código", max_length=12, unique=True, default=generar_codigo, editable=False)
    cliente = models.ForeignKey(
        "usuarios.Cliente", on_delete=models.SET_NULL, null=True, blank=True, related_name="reservas"
    )
    correo = models.EmailField("correo del cliente")
    total = models.PositiveIntegerField(default=0)
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PENDIENTE)
    creada = models.DateTimeField("creada el", default=timezone.now, editable=False)
    vence = models.DateTimeField("vence el", editable=False)
    actualizada = models.DateTimeField("última actualización", auto_now=True)
    gestionada_por = models.ForeignKey(
        "auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="reservas_gestionadas",
        verbose_name="gestionada por",
    )
    # MR-128: tienda donde el cliente retirará y pagará
    tienda = models.ForeignKey(
        "home.Tienda", on_delete=models.SET_NULL, null=True, blank=True, related_name="reservas",
        verbose_name="tienda de retiro",
    )
    # MR-129: cuándo se envió el recordatorio de vencimiento (para no repetirlo)
    recordatorio_enviado = models.DateTimeField("recordatorio enviado", null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "reserva"
        verbose_name_plural = "reservas"
        ordering = ("-creada",)
        permissions = [
            ("gestionar_reservas", "Puede marcar reservas como retiradas, canceladas o vencidas"),
        ]

    def __str__(self):
        return f"{self.codigo} · {self.correo}"

    def save(self, *args, **kwargs):
        if not self.vence:
            self.vence = (self.creada or timezone.now()) + PLAZO_RETIRO
        super().save(*args, **kwargs)

    @classmethod
    def vencer_pendientes(cls):
        """MR-121: marca como vencidas las reservas pendientes cuyo plazo de 24 h ya pasó.
        Devuelve cuántas cambió. Se llama al abrir el panel o las reservas del cliente,
        y desde el comando `python manage.py vencer_reservas`."""
        ahora = timezone.now()
        ids = list(cls.objects.filter(estado=cls.Estado.PENDIENTE, vence__lt=ahora).values_list("id", flat=True))
        if not ids:
            return 0
        cambiadas = cls.objects.filter(id__in=ids, estado=cls.Estado.PENDIENTE).update(
            estado=cls.Estado.VENCIDA, actualizada=ahora
        )
        # MR-124: deja constancia en el historial de cada reserva vencida
        HistorialReserva.objects.bulk_create([
            HistorialReserva(reserva_id=i, estado_anterior=cls.Estado.PENDIENTE, estado_nuevo=cls.Estado.VENCIDA,
                             origen=HistorialReserva.Origen.SISTEMA, fecha=ahora,
                             nota="Plazo de 24 horas cumplido sin retiro.")
            for i in ids
        ])
        # MR-129: avisa a cada cliente que su reserva venció
        from carrito.notificaciones import avisar_cambio_estado
        for reserva in cls.objects.filter(id__in=ids).select_related("tienda"):
            avisar_cambio_estado(reserva, cls.Estado.VENCIDA, HistorialReserva.Origen.SISTEMA)
        return cambiadas

    @classmethod
    def enviar_recordatorios(cls):
        """MR-129: avisa por correo a los clientes cuya reserva pendiente vence dentro de
        RECORDATORIO_HORAS_ANTES horas. Cada reserva recibe el recordatorio una sola vez."""
        from carrito.notificaciones import avisar_recordatorio
        ahora = timezone.now()
        limite = ahora + timedelta(hours=settings.RECORDATORIO_HORAS_ANTES)
        enviados = 0
        for reserva in cls.objects.filter(estado=cls.Estado.PENDIENTE, recordatorio_enviado__isnull=True,
                                          vence__gt=ahora, vence__lte=limite).select_related("tienda"):
            # Se marca antes de enviar para que dos procesos no manden el mismo aviso
            if cls.objects.filter(pk=reserva.pk, recordatorio_enviado__isnull=True).update(recordatorio_enviado=ahora):
                if avisar_recordatorio(reserva):
                    enviados += 1
                else:
                    cls.objects.filter(pk=reserva.pk).update(recordatorio_enviado=None)  # se reintenta luego
        return enviados

    def cambiar_estado(self, nuevo, *, usuario=None, origen, nota=""):
        """MR-124: cambia el estado y registra quién lo hizo, cuándo y desde dónde.

        MR-127: al pasar a «retirada» registra la venta y descuenta el stock (o lanza
        StockInsuficiente sin cambiar nada). MR-129: después de guardar avisa al cliente por correo.
        """
        with transaction.atomic():
            anterior = self.estado
            if nuevo == self.Estado.RETIRADA:
                self._registrar_venta(usuario)
            self.estado = nuevo
            campos = ["estado", "actualizada"]
            if origen == HistorialReserva.Origen.PERSONAL:
                self.gestionada_por = usuario
                campos.append("gestionada_por")
            self.save(update_fields=campos)
            historial = HistorialReserva.objects.create(
                reserva=self, estado_anterior=anterior, estado_nuevo=nuevo, usuario=usuario, origen=origen, nota=nota
            )
            # El correo sale cuando la transacción ya terminó, para no bloquear la base de datos
            from carrito.notificaciones import avisar_cambio_estado
            transaction.on_commit(lambda: avisar_cambio_estado(self, nuevo, origen, nota))
        return historial

    def _registrar_venta(self, usuario):
        """MR-127: crea la venta de la reserva retirada. Cada línea descuenta su stock
        (VentaProducto.save) y la venta guarda el total acordado con el cliente."""
        from productos.models import Productos
        from venta.models import Vendedor, Venta, VentaProducto

        if usuario is None:
            raise ValueError("Para registrar la venta se necesita el usuario que entrega la reserva.")
        if Venta.objects.filter(reserva=self).exists():
            return Venta.objects.get(reserva=self)  # ya registrada: no se descuenta dos veces

        detalles = [d for d in self.detalles.all() if d.producto_id]
        stock = {p.id: p for p in Productos.objects.select_for_update().filter(id__in=[d.producto_id for d in detalles])}
        faltantes = [
            f"«{d.nombre}» (se necesitan {d.cantidad}, hay {stock[d.producto_id].cantidad})"
            for d in detalles if stock[d.producto_id].cantidad < d.cantidad
        ]
        if faltantes:
            raise StockInsuficiente("No hay stock suficiente para entregar: " + "; ".join(faltantes) + ".")

        vendedor, _ = Vendedor.objects.get_or_create(usuario=usuario, defaults={"celular": ""})
        venta = Venta.objects.create(vendedor=vendedor, reserva=self)
        for d in detalles:
            VentaProducto(venta=venta, producto=stock[d.producto_id], cantidad=d.cantidad).save()
        # Se cobra el precio reservado (el que vio el cliente), no el del día del retiro
        Venta.objects.filter(pk=venta.pk).update(precio_total=sum(d.subtotal for d in detalles))
        return venta

    @property
    def puede_cancelar_cliente(self):
        """MR-121: el cliente solo puede cancelar una reserva pendiente y dentro de plazo."""
        return self.estado == self.Estado.PENDIENTE and not self.esta_vencida

    @property
    def esta_vencida(self):
        """Pendiente y con el plazo de 24 h cumplido (aún no marcada como vencida)."""
        return self.estado == self.Estado.PENDIENTE and timezone.now() > self.vence

    @property
    def cantidad_items(self):
        return sum(d.cantidad for d in self.detalles.all())


class DetalleReserva(models.Model):
    """Un producto dentro de una reserva. Guarda nombre y precio del momento de la reserva."""

    reserva = models.ForeignKey(Reserva, on_delete=models.CASCADE, related_name="detalles")
    producto = models.ForeignKey("productos.Productos", on_delete=models.SET_NULL, null=True, blank=True)
    nombre = models.CharField(max_length=50)
    precio = models.PositiveIntegerField()
    cantidad = models.PositiveIntegerField()

    class Meta:
        verbose_name = "producto reservado"
        verbose_name_plural = "productos reservados"

    def __str__(self):
        return f"{self.cantidad} x {self.nombre}"

    @property
    def subtotal(self):
        return self.precio * self.cantidad


class HistorialReserva(models.Model):
    """MR-124: cada cambio de estado de una reserva, con quién lo hizo y cuándo."""

    class Origen(models.TextChoices):
        CLIENTE = "cliente", "Cliente"
        PERSONAL = "personal", "Personal de la tienda"
        SISTEMA = "sistema", "Automático"

    reserva = models.ForeignKey(Reserva, on_delete=models.CASCADE, related_name="historial")
    estado_anterior = models.CharField(max_length=10, choices=Reserva.Estado.choices, blank=True)
    estado_nuevo = models.CharField(max_length=10, choices=Reserva.Estado.choices)
    usuario = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    origen = models.CharField(max_length=10, choices=Origen.choices)
    nota = models.CharField(max_length=200, blank=True)
    fecha = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        verbose_name = "cambio de estado"
        verbose_name_plural = "historial de estados"
        ordering = ("fecha", "id")

    def __str__(self):
        return f"{self.reserva.codigo}: {self.estado_anterior or '—'} → {self.estado_nuevo}"

    @property
    def descripcion(self):
        if not self.estado_anterior:
            return "Reserva creada"
        return f"{self.get_estado_anterior_display()} → {self.get_estado_nuevo_display()}"


def unidades_apartadas(producto_ids, excluir_reserva=None):
    """MR-126: unidades de cada producto apartadas en reservas pendientes y dentro de plazo.
    Devuelve {producto_id: unidades}."""
    qs = DetalleReserva.objects.filter(
        producto_id__in=producto_ids, reserva__estado=Reserva.Estado.PENDIENTE, reserva__vence__gte=timezone.now()
    )
    if excluir_reserva is not None:
        qs = qs.exclude(reserva=excluir_reserva)
    return dict(qs.values("producto_id").annotate(total=Sum("cantidad")).values_list("producto_id", "total"))
