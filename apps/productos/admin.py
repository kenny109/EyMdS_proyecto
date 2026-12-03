from django.contrib import admin
from rangefilter.filters import NumericRangeFilterBuilder, DateRangeFilterBuilder

from . import models

admin.site.site_title = "Productos"

@admin.register(models.Categoria)
class CategoriaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "descripcion",)
    list_filter = ("nombre",)
    search_fields = ("nombre", "descripcion",)


@admin.register(models.Productos)
class ProductosAdmin(admin.ModelAdmin):
    list_display = ("nombre", "categoria", "precio", "cantidad", "umbral_minimo", "fecha_ingreso", "imagen",)
    list_display_links = ("nombre",)
    list_filter = (
        "categoria",
        ("precio", NumericRangeFilterBuilder()),
        "cantidad",
        ("fecha_ingreso", DateRangeFilterBuilder()),
    )
    search_fields = ("nombre", "categoria__nombre",)
    ordering = ("nombre", "categoria", "fecha_ingreso")


@admin.register(models.Resena)
class ResenaAdmin(admin.ModelAdmin):
    """MR-133: moderación de reseñas. Solo las aprobadas se ven en la tienda."""
    list_display = ("producto", "calificacion", "comentario_corto", "usuario", "estado", "creada", "revisada_por")
    list_filter = ("estado", "calificacion", ("creada", DateRangeFilterBuilder()))
    search_fields = ("producto__nombre", "usuario__username", "comentario")
    readonly_fields = ("producto", "usuario", "calificacion", "comentario", "creada", "revisada_por")
    fields = ("producto", "usuario", "calificacion", "comentario", "creada", "estado", "revisada_por")
    actions = ["aprobar", "rechazar"]

    def has_add_permission(self, request):
        return False

    @admin.display(description="comentario")
    def comentario_corto(self, obj):
        return (obj.comentario[:60] + "…") if len(obj.comentario) > 60 else obj.comentario

    def save_model(self, request, obj, form, change):
        obj.revisada_por = request.user
        super().save_model(request, obj, form, change)

    def _marcar(self, request, queryset, estado, texto):
        n = queryset.update(estado=estado, revisada_por=request.user)
        self.message_user(request, f"{n} reseña(s) {texto}.")

    @admin.action(description="Aprobar y publicar las reseñas seleccionadas")
    def aprobar(self, request, queryset):
        self._marcar(request, queryset, models.Resena.Estado.APROBADA, "publicada(s)")

    @admin.action(description="Rechazar las reseñas seleccionadas")
    def rechazar(self, request, queryset):
        self._marcar(request, queryset, models.Resena.Estado.RECHAZADA, "rechazada(s)")
