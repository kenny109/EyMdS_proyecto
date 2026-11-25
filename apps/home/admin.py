from django.contrib import admin

from .forms import AdminLoginBloqueoForm
from .models import IntentoFallido, Tienda

# MR-130: el login de /admin/ usa la misma protección que el del sitio
admin.site.login_form = AdminLoginBloqueoForm


@admin.register(Tienda)
class TiendaAdmin(admin.ModelAdmin):
    """MR-117: las tiendas se administran sin tocar el código."""
    list_display = ("nombre", "ciudad", "direccion", "telefono", "activa", "orden")
    list_editable = ("activa", "orden")
    list_filter = ("activa", "ciudad")
    search_fields = ("nombre", "ciudad", "direccion")
    fieldsets = (
        (None, {"fields": ("nombre", "ciudad", "direccion", "descripcion", "telefono", "activa", "orden")}),
        ("Horario", {"fields": ("horario_semana", "horario_sabado", "horario_domingo")}),
        ("Ubicación en el mapa (MR-118)", {"fields": ("latitud", "longitud"),
                                           "description": "Coordenadas en grados decimales (clic derecho en Google Maps → copiar)."}),
        ("Imagen", {"fields": ("foto", "foto_estatica")}),
    )


@admin.register(IntentoFallido)
class IntentoFallidoAdmin(admin.ModelAdmin):
    """MR-130: registro de intentos fallidos. Borrar los de un usuario lo desbloquea."""
    list_display = ("usuario", "ip", "fecha")
    list_filter = ("fecha",)
    search_fields = ("usuario", "ip")
    readonly_fields = ("usuario", "ip", "fecha")
    actions = ["desbloquear"]

    def has_add_permission(self, request):
        return False

    @admin.action(description="Desbloquear (borrar los intentos seleccionados)")
    def desbloquear(self, request, queryset):
        n = queryset.count()
        queryset.delete()
        self.message_user(request, f"Se borraron {n} intento(s); esos usuarios ya pueden volver a ingresar.")
