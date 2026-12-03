from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from productos.models import Categoria, Productos


class BaseProductosTest(TestCase):
    def setUp(self):
        self.bebidas = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos y aguas")
        self.lacteos = Categoria.objects.create(nombre="Lacteos", descripcion="Leche y queso")
        self.cola = Productos.objects.create(
            nombre="Coca Cola", precio=2990, cantidad=20, categoria=self.bebidas, umbral_minimo=5
        )
        self.sprite = Productos.objects.create(
            nombre="Sprite", precio=2790, cantidad=2, categoria=self.bebidas, umbral_minimo=4
        )
        self.queso = Productos.objects.create(
            nombre="Queso", precio=2990, cantidad=0, categoria=self.lacteos, umbral_minimo=3
        )
        self.staff = User.objects.create_user("staff", password="clave-segura-123", is_staff=True)
        self.cliente = User.objects.create_user("cliente", password="clave-segura-123")


class PermisosCrudTest(BaseProductosTest):
    """MR-110: las vistas de escritura solo las puede usar el personal."""

    def test_anonimo_no_puede_eliminar_y_es_redirigido_al_login(self):
        url = reverse("productos:productos_delete", args=[self.cola.id])
        respuesta = self.client.post(url)
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn(reverse("Home:login"), respuesta["Location"])
        self.assertTrue(Productos.objects.filter(id=self.cola.id).exists())

    def test_usuario_sin_staff_recibe_403(self):
        self.client.login(username="cliente", password="clave-segura-123")
        for nombre in ("productos_update", "productos_delete"):
            respuesta = self.client.get(reverse(f"productos:{nombre}", args=[self.cola.id]))
            self.assertEqual(respuesta.status_code, 403, nombre)
        self.assertEqual(self.client.get(reverse("productos:categoria_create")).status_code, 403)

    def test_staff_puede_eliminar(self):
        self.client.login(username="staff", password="clave-segura-123")
        respuesta = self.client.post(reverse("productos:productos_delete", args=[self.cola.id]))
        self.assertRedirects(respuesta, reverse("productos:productos_list"))
        self.assertFalse(Productos.objects.filter(id=self.cola.id).exists())

    def test_botones_de_edicion_ocultos_para_publico(self):
        respuesta = self.client.get(reverse("productos:productos_list"))
        self.assertEqual(respuesta.status_code, 200)
        self.assertNotContains(respuesta, reverse("productos:productos_delete", args=[self.cola.id]))

    def test_portal_usuarios_restringido(self):
        self.assertEqual(self.client.get(reverse("usuarios:buscar_usuarios")).status_code, 302)
        self.client.login(username="cliente", password="clave-segura-123")
        self.assertEqual(self.client.get(reverse("usuarios:buscar_usuarios")).status_code, 403)


class CatalogoPublicoTest(BaseProductosTest):
    """MR-114: catálogo con búsqueda, filtro por categoría, stock y detalle público."""

    def test_filtro_por_categoria(self):
        respuesta = self.client.get(reverse("productos:index"), {"categoria": self.lacteos.id})
        self.assertEqual(list(respuesta.context["productos"]), [self.queso])

    def test_busqueda_por_nombre(self):
        respuesta = self.client.get(reverse("productos:index"), {"q": "sprite"})
        self.assertEqual(list(respuesta.context["productos"]), [self.sprite])

    def test_indicadores_de_stock(self):
        respuesta = self.client.get(reverse("productos:index"))
        self.assertContains(respuesta, "Agotado")
        self.assertContains(respuesta, "¡Últimas 2!")
        # el producto agotado no ofrece el enlace para agregar
        self.assertNotContains(respuesta, reverse("carrito:agregar_producto", args=[self.queso.id]))

    def test_paginacion(self):
        for i in range(15):
            Productos.objects.create(nombre=f"Agua {i}", precio=500, cantidad=10, categoria=self.bebidas)
        primera = self.client.get(reverse("productos:index"))
        self.assertEqual(len(primera.context["productos"]), 12)
        segunda = self.client.get(reverse("productos:index"), {"page": 2})
        self.assertEqual(len(segunda.context["productos"]), 6)

    def test_detalle_publico(self):
        respuesta = self.client.get(reverse("productos:producto_publico", args=[self.cola.id]))
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "Coca Cola")
        self.assertIn(self.sprite, respuesta.context["relacionados"])

    def test_detalle_inexistente_da_404(self):
        self.assertEqual(self.client.get(reverse("productos:producto_publico", args=[999])).status_code, 404)

    def test_ruta_antigua_de_busqueda_redirige(self):
        respuesta = self.client.post(reverse("productos:buscar_productos"), {"termino_busqueda": "cola"})
        self.assertRedirects(respuesta, reverse("productos:index") + "?q=cola")


