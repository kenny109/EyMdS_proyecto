from django.test import TestCase, RequestFactory
from django.contrib.sessions.middleware import SessionMiddleware

from productos.models import Productos, Categoria
from carrito.cart import Carrito



def _tienda_id():
    """MR-128: la reserva necesita tienda de retiro (las crea la migración home.0002)."""
    from home.models import Tienda
    return Tienda.objects.filter(activa=True).values_list("id", flat=True).first()

class CarritoTestCase(TestCase):
    def setUp(self):
        # Creamos una request "falsa" con sesión, porque Carrito la necesita
        self.factory = RequestFactory()

        self.request = self.factory.get("/")
        SessionMiddleware(lambda r: None).process_request(self.request)
        self.request.session.save()

        # Categoria es obligatoria en el modelo Productos (ForeignKey)
        self.categoria = Categoria.objects.create(
            nombre="Test", descripcion="Categoria de prueba"
        )

        self.producto = Productos.objects.create(
            nombre="Producto test",
            precio=1000,
            cantidad=5,
            categoria=self.categoria,
            umbral_minimo=1,
        )

    def test_agregar_producto_nuevo(self):
        carrito = Carrito(self.request)
        carrito.agregar_prod(self.producto)
        item = carrito.carrito[str(self.producto.id)]
        self.assertEqual(item["cantidad"], 1)
        self.assertEqual(item["precio"], self.producto.precio)

    def test_agregar_producto_respeta_stock_maximo(self):
        carrito = Carrito(self.request)
        # cantidad en stock es 5, agregamos 5 veces
        for _ in range(5):
            carrito.agregar_prod(self.producto)
        item = carrito.carrito[str(self.producto.id)]
        self.assertEqual(item["cantidad"], 5)
        # el sexto intento no debe superar el stock
        resultado = carrito.agregar_prod(self.producto)
        self.assertEqual(resultado, "No hay mas stock de este producto.")
        self.assertEqual(carrito.carrito[str(self.producto.id)]["cantidad"], 5)

    def test_restar_elimina_cuando_llega_a_cero(self):
        carrito = Carrito(self.request)
        carrito.agregar_prod(self.producto)
        carrito.restar(self.producto)
        self.assertNotIn(str(self.producto.id), carrito.carrito)

    def test_eliminar_producto(self):
        carrito = Carrito(self.request)
        carrito.agregar_prod(self.producto)
        carrito.eliminar(self.producto)
        self.assertNotIn(str(self.producto.id), carrito.carrito)

    def test_limpiar_carrito(self):
        carrito = Carrito(self.request)
        carrito.agregar_prod(self.producto)
        carrito.limpiar()
        self.assertEqual(carrito.carrito, {})
    def test_no_agrega_producto_sin_stock(self):
        # MR-112: antes un producto con stock 0 se agregaba igual con cantidad 1
        agotado = Productos.objects.create(
            nombre="Agotado", precio=500, cantidad=0, categoria=self.categoria, umbral_minimo=1
        )
        carrito = Carrito(self.request)
        resultado = carrito.agregar_prod(agotado)
        self.assertEqual(resultado, "No hay mas stock de este producto.")
        self.assertNotIn(str(agotado.id), carrito.carrito)


# --------------------------------------------------------------------------- #
#  MR-112: reserva con verificación real de reCAPTCHA y manejo de errores
# --------------------------------------------------------------------------- #
from unittest.mock import MagicMock, patch

