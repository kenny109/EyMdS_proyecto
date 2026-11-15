from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from usuarios.models import Cliente


class RegistroClienteTest(TestCase):
    """MR-115: creación de cuentas de cliente."""

    datos = {
        "username": "maria.perez", "first_name": "María", "last_name": "Pérez",
        "email": "maria@correo.com", "telefono": "+56911112222",
        "password1": "Reserva-2026!", "password2": "Reserva-2026!",
    }

    def test_registro_crea_usuario_y_cliente_e_inicia_sesion(self):
        respuesta = self.client.post(reverse("usuarios:registro"), self.datos)
        self.assertRedirects(respuesta, reverse("productos:index"))
        user = User.objects.get(username="maria.perez")
        self.assertFalse(user.is_staff)
        self.assertEqual(user.cliente.telefono, "+56911112222")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_correo_duplicado_es_rechazado(self):
        User.objects.create_user("otro", email="maria@correo.com", password="x-Clave-123")
        respuesta = self.client.post(reverse("usuarios:registro"), self.datos)
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("email", respuesta.context["form"].errors)
        self.assertFalse(Cliente.objects.exists())

    def test_registro_respeta_next(self):
        datos = dict(self.datos, next=reverse("carrito:index"))
        respuesta = self.client.post(reverse("usuarios:registro"), datos)
        self.assertRedirects(respuesta, reverse("carrito:index"))

    def test_cliente_no_accede_a_la_gestion(self):
        self.client.post(reverse("usuarios:registro"), self.datos)
        self.assertEqual(self.client.get(reverse("productos:productos_create")).status_code, 403)
        self.assertEqual(self.client.get(reverse("usuarios:home")).status_code, 403)

    def test_mi_cuenta_requiere_sesion_y_actualiza_datos(self):
        self.assertEqual(self.client.get(reverse("usuarios:mi_cuenta")).status_code, 302)
        self.client.post(reverse("usuarios:registro"), self.datos)
        respuesta = self.client.post(reverse("usuarios:mi_cuenta"), {
            "first_name": "María José", "last_name": "Pérez", "email": "mj@correo.com", "telefono": "+56933334444",
        })
        self.assertRedirects(respuesta, reverse("usuarios:mi_cuenta"))
        user = User.objects.get(username="maria.perez")
        self.assertEqual((user.first_name, user.email, user.cliente.telefono), ("María José", "mj@correo.com", "+56933334444"))


# --------------------------------------------------------------------------- #
#  MR-123: favoritos del cliente
# --------------------------------------------------------------------------- #
from productos.models import Categoria, Productos
from usuarios.models import Favorito


class FavoritosTest(TestCase):
    def setUp(self):
        cat = Categoria.objects.create(nombre="Lácteos", descripcion="Leche")
        self.leche = Productos.objects.create(nombre="Leche", precio=1100, cantidad=4, categoria=cat, umbral_minimo=1)
        self.queso = Productos.objects.create(nombre="Queso", precio=3500, cantidad=4, categoria=cat, umbral_minimo=1)
        self.ana = User.objects.create_user("ana", password="Clave-segura-1")
        self.beto = User.objects.create_user("beto", password="Clave-segura-2")

    def _alternar(self, producto, **extra):
        return self.client.post(reverse("usuarios:alternar_favorito", args=[producto.id]), extra)

    def test_agregar_y_quitar_favorito(self):
        self.client.login(username="ana", password="Clave-segura-1")
        self._alternar(self.leche)
        self.assertTrue(Favorito.objects.filter(usuario=self.ana, producto=self.leche).exists())
        self._alternar(self.leche)
        self.assertFalse(Favorito.objects.filter(usuario=self.ana, producto=self.leche).exists())

    def test_vuelve_a_la_pagina_de_origen(self):
        self.client.login(username="ana", password="Clave-segura-1")
        respuesta = self._alternar(self.leche, next="/productos/?orden=nuevos")
        self.assertRedirects(respuesta, "/productos/?orden=nuevos", fetch_redirect_response=False)
        respuesta = self._alternar(self.leche, next="https://sitio-malicioso.com/")
        self.assertRedirects(respuesta, reverse("usuarios:mis_favoritos"), fetch_redirect_response=False)

    def test_requiere_sesion_y_post(self):
        respuesta = self._alternar(self.leche)
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn(reverse("Home:login"), respuesta["Location"])
        self.client.login(username="ana", password="Clave-segura-1")
        self.assertEqual(self.client.get(reverse("usuarios:alternar_favorito", args=[self.leche.id])).status_code, 405)
        self.assertEqual(Favorito.objects.count(), 0)

    def test_cada_usuario_ve_solo_sus_favoritos(self):
        Favorito.objects.create(usuario=self.ana, producto=self.leche)
        Favorito.objects.create(usuario=self.beto, producto=self.queso)
        self.client.login(username="ana", password="Clave-segura-1")
        respuesta = self.client.get(reverse("usuarios:mis_favoritos"))
        self.assertEqual([p.nombre for p in respuesta.context["productos"]], ["Leche"])

    def test_catalogo_marca_los_favoritos(self):
        Favorito.objects.create(usuario=self.ana, producto=self.leche)
        self.client.login(username="ana", password="Clave-segura-1")
        respuesta = self.client.get(reverse("productos:index"))
        self.assertContains(respuesta, 'aria-label="Quitar Leche de favoritos"')
        self.assertContains(respuesta, 'aria-label="Guardar Queso en favoritos"')