# --------------------------------------------------------------------------- #
#  MR-122: ordenar el catálogo y mostrar solo productos con stock
# --------------------------------------------------------------------------- #
from datetime import date

from carrito.models import DetalleReserva, Reserva


class CatalogoOrdenStockTest(TestCase):
    def setUp(self):
        cat = Categoria.objects.create(nombre="Snacks", descripcion="Para picar")
        self.cara = Productos.objects.create(nombre="Almendras", precio=3000, cantidad=5, categoria=cat,
                                             umbral_minimo=1, fecha_ingreso=date(2026, 1, 1))
        self.barata = Productos.objects.create(nombre="Chicle", precio=200, cantidad=5, categoria=cat,
                                               umbral_minimo=1, fecha_ingreso=date(2026, 3, 1))
        self.agotada = Productos.objects.create(nombre="Barra", precio=900, cantidad=0, categoria=cat,
                                                umbral_minimo=1, fecha_ingreso=date(2026, 2, 1))
        self.apartada = Productos.objects.create(nombre="Maní", precio=700, cantidad=1, categoria=cat,
                                                 umbral_minimo=1, fecha_ingreso=date(2025, 12, 1))
        reserva = Reserva.objects.create(correo="x@x.cl")
        DetalleReserva.objects.create(reserva=reserva, producto=self.apartada, nombre="Maní", precio=700, cantidad=1)

    def _nombres(self, **params):
        respuesta = self.client.get(reverse("productos:index"), params)
        return [p.nombre for p in respuesta.context["productos"]]

    def test_orden_por_defecto_es_nombre(self):
        self.assertEqual(self._nombres(), ["Almendras", "Barra", "Chicle", "Maní"])

    def test_orden_por_precio_ascendente_y_descendente(self):
        self.assertEqual(self._nombres(orden="precio_asc"), ["Chicle", "Maní", "Barra", "Almendras"])
        self.assertEqual(self._nombres(orden="precio_desc"), ["Almendras", "Barra", "Maní", "Chicle"])

    def test_orden_mas_nuevos(self):
        self.assertEqual(self._nombres(orden="nuevos")[0], "Chicle")

    def test_orden_invalido_vuelve_al_orden_por_nombre(self):
        self.assertEqual(self._nombres(orden="' OR 1=1"), ["Almendras", "Barra", "Chicle", "Maní"])

    def test_solo_con_stock_oculta_agotados_y_totalmente_reservados(self):
        self.assertEqual(self._nombres(stock="1"), ["Almendras", "Chicle"])

    def test_chips_de_categoria_conservan_orden_y_filtro(self):
        respuesta = self.client.get(reverse("productos:index"), {"orden": "precio_asc", "stock": "1"})
        self.assertContains(respuesta, "orden=precio_asc&amp;stock=1")


# --------------------------------------------------------------------------- #
#  MR-133: reseñas de productos
# --------------------------------------------------------------------------- #
from carrito.models import DetalleReserva, Reserva
from productos.models import Resena
from usuarios.models import Cliente