from django.core import mail
from django.test import override_settings
from django.urls import reverse


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class ReservaCarritoTest(TestCase):
    def setUp(self):
        categoria = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.producto = Productos.objects.create(
            nombre="Jugo", precio=990, cantidad=3, categoria=categoria, umbral_minimo=1
        )
        self.client.get(reverse("carrito:agregar_producto", args=[self.producto.id]))

    def _google(self, success):
        respuesta = MagicMock()
        respuesta.json.return_value = {"success": success}
        return patch("carrito.views.requests.post", return_value=respuesta)

    def _reservar(self, correo="cliente@correo.com", token="token"):
        return self.client.post(
            reverse("carrito:enviar_correo"), {"correo": correo, "g-recaptcha-response": token, "tienda": _tienda_id()}
        )

    def test_token_falso_es_rechazado(self):
        with self._google(False):
            respuesta = self._reservar()
        self.assertRedirects(respuesta, reverse("carrito:index"))
        self.assertEqual(len(mail.outbox), 0)
        self.assertTrue(self.client.session["carrito"])  # el carrito se conserva

    def test_sin_token_es_rechazado_sin_consultar_a_google(self):
        with self._google(True) as google:
            self._reservar(token="")
        google.assert_not_called()
        self.assertEqual(len(mail.outbox), 0)

    def test_correo_invalido_es_rechazado(self):
        with self._google(True):
            self._reservar(correo="no-es-un-correo")
        self.assertEqual(len(mail.outbox), 0)

    def test_reserva_valida_envia_dos_correos_desde_la_tienda(self):
        with self._google(True):
            respuesta = self._reservar()
        self.assertEqual(respuesta.status_code, 200)
        self.assertTemplateUsed(respuesta, "carrito/confirmacion.html")
        self.assertEqual(len(mail.outbox), 2)
        cliente, tienda = mail.outbox
        self.assertEqual(cliente.from_email, "tienda@lostios.cl")
        self.assertEqual(cliente.to, ["cliente@correo.com"])
        self.assertEqual(tienda.to, ["reservas@lostios.cl"])
        self.assertEqual(tienda.reply_to, ["cliente@correo.com"])
        self.assertFalse(self.client.session["carrito"])  # se vacía tras reservar

    def test_stock_cambiado_bloquea_la_reserva(self):
        self.producto.cantidad = 0
        self.producto.save()
        with self._google(True):
            respuesta = self._reservar()
        self.assertRedirects(respuesta, reverse("carrito:index"))
        self.assertEqual(len(mail.outbox), 0)

    def test_get_no_permitido(self):
        self.assertEqual(self.client.get(reverse("carrito:enviar_correo")).status_code, 405)

    def test_producto_inexistente_da_404(self):
        self.assertEqual(self.client.get(reverse("carrito:agregar_producto", args=[999])).status_code, 404)

    def test_sin_stock_redirige_con_mensaje(self):
        for _ in range(5):
            respuesta = self.client.get(reverse("carrito:agregar_producto", args=[self.producto.id]), follow=True)
        mensajes = [str(m) for m in respuesta.context["messages"]]
        self.assertTrue(any("No hay más stock" in m for m in mensajes))
        self.assertEqual(self.client.session["carrito"][str(self.producto.id)]["cantidad"], 3)

    def test_next_externo_es_ignorado(self):
        respuesta = self.client.get(
            reverse("carrito:agregar_producto", args=[self.producto.id]), {"next": "https://evil.com"}
        )
        self.assertRedirects(respuesta, reverse("productos:index"))

    @override_settings(DEBUG=True)
    def test_falla_smtp_conserva_carrito_y_explica_en_debug(self):
        import smtplib
        with self._google(True), patch(
            "carrito.views.EmailMessage.send",
            side_effect=smtplib.SMTPAuthenticationError(535, b"Username and Password not accepted"),
        ):
            respuesta = self._reservar()
        self.assertRedirects(respuesta, reverse("carrito:index"), fetch_redirect_response=False)
        self.assertTrue(self.client.session["carrito"])
        mensajes = [str(m) for m in respuesta.wsgi_request._messages]
        self.assertTrue(any("credenciales de correo rechazadas" in m for m in mensajes))


# --------------------------------------------------------------------------- #
#  MR-116: registro de reservas y permisos
# --------------------------------------------------------------------------- #
from django.contrib.auth.models import Group, Permission, User

