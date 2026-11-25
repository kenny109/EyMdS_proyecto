from django.contrib import admin, messages

from .models import DetalleReserva, HistorialReserva, Reserva, StockInsuficiente


class DetalleReservaInline(admin.TabularInline):
    model = DetalleReserva
    extra = 0
    can_delete = False
    readonly_fields = ("producto", "nombre", "precio", "cantidad", "subtotal")

    def has_add_permission(self, request, obj=None):
        return False


class HistorialReservaInline(admin.TabularInline):
    """MR-124: historial de cambios de estado, solo lectura."""
    model = HistorialReserva
    extra = 0
    can_delete = False
    fields = ("fecha", "descripcion", "origen", "usuario", "nota")
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Reserva)
class ReservaAdmin(admin.ModelAdmin):
    """MR-116: registro de reservas en el panel de administración."""
    list_display = ("codigo", "correo", "cliente", "tienda", "total", "estado", "creada", "vence", "gestionada_por")
    list_filter = ("estado", "tienda", "creada")
    search_fields = ("codigo", "correo", "cliente__usuario__username", "cliente__usuario__email")
    readonly_fields = ("codigo", "cliente", "correo", "tienda", "total", "creada", "vence", "actualizada", "gestionada_por",
                       "recordatorio_enviado")
    inlines = [DetalleReservaInline, HistorialReservaInline]
    actions = ["marcar_retirada", "marcar_cancelada", "marcar_vencidas"]
    date_hierarchy = "creada"

    def has_add_permission(self, request):
        return False  # las reservas solo nacen desde el carrito

    def _cambiar(self, request, queryset, estado, permitidos):
        if not request.user.has_perm("carrito.gestionar_reservas"):
            self.message_user(request, "No tienes permiso para gestionar reservas.", messages.ERROR)
            return
        n = 0
        for reserva in queryset.filter(estado__in=permitidos):
            try:
                reserva.cambiar_estado(estado, usuario=request.user, origen=HistorialReserva.Origen.PERSONAL,
                                       nota="Desde el panel de administración.")  # MR-124
                n += 1
            except StockInsuficiente as error:  # MR-127
                self.message_user(request, f"{reserva.codigo}: {error}", messages.ERROR)
        self.message_user(request, f"{n} reserva(s) actualizada(s).", messages.SUCCESS)

    @admin.action(description="Marcar como retirada")
    def marcar_retirada(self, request, queryset):
        self._cambiar(request, queryset, Reserva.Estado.RETIRADA, [Reserva.Estado.PENDIENTE, Reserva.Estado.VENCIDA])

    @admin.action(description="Cancelar reserva")
    def marcar_cancelada(self, request, queryset):
        self._cambiar(request, queryset, Reserva.Estado.CANCELADA, [Reserva.Estado.PENDIENTE, Reserva.Estado.VENCIDA])

    @admin.action(description="Marcar como vencidas las pendientes con más de 24 h")
    def marcar_vencidas(self, request, queryset):
        vencidas = [r.pk for r in queryset.filter(estado=Reserva.Estado.PENDIENTE) if r.esta_vencida]
        self._cambiar(request, queryset.filter(pk__in=vencidas), Reserva.Estado.VENCIDA, [Reserva.Estado.PENDIENTE])
