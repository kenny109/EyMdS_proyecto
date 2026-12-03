"""MR-134: comprobante de la reserva en PDF con código QR.

- El cliente lo descarga desde la confirmación, «Mis reservas» o el enlace del correo
  (también va adjunto al correo). El enlace lleva una firma, así que no se puede adivinar
  el comprobante de otra persona cambiando el código.
- El QR contiene la dirección de la reserva en el panel del personal: el vendedor lo escanea
  con el celular en la tienda y llega directo a la reserva para marcarla como retirada
  (necesita haber iniciado sesión con una cuenta del personal).
"""
from io import BytesIO

from django.core import signing
from django.urls import reverse
from django.utils import timezone
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

SAL = "comprobante-reserva"
TINTA = colors.HexColor("#1F2937")
AMARILLO = colors.HexColor("#FBBF24")
GRIS = colors.HexColor("#6B7280")


def token_de(reserva):
    return signing.dumps(reserva.codigo, salt=SAL)


def codigo_desde(token):
    """Devuelve el código de la reserva o lanza signing.BadSignature."""
    return signing.loads(token, salt=SAL)


def url_comprobante(reserva, request=None):
    ruta = reverse("carrito:comprobante", args=[token_de(reserva)])
    return request.build_absolute_uri(ruta) if request is not None else ruta


def url_qr(reserva, request):
    return request.build_absolute_uri(reverse("carrito:detalle_reserva", args=[reserva.codigo]))


def _pesos(valor):
    return "$" + f"{valor:,}".replace(",", ".")


def _qr(c, texto, x, y, lado):
    widget = QrCodeWidget(texto, barLevel="M")
    x0, y0, x1, y1 = widget.getBounds()
    dibujo = Drawing(lado, lado, transform=[lado / (x1 - x0), 0, 0, lado / (y1 - y0), 0, 0])
    dibujo.add(widget)
    renderPDF.draw(dibujo, c, x, y)


def generar_pdf(reserva, texto_qr):
    buffer = BytesIO()
    ancho, alto = A4
    c = canvas.Canvas(buffer, pagesize=A4)
    c.setTitle(f"Reserva {reserva.codigo} · Almacén Los Tíos")
    c.setAuthor("Almacén Los Tíos")

    # Encabezado
    c.setFillColor(TINTA)
    c.rect(0, alto - 32 * mm, ancho, 32 * mm, stroke=0, fill=1)
    c.setFillColor(AMARILLO)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(18 * mm, alto - 18 * mm, "Almacén Los Tíos")
    c.setFillColor(colors.white)
    c.setFont("Helvetica", 10)
    c.drawString(18 * mm, alto - 25 * mm, "Comprobante de reserva · presenta este documento al retirar")

    # Código y QR
    y = alto - 50 * mm
    c.setFillColor(GRIS)
    c.setFont("Helvetica", 10)
    c.drawString(18 * mm, y, "CÓDIGO DE RESERVA")
    c.setFillColor(TINTA)
    c.setFont("Courier-Bold", 30)
    c.drawString(18 * mm, y - 12 * mm, reserva.codigo)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(18 * mm, y - 21 * mm, f"Estado: {reserva.get_estado_display()}")
    _qr(c, texto_qr, ancho - 62 * mm, y - 32 * mm, 44 * mm)
    c.setFont("Helvetica", 7.5)
    c.setFillColor(GRIS)
    c.drawCentredString(ancho - 40 * mm, y - 36 * mm, "Para uso del personal de la tienda")

    # Datos
    y -= 48 * mm
    vence = timezone.localtime(reserva.vence).strftime("%d/%m/%Y a las %H:%M")
    filas = [
        ("Fecha de la reserva", timezone.localtime(reserva.creada).strftime("%d/%m/%Y %H:%M")),
        ("Retira y paga antes del", vence),
        ("Correo de contacto", reserva.correo),
    ]
    if reserva.cliente:
        filas.append(("Cliente", str(reserva.cliente)))
    t = reserva.tienda
    if t:
        filas += [("Tienda de retiro", t.nombre), ("Dirección", f"{t.direccion}, {t.ciudad}"),
                  ("Horario", f"L-V {t.horario_semana} · Sáb {t.horario_sabado} · Dom {t.horario_domingo}")]
    for etiqueta, valor in filas:
        c.setFillColor(GRIS); c.setFont("Helvetica", 9.5)
        c.drawString(18 * mm, y, etiqueta)
        c.setFillColor(TINTA); c.setFont("Helvetica-Bold", 10)
        c.drawString(62 * mm, y, valor[:80])
        y -= 6.5 * mm

    # Tabla de productos
    y -= 4 * mm
    c.setFillColor(colors.HexColor("#F3F4F6"))
    c.rect(18 * mm, y - 2.5 * mm, ancho - 36 * mm, 8 * mm, stroke=0, fill=1)
    c.setFillColor(TINTA); c.setFont("Helvetica-Bold", 9.5)
    c.drawString(21 * mm, y, "Producto")
    c.drawRightString(125 * mm, y, "Cantidad")
    c.drawRightString(155 * mm, y, "Precio")
    c.drawRightString(ancho - 21 * mm, y, "Subtotal")
    y -= 8 * mm
    c.setFont("Helvetica", 10)
    for d in reserva.detalles.all():
        if y < 45 * mm:
            c.showPage(); y = alto - 25 * mm; c.setFont("Helvetica", 10); c.setFillColor(TINTA)
        c.drawString(21 * mm, y, d.nombre[:55])
        c.drawRightString(125 * mm, y, str(d.cantidad))
        c.drawRightString(155 * mm, y, _pesos(d.precio))
        c.drawRightString(ancho - 21 * mm, y, _pesos(d.subtotal))
        c.setStrokeColor(colors.HexColor("#E5E7EB")); c.line(18 * mm, y - 2.5 * mm, ancho - 18 * mm, y - 2.5 * mm)
        y -= 7.5 * mm
    y -= 2 * mm
    c.setFont("Helvetica-Bold", 13)
    c.drawString(21 * mm, y, "Total a pagar en tienda")
    c.drawRightString(ancho - 21 * mm, y, _pesos(reserva.total))

    # Pie
    c.setFillColor(GRIS); c.setFont("Helvetica", 8.5)
    c.drawString(18 * mm, 22 * mm, "El pago se realiza en la tienda al retirar. Pasado el plazo, la reserva vence y los productos se liberan.")
    c.drawString(18 * mm, 17 * mm, "Dudas: minimarket.lostios@gmail.com · WhatsApp +56 9 9490 1217")
    c.drawRightString(ancho - 18 * mm, 17 * mm, f"Emitido el {timezone.localtime():%d/%m/%Y %H:%M}")
    c.save()
    return buffer.getvalue()