from carrito.models import Reserva
from usuarios.models import Cliente


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class RegistroReservasTest(TestCase):
    def setUp(self):
        categoria = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.jugo = Productos.objects.create(nombre="Jugo", precio=990, cantidad=10, categoria=categoria, umbral_minimo=1)
        self.agua = Productos.objects.create(nombre="Agua", precio=500, cantidad=10, categoria=categoria, umbral_minimo=1)
        self.user = User.objects.create_user("cliente1", email="c1@correo.com", password="Clave-segura-1")
        self.cliente = Cliente.objects.create(usuario=self.user)

    def _google_ok(self):
        respuesta = MagicMock()
        respuesta.json.return_value = {"success": True}
        return patch("carrito.views.requests.post", return_value=respuesta)

    def _reservar(self, correo="c1@correo.com"):
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        self.client.get(reverse("carrito:agregar_producto", args=[self.agua.id]))
        with self._google_ok():
            return self.client.post(reverse("carrito:enviar_correo"), {"correo": correo, "g-recaptcha-response": "t", "tienda": _tienda_id()})

    def test_reserva_queda_registrada_con_detalle_y_codigo(self):
        respuesta = self._reservar()
        reserva = Reserva.objects.get()
        self.assertEqual(reserva.total, 990 * 2 + 500)
        self.assertEqual(reserva.estado, Reserva.Estado.PENDIENTE)
        self.assertEqual(sorted((d.nombre, d.cantidad) for d in reserva.detalles.all()), [("Agua", 1), ("Jugo", 2)])
        self.assertRegex(reserva.codigo, r"^LT-[A-Z2-9]{6}$")
        self.assertEqual((reserva.vence - reserva.creada).total_seconds(), 24 * 3600)
        self.assertContains(respuesta, reserva.codigo)
        self.assertIn(reserva.codigo, mail.outbox[0].body)
        self.assertIsNone(reserva.cliente)  # sin sesión iniciada

    def test_reserva_de_cliente_con_sesion_queda_vinculada(self):
        self.client.login(username="cliente1", password="Clave-segura-1")
        self._reservar()
        self.assertEqual(Reserva.objects.get().cliente, self.cliente)
        respuesta = self.client.get(reverse("usuarios:mis_reservas"))
        self.assertContains(respuesta, Reserva.objects.get().codigo)

    def test_si_falla_el_correo_no_se_guarda_la_reserva(self):
        import smtplib
        with patch("carrito.views.EmailMessage.send", side_effect=smtplib.SMTPException("caído")):
            self._reservar()
        self.assertFalse(Reserva.objects.exists())
        self.assertTrue(self.client.session["carrito"])

    def test_cliente_no_ve_reservas_ajenas(self):
        otro = Cliente.objects.create(usuario=User.objects.create_user("otro", password="Clave-segura-2"))
        ajena = Reserva.objects.create(cliente=otro, correo="otro@correo.com", total=100)
        self.client.login(username="cliente1", password="Clave-segura-1")
        self.assertEqual(self.client.get(reverse("usuarios:mi_reserva", args=[ajena.codigo])).status_code, 404)
        self.assertEqual(self.client.get(reverse("carrito:panel_reservas")).status_code, 403)

    def test_panel_requiere_permiso(self):
        staff = User.objects.create_user("staff", password="Clave-segura-3", is_staff=True)
        self.client.login(username="staff", password="Clave-segura-3")
        self.assertEqual(self.client.get(reverse("carrito:panel_reservas")).status_code, 403)
        staff.groups.add(Group.objects.get(name="Vendedores"))
        self.assertEqual(self.client.get(reverse("carrito:panel_reservas")).status_code, 200)

    def test_vendedor_marca_retirada_y_queda_registrado(self):
        reserva = Reserva.objects.create(correo="x@correo.com", total=100)
        vendedor = User.objects.create_user("vendedor", password="Clave-segura-4", is_staff=True)
        vendedor.groups.add(Group.objects.get(name="Vendedores"))
        self.client.login(username="vendedor", password="Clave-segura-4")
        self.client.post(reverse("carrito:cambiar_estado_reserva", args=[reserva.codigo]), {"estado": "retirada"})
        reserva.refresh_from_db()
        self.assertEqual((reserva.estado, reserva.gestionada_por), (Reserva.Estado.RETIRADA, vendedor))
        # una reserva retirada ya no puede cancelarse
        self.client.post(reverse("carrito:cambiar_estado_reserva", args=[reserva.codigo]), {"estado": "cancelada"})
        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.RETIRADA)

    def test_solo_lectura_no_puede_cambiar_estado(self):
        reserva = Reserva.objects.create(correo="x@correo.com", total=100)
        lector = User.objects.create_user("lector", password="Clave-segura-5", is_staff=True)
        lector.user_permissions.add(Permission.objects.get(codename="view_reserva"))
        self.client.login(username="lector", password="Clave-segura-5")
        self.assertEqual(self.client.get(reverse("carrito:panel_reservas")).status_code, 200)
        r = self.client.post(reverse("carrito:cambiar_estado_reserva", args=[reserva.codigo]), {"estado": "retirada"})
        self.assertEqual(r.status_code, 403)
        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.PENDIENTE)

    def test_correos_se_envian_fuera_de_la_transaccion(self):
        # Regresión "database is locked": la base no debe quedar bloqueada mientras responde el servidor de correo.
        # TestCase envuelve cada prueba en sus propias transacciones; se compara contra esa profundidad base.
        from django.core.mail import EmailMessage
        from django.db import connection
        base = len(connection.atomic_blocks)
        profundidades = []
        original = EmailMessage.send

        def registrar(mensaje, *args, **kwargs):
            profundidades.append(len(connection.atomic_blocks))
            return original(mensaje, *args, **kwargs)

        with patch("carrito.views.EmailMessage.send", registrar):
            self._reservar()
        self.assertTrue(Reserva.objects.exists())
        self.assertEqual(profundidades, [base, base])


