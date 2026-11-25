from django.apps import AppConfig


class HomeConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'home'

    def ready(self):
        from . import seguridad  # noqa: F401  (MR-130: conecta las señales de inicio de sesión)