class ResenasTest(TestCase):
    def setUp(self):
        cat = Categoria.objects.create(nombre="Lácteos", descripcion="Leche")
        self.leche = Productos.objects.create(nombre="Leche", precio=1100, cantidad=9, categoria=cat, umbral_minimo=1)
        self.queso = Productos.objects.create(nombre="Queso", precio=3500, cantidad=9, categoria=cat, umbral_minimo=1)
        self.ana = User.objects.create_user("ana", password="Clave-segura-1", first_name="Ana", last_name="Rojas")
        cliente = Cliente.objects.create(usuario=self.ana)
        r = Reserva.objects.create(cliente=cliente, correo="ana@c.cl")
        DetalleReserva.objects.create(reserva=r, producto=self.leche, nombre="Leche", precio=1100, cantidad=1)
        Reserva.objects.filter(pk=r.pk).update(estado="retirada")
        self.url = reverse("productos:producto_publico", args=[self.leche.id])

    def _opinar(self, calificacion=5, comentario="Muy buena"):
        return self.client.post(self.url, {"calificacion": calificacion, "comentario": comentario})

    def test_quien_retiro_puede_opinar_y_queda_pendiente(self):
        self.client.login(username="ana", password="Clave-segura-1")
        self.assertIsNotNone(self.client.get(self.url).context["form_resena"])
        self._opinar(4, "Fresca")
        r = Resena.objects.get()
        self.assertEqual((r.calificacion, r.estado, r.usuario), (4, "pendiente", self.ana))
        self.assertEqual(list(self.client.get(self.url).context["resenas"]), [])  # aún no publicada

    def test_sin_compra_retirada_no_se_puede_opinar(self):
        User.objects.create_user("beto", password="Clave-segura-2")
        self.client.login(username="beto", password="Clave-segura-2")
        self.assertIsNone(self.client.get(self.url).context["form_resena"])
        self._opinar()
        self.client.login(username="ana", password="Clave-segura-1")
        self.client.post(reverse("productos:producto_publico", args=[self.queso.id]), {"calificacion": 5})
        self.assertFalse(Resena.objects.exists())

    def test_calificacion_fuera_de_rango_no_se_acepta(self):
        self.client.login(username="ana", password="Clave-segura-1")
        self._opinar(9)
        self.assertFalse(Resena.objects.exists())

    def test_al_editar_vuelve_a_revision_y_no_se_duplica(self):
        Resena.objects.create(producto=self.leche, usuario=self.ana, calificacion=3, estado="aprobada")
        self.client.login(username="ana", password="Clave-segura-1")
        self._opinar(5, "Mejor de lo que pensé")
        r = Resena.objects.get()
        self.assertEqual((r.calificacion, r.estado), (5, "pendiente"))

    def test_solo_las_aprobadas_se_publican_y_cuentan(self):
        otro = User.objects.create_user("cami", password="x", first_name="Camila", last_name="Díaz")
        Resena.objects.create(producto=self.leche, usuario=self.ana, calificacion=4, comentario="Rica", estado="aprobada")
        Resena.objects.create(producto=self.leche, usuario=otro, calificacion=2, comentario="Spam", estado="rechazada")
        respuesta = self.client.get(self.url)
        self.assertContains(respuesta, "Rica")
        self.assertContains(respuesta, "Ana R.")        # nombre público sin apellido completo
        self.assertNotContains(respuesta, "Spam")
        p = respuesta.context["producto"]
        self.assertEqual((p.resenas_total, p.resenas_promedio), (1, 4.0))
        catalogo = self.client.get(reverse("productos:index"))
        self.assertContains(catalogo, "Calificación 4,0 de 5")

    def test_orden_mejor_valorados(self):
        Resena.objects.create(producto=self.queso, usuario=self.ana, calificacion=5, estado="aprobada")
        Resena.objects.create(producto=self.leche, usuario=self.ana, calificacion=3, estado="aprobada")
        Productos.objects.create(nombre="Agua", precio=500, cantidad=3, categoria=self.leche.categoria, umbral_minimo=1)
        nombres = [p.nombre for p in self.client.get(reverse("productos:index"), {"orden": "valorados"}).context["productos"]]
        self.assertEqual(nombres, ["Queso", "Leche", "Agua"])

    def test_moderacion_desde_el_admin(self):
        r = Resena.objects.create(producto=self.leche, usuario=self.ana, calificacion=5)
        jefe = User.objects.create_superuser("jefe", "j@j.cl", "Clave-segura-3")
        self.client.login(username="jefe", password="Clave-segura-3")
        self.client.post(reverse("admin:productos_resena_changelist"), {"action": "aprobar", "_selected_action": [r.pk]})
        r.refresh_from_db()
        self.assertEqual((r.estado, r.revisada_por), ("aprobada", jefe))