# --------------------------------------------------------------------------- #
#  MR-121: vencimiento automático y cancelación por el cliente
# --------------------------------------------------------------------------- #
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.utils import timezone


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class VencimientoYCancelacionTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("cli", password="Clave-segura-9")
        self.cliente = Cliente.objects.create(usuario=self.user)
        self.vieja = Reserva.objects.create(cliente=self.cliente, correo="c@c.cl", creada=timezone.now() - timedelta(hours=25))
        self.nueva = Reserva.objects.create(cliente=self.cliente, correo="c@c.cl")

    def test_comando_vence_solo_las_pendientes_fuera_de_plazo(self):
        salida = StringIO()
        call_command("vencer_reservas", stdout=salida)
        self.assertIn("1 reserva(s)", salida.getvalue())
        self.vieja.refresh_from_db(); self.nueva.refresh_from_db()
        self.assertEqual((self.vieja.estado, self.nueva.estado), (Reserva.Estado.VENCIDA, Reserva.Estado.PENDIENTE))

    def test_abrir_mis_reservas_vence_automaticamente(self):
        self.client.login(username="cli", password="Clave-segura-9")
        self.client.get(reverse("usuarios:mis_reservas"))
        self.vieja.refresh_from_db()
        self.assertEqual(self.vieja.estado, Reserva.Estado.VENCIDA)

    def test_cliente_cancela_su_reserva_y_avisa_a_la_tienda(self):
        self.client.login(username="cli", password="Clave-segura-9")
        self.client.post(reverse("usuarios:cancelar_mi_reserva", args=[self.nueva.codigo]))
        self.nueva.refresh_from_db()
        self.assertEqual(self.nueva.estado, Reserva.Estado.CANCELADA)
        self.assertEqual(mail.outbox[-1].to, ["reservas@lostios.cl"])

    def test_no_cancela_reservas_vencidas_ni_ajenas_ni_por_get(self):
        otro = User.objects.create_user("otro", password="Clave-segura-8")
        self.client.login(username="otro", password="Clave-segura-8")
        self.assertEqual(self.client.post(reverse("usuarios:cancelar_mi_reserva", args=[self.nueva.codigo])).status_code, 404)
        self.client.login(username="cli", password="Clave-segura-9")
        self.assertEqual(self.client.get(reverse("usuarios:cancelar_mi_reserva", args=[self.nueva.codigo])).status_code, 405)
        self.client.post(reverse("usuarios:cancelar_mi_reserva", args=[self.vieja.codigo]))
        self.vieja.refresh_from_db()
        self.assertNotEqual(self.vieja.estado, Reserva.Estado.CANCELADA)


# --------------------------------------------------------------------------- #
#  MR-124: historial de estados · MR-125: reportes · MR-126: stock disponible
# --------------------------------------------------------------------------- #
import csv

from carrito.models import DetalleReserva, HistorialReserva


def _personal(username="vendedor"):
    user = User.objects.create_user(username, password="Clave-segura-7")
    user.user_permissions.add(*Permission.objects.filter(
        content_type__app_label="carrito", codename__in=["view_reserva", "gestionar_reservas"]))
    return user


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class HistorialReservaTest(TestCase):
    def setUp(self):
        cat = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.jugo = Productos.objects.create(nombre="Jugo", precio=990, cantidad=10, categoria=cat, umbral_minimo=1)
        self.user = User.objects.create_user("cli", email="c@c.cl", password="Clave-segura-9")
        self.cliente = Cliente.objects.create(usuario=self.user)
        self.vendedor = _personal()

    def _reservar_como_cliente(self):
        self.client.login(username="cli", password="Clave-segura-9")
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        respuesta = MagicMock(); respuesta.json.return_value = {"success": True}
        with patch("carrito.views.requests.post", return_value=respuesta):
            self.client.post(reverse("carrito:enviar_correo"), {"correo": "c@c.cl", "g-recaptcha-response": "t", "tienda": _tienda_id()})
        return Reserva.objects.get()

    def test_la_reserva_nace_con_su_primer_registro(self):
        reserva = self._reservar_como_cliente()
        (h,) = reserva.historial.all()
        self.assertEqual((h.estado_anterior, h.estado_nuevo, h.origen, h.usuario), ("", "pendiente", "cliente", self.user))
        self.assertEqual(h.descripcion, "Reserva creada")

    def test_cambio_del_personal_guarda_usuario_y_nota(self):
        reserva = self._reservar_como_cliente()
        self.client.login(username="vendedor", password="Clave-segura-7")
        self.client.post(reverse("carrito:cambiar_estado_reserva", args=[reserva.codigo]),
                         {"estado": "retirada", "nota": "Pagó en efectivo"})
        ultimo = reserva.historial.last()
        self.assertEqual((ultimo.estado_anterior, ultimo.estado_nuevo), ("pendiente", "retirada"))
        self.assertEqual((ultimo.usuario, ultimo.origen, ultimo.nota), (self.vendedor, "personal", "Pagó en efectivo"))
        detalle = self.client.get(reverse("carrito:detalle_reserva", args=[reserva.codigo]))
        self.assertContains(detalle, "Pagó en efectivo")
        self.assertContains(detalle, "vendedor")

    def test_cancelacion_del_cliente_y_vencimiento_automatico_quedan_registrados(self):
        reserva = self._reservar_como_cliente()
        self.client.post(reverse("usuarios:cancelar_mi_reserva", args=[reserva.codigo]))
        self.assertEqual(reserva.historial.last().origen, "cliente")
        vieja = Reserva.objects.create(correo="v@v.cl", creada=timezone.now() - timedelta(hours=30))
        Reserva.vencer_pendientes()
        h = vieja.historial.get()
        self.assertEqual((h.estado_nuevo, h.origen), ("vencida", "sistema"))

    def test_el_cliente_no_ve_el_usuario_del_personal(self):
        reserva = self._reservar_como_cliente()
        reserva.cambiar_estado("retirada", usuario=self.vendedor, origen=HistorialReserva.Origen.PERSONAL)
        respuesta = self.client.get(reverse("usuarios:mi_reserva", args=[reserva.codigo]))
        self.assertContains(respuesta, "Personal de la tienda")
        self.assertNotContains(respuesta, "vendedor")


class ReportesReservasTest(TestCase):
    def setUp(self):
        self.vendedor = _personal()
        ahora = timezone.now()
        datos = [("retirada", 5000, 1), ("retirada", 3000, 2), ("vencida", 2000, 3), ("cancelada", 1000, 4),
                 ("pendiente", 4000, 0), ("retirada", 9999, 60)]  # la última queda fuera del periodo de 30 días
        for estado, total, dias in datos:
            r = Reserva.objects.create(correo="c@c.cl", total=total, creada=ahora - timedelta(days=dias, minutes=1))
            Reserva.objects.filter(pk=r.pk).update(estado=estado)
            DetalleReserva.objects.create(reserva=r, nombre="Pan" if total != 1000 else "Leche", precio=total, cantidad=2)
        self.client.login(username="vendedor", password="Clave-segura-7")

    def test_requiere_permiso_de_reservas(self):
        self.client.logout()
        User.objects.create_user("cliente", password="Clave-segura-1")
        self.client.login(username="cliente", password="Clave-segura-1")
        self.assertEqual(self.client.get(reverse("carrito:reportes")).status_code, 403)

    def test_indicadores_del_periodo(self):
        ctx = self.client.get(reverse("carrito:reportes")).context
        self.assertEqual(ctx["total"], 5)
        self.assertEqual(ctx["monto_reservado"], 15000)
        self.assertEqual(ctx["monto_retirado"], 8000)
        self.assertEqual(ctx["tasa_retiro"], 50)  # 2 retiradas de 4 cerradas
        self.assertEqual(list(ctx["top"])[0]["nombre"], "Pan")
        self.assertEqual(list(ctx["top"])[0]["unidades"], 8)

    def test_rango_de_fechas_personalizado(self):
        hoy = timezone.localdate()
        ctx = self.client.get(reverse("carrito:reportes"), {
            "desde": (hoy - timedelta(days=90)).isoformat(), "hasta": hoy.isoformat()}).context
        self.assertEqual(ctx["total"], 6)
        ctx = self.client.get(reverse("carrito:reportes"), {"desde": "fecha-mala"}).context
        self.assertEqual(ctx["total"], 5)  # una fecha inválida vuelve a los últimos 30 días

    def test_descarga_csv_para_excel(self):
        respuesta = self.client.get(reverse("carrito:reportes"), {"formato": "csv"})
        self.assertEqual(respuesta["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment;", respuesta["Content-Disposition"])
        texto = respuesta.content.decode("utf-8")
        self.assertTrue(texto.startswith("﻿"))
        filas = list(csv.reader(texto.lstrip("﻿").splitlines(), delimiter=";"))
        self.assertEqual(filas[0][0], "Código")
        self.assertEqual(len(filas), 1 + 5)


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class StockDisponibleReservaTest(TestCase):
    """MR-126: lo apartado en reservas pendientes no se puede volver a reservar."""

    def setUp(self):
        cat = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.jugo = Productos.objects.create(nombre="Jugo", precio=990, cantidad=1, categoria=cat, umbral_minimo=1)

    def _google_ok(self):
        respuesta = MagicMock(); respuesta.json.return_value = {"success": True}
        return patch("carrito.views.requests.post", return_value=respuesta)

    def _enviar(self, client, correo):
        with self._google_ok():
            return client.post(reverse("carrito:enviar_correo"), {"correo": correo, "g-recaptcha-response": "t", "tienda": _tienda_id()})

    def test_la_ultima_unidad_no_se_reserva_dos_veces(self):
        otro = self.client_class()
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        otro.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))   # ambos la tienen en el carrito
        self.assertEqual(self._enviar(self.client, "a@a.cl").status_code, 200)
        respuesta = self._enviar(otro, "b@b.cl")
        self.assertRedirects(respuesta, reverse("carrito:index"))
        self.assertEqual(Reserva.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 2)  # solo los correos de la primera reserva

    def test_no_se_puede_agregar_lo_que_ya_esta_apartado(self):
        r = Reserva.objects.create(correo="a@a.cl")
        DetalleReserva.objects.create(reserva=r, producto=self.jugo, nombre="Jugo", precio=990, cantidad=1)
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        self.assertFalse(self.client.session.get("carrito"))
        self.assertEqual(Productos.objects.con_disponible().get().stock_disponible, 0)

    def test_cancelar_o_vencer_libera_el_stock(self):
        r = Reserva.objects.create(correo="a@a.cl")
        DetalleReserva.objects.create(reserva=r, producto=self.jugo, nombre="Jugo", precio=990, cantidad=1)
        self.assertEqual(self.jugo.disponible, 0)
        r.cambiar_estado("cancelada", origen=HistorialReserva.Origen.CLIENTE)
        self.assertEqual(Productos.objects.get().disponible, 1)

    def test_usa_el_precio_vigente_si_cambio_despues_de_agregar(self):
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        Productos.objects.filter(pk=self.jugo.pk).update(precio=1200)
        respuesta = self._enviar(self.client, "a@a.cl")
        self.assertRedirects(respuesta, reverse("carrito:index"))
        self.assertEqual(Reserva.objects.count(), 0)
        self.assertEqual(self.client.session["carrito"][str(self.jugo.id)]["precio"], 1200)
        self._enviar(self.client, "a@a.cl")  # al reenviar, ya con el precio nuevo, se reserva
        self.assertEqual(Reserva.objects.get().total, 1200)


# --------------------------------------------------------------------------- #
#  MR-127: venta al retirar · MR-128: tienda de retiro · MR-129: avisos al cliente
# --------------------------------------------------------------------------- #
from home.models import Tienda
from venta.models import Venta, Vendedor


def _reserva(producto, cantidad=2, correo="cli@correo.cl", horas=0, tienda=None):
    r = Reserva.objects.create(correo=correo, creada=timezone.now() - timedelta(hours=horas),
                               tienda=tienda or Tienda.objects.first())
    DetalleReserva.objects.create(reserva=r, producto=producto, nombre=producto.nombre,
                                  precio=producto.precio, cantidad=cantidad)
    Reserva.objects.filter(pk=r.pk).update(total=producto.precio * cantidad)
    r.refresh_from_db()
    HistorialReserva.objects.create(reserva=r, estado_nuevo="pendiente", origen="cliente")
    return r


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class VentaAlRetirarTest(TestCase):
    """MR-127: marcar «retirada» registra la venta y descuenta el stock."""

    def setUp(self):
        cat = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.jugo = Productos.objects.create(nombre="Jugo", precio=990, cantidad=10, categoria=cat, umbral_minimo=1)
        self.vendedor = _personal()
        self.client.login(username="vendedor", password="Clave-segura-7")

    def _retirar(self, reserva):
        return self.client.post(reverse("carrito:cambiar_estado_reserva", args=[reserva.codigo]), {"estado": "retirada"})

    def test_retirar_crea_la_venta_y_descuenta_stock(self):
        r = _reserva(self.jugo, 3)
        self._retirar(r)
        r.refresh_from_db()
        self.assertEqual(r.estado, "retirada")
        venta = Venta.objects.get(reserva=r)
        self.assertEqual(venta.vendedor.usuario, self.vendedor)
        self.assertEqual(venta.precio_total, 2970)
        self.assertEqual([(vp.producto, vp.cantidad) for vp in venta.ventaproducto_set.all()], [(self.jugo, 3)])
        self.assertEqual(Productos.objects.get().cantidad, 7)

    def test_cobra_el_precio_reservado_aunque_haya_cambiado(self):
        r = _reserva(self.jugo, 2)
        Productos.objects.filter(pk=self.jugo.pk).update(precio=1500)
        self._retirar(r)
        self.assertEqual(Venta.objects.get(reserva=r).precio_total, 1980)

    def test_sin_stock_fisico_no_se_entrega_ni_cambia_nada(self):
        r = _reserva(self.jugo, 4)
        Productos.objects.filter(pk=self.jugo.pk).update(cantidad=2)
        respuesta = self.client.post(reverse("carrito:cambiar_estado_reserva", args=[r.codigo]),
                                     {"estado": "retirada"}, follow=True)
        self.assertContains(respuesta, "No hay stock suficiente")
        r.refresh_from_db()
        self.assertEqual(r.estado, "pendiente")
        self.assertFalse(Venta.objects.exists())
        self.assertEqual(Productos.objects.get().cantidad, 2)
        self.assertEqual(r.historial.count(), 1)

    def test_retiro_tardio_desde_vencida_tambien_registra_venta(self):
        r = _reserva(self.jugo, 1)
        Reserva.objects.filter(pk=r.pk).update(estado="vencida")
        self._retirar(r)
        self.assertTrue(Venta.objects.filter(reserva=r).exists())
        self.assertEqual(Productos.objects.get().cantidad, 9)

    def test_accion_del_admin_tambien_registra_venta(self):
        admin_user = User.objects.create_superuser("jefe", "j@j.cl", "Clave-segura-8")
        self.client.login(username="jefe", password="Clave-segura-8")
        r = _reserva(self.jugo, 2)
        self.client.post(reverse("admin:carrito_reserva_changelist"),
                         {"action": "marcar_retirada", "_selected_action": [r.pk]})
        self.assertEqual(Venta.objects.get(reserva=r).vendedor, Vendedor.objects.get(usuario=admin_user))
        self.assertEqual(Productos.objects.get().cantidad, 8)

    def test_el_stock_disponible_no_cambia_al_retirar(self):
        r = _reserva(self.jugo, 3)
        self.assertEqual(Productos.objects.get().disponible, 7)  # 3 apartadas
        self._retirar(r)
        self.assertEqual(Productos.objects.get().disponible, 7)  # ahora vendidas


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class TiendaDeRetiroTest(TestCase):
    """MR-128: la reserva indica en qué tienda se retira."""

    def setUp(self):
        cat = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.jugo = Productos.objects.create(nombre="Jugo", precio=990, cantidad=10, categoria=cat, umbral_minimo=1)
        self.santiago, self.pmontt = list(Tienda.objects.order_by("orden", "nombre"))[:2]

    def _enviar(self, **datos):
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        r = MagicMock(); r.json.return_value = {"success": True}
        with patch("carrito.views.requests.post", return_value=r):
            return self.client.post(reverse("carrito:enviar_correo"),
                                    {"correo": "a@a.cl", "g-recaptcha-response": "t", **datos})

    def test_la_reserva_guarda_la_tienda_y_la_informa(self):
        respuesta = self._enviar(tienda=self.pmontt.id)
        self.assertEqual(Reserva.objects.get().tienda, self.pmontt)
        self.assertContains(respuesta, self.pmontt.nombre)
        self.assertIn(self.pmontt.direccion, mail.outbox[0].body)
        self.assertIn(self.pmontt.nombre, mail.outbox[1].subject)

    def test_sin_tienda_o_tienda_inactiva_no_se_reserva(self):
        respuesta = self._enviar()
        self.assertRedirects(respuesta, reverse("carrito:index"))
        Tienda.objects.filter(pk=self.pmontt.pk).update(activa=False)
        self._enviar(tienda=self.pmontt.id)
        self._enviar(tienda="abc")
        self.assertFalse(Reserva.objects.exists())

    def test_el_carrito_sugiere_la_tienda_de_la_ultima_reserva(self):
        user = User.objects.create_user("cli", password="Clave-segura-9")
        cliente = Cliente.objects.create(usuario=user)
        Reserva.objects.create(cliente=cliente, correo="c@c.cl", tienda=self.pmontt)
        self.client.login(username="cli", password="Clave-segura-9")
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        self.assertEqual(self.client.get(reverse("carrito:index")).context["tienda_sugerida"], self.pmontt.id)

    def test_panel_y_reportes_filtran_por_tienda(self):
        _reserva(self.jugo, 1, tienda=self.santiago)
        _reserva(self.jugo, 1, tienda=self.pmontt)
        _reserva(self.jugo, 1, tienda=self.pmontt)
        _personal()
        self.client.login(username="vendedor", password="Clave-segura-7")
        panel = self.client.get(reverse("carrito:panel_reservas"), {"tienda": self.pmontt.id})
        self.assertEqual(len(panel.context["reservas"]), 2)
        self.assertEqual(panel.context["conteo"]["pendiente"], 2)
        reporte = self.client.get(reverse("carrito:reportes"), {"tienda": self.santiago.id})
        self.assertEqual(reporte.context["total"], 1)
        csv_txt = self.client.get(reverse("carrito:reportes"), {"formato": "csv"}).content.decode("utf-8")
        self.assertIn("Tienda", csv_txt.splitlines()[0])
        self.assertIn(self.pmontt.nombre, csv_txt)


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl",
                   RECORDATORIO_HORAS_ANTES=4)
class AvisosAlClienteTest(TestCase):
    """MR-129: el cliente se entera por correo de lo que pasa con su reserva."""

    def setUp(self):
        cat = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.jugo = Productos.objects.create(nombre="Jugo", precio=990, cantidad=10, categoria=cat, umbral_minimo=1)
        self.vendedor = _personal()

    def _cambiar(self, reserva, estado, origen="personal", nota=""):
        with self.captureOnCommitCallbacks(execute=True):
            reserva.cambiar_estado(estado, usuario=self.vendedor, origen=origen, nota=nota)

    def test_cancelacion_de_la_tienda_avisa_con_la_nota(self):
        r = _reserva(self.jugo)
        self._cambiar(r, "cancelada", nota="Producto dañado en bodega")
        (correo,) = mail.outbox
        self.assertEqual(correo.to, ["cli@correo.cl"])
        self.assertIn("cancelada", correo.subject)
        self.assertIn("Producto dañado en bodega", correo.body)

    def test_retiro_envia_agradecimiento_con_resumen(self):
        r = _reserva(self.jugo, 2)
        self._cambiar(r, "retirada")
        self.assertIn("Gracias", mail.outbox[-1].subject)
        self.assertIn("2 x Jugo", mail.outbox[-1].body)

    def test_si_cancela_el_propio_cliente_no_se_le_escribe(self):
        r = _reserva(self.jugo)
        self._cambiar(r, "cancelada", origen="cliente")
        self.assertEqual(mail.outbox, [])

    def test_vencimiento_automatico_avisa_al_cliente(self):
        _reserva(self.jugo, horas=30)
        Reserva.vencer_pendientes()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("venció", mail.outbox[0].subject)

    def test_recordatorio_una_sola_vez_y_solo_si_vence_pronto(self):
        pronto = _reserva(self.jugo, horas=21)        # vence en ~3 h
        _reserva(self.jugo, horas=2, correo="otro@c.cl")  # vence en ~22 h
        self.assertEqual(Reserva.enviar_recordatorios(), 1)
        self.assertEqual(Reserva.enviar_recordatorios(), 0)
        self.assertEqual(mail.outbox[0].to, ["cli@correo.cl"])
        self.assertIn(pronto.codigo, mail.outbox[0].body)
        self.assertIn(pronto.tienda.nombre, mail.outbox[0].body)

    def test_comando_vence_y_recuerda(self):
        _reserva(self.jugo, horas=30)
        _reserva(self.jugo, horas=21, correo="otro@c.cl")
        salida = StringIO()
        call_command("vencer_reservas", stdout=salida)
        self.assertIn("1 reserva(s) marcada(s) como vencida(s). 1 recordatorio(s) enviado(s).", salida.getvalue())

    def test_si_falla_el_correo_el_cambio_se_mantiene(self):
        r = _reserva(self.jugo)
        with patch("carrito.notificaciones.EmailMessage.send", side_effect=OSError("sin red")):
            self._cambiar(r, "cancelada")
        r.refresh_from_db()
        self.assertEqual(r.estado, "cancelada")


# --------------------------------------------------------------------------- #
#  MR-134: comprobante PDF con QR
# --------------------------------------------------------------------------- #
from carrito.comprobante import codigo_desde, token_de, url_qr


@override_settings(DEFAULT_FROM_EMAIL="tienda@lostios.cl", STORE_EMAIL="reservas@lostios.cl")
class ComprobanteTest(TestCase):
    def setUp(self):
        cat = Categoria.objects.create(nombre="Bebidas", descripcion="Jugos")
        self.jugo = Productos.objects.create(nombre="Jugo", precio=990, cantidad=10, categoria=cat, umbral_minimo=1)

    def test_descarga_pdf_con_enlace_firmado(self):
        r = _reserva(self.jugo, 2)
        respuesta = self.client.get(reverse("carrito:comprobante", args=[token_de(r)]))
        self.assertEqual(respuesta["Content-Type"], "application/pdf")
        self.assertTrue(respuesta.content.startswith(b"%PDF"))
        self.assertIn(f"Reserva_{r.codigo}.pdf", respuesta["Content-Disposition"])

    def test_no_se_puede_adivinar_el_comprobante_de_otro(self):
        r = _reserva(self.jugo)
        token = token_de(r)
        falso = token[:-3] + ("xyz" if not token.endswith("xyz") else "abc")  # firma alterada
        self.assertEqual(self.client.get(reverse("carrito:comprobante", args=[falso])).status_code, 404)
        self.assertEqual(self.client.get(reverse("carrito:comprobante", args=[r.codigo])).status_code, 404)
        self.assertEqual(codigo_desde(token_de(r)), r.codigo)

    def test_el_qr_lleva_a_la_reserva_en_el_panel(self):
        r = _reserva(self.jugo)
        from django.test import RequestFactory
        self.assertEqual(url_qr(r, RequestFactory().get("/")), f"http://testserver/carrito/reservas/{r.codigo}/")

    def test_va_adjunto_al_correo_y_enlazado_en_la_confirmacion(self):
        self.client.get(reverse("carrito:agregar_producto", args=[self.jugo.id]))
        ok = MagicMock(); ok.json.return_value = {"success": True}
        with patch("carrito.views.requests.post", return_value=ok):
            respuesta = self.client.post(reverse("carrito:enviar_correo"),
                                         {"correo": "a@a.cl", "g-recaptcha-response": "t", "tienda": _tienda_id()})
        r = Reserva.objects.get()
        self.assertContains(respuesta, "Descargar comprobante (PDF)")
        correo = mail.outbox[0]
        (nombre, contenido, tipo), = correo.attachments
        self.assertEqual((nombre, tipo), (f"Reserva_{r.codigo}.pdf", "application/pdf"))
        self.assertTrue(contenido.startswith(b"%PDF"))
        self.assertIn("/carrito/comprobante/", correo.body)

    def test_el_cliente_lo_ve_en_su_reserva(self):
        user = User.objects.create_user("cli", password="Clave-segura-9")
        cliente = Cliente.objects.create(usuario=user)
        r = _reserva(self.jugo)
        Reserva.objects.filter(pk=r.pk).update(cliente=cliente)
        self.client.login(username="cli", password="Clave-segura-9")
        self.assertContains(self.client.get(reverse("usuarios:mi_reserva", args=[r.codigo])), token_de(r))
