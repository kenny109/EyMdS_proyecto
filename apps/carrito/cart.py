class Carrito:
    def __init__(self, request):
        self.request = request
        self.session = request.session
        carrito = self.session.get("carrito")
        if not carrito:
            self.session["carrito"] = {}
            self.carrito = self.session["carrito"]
        else:
            self.carrito = carrito
    
    def agregar_prod(self, Productos):
        id = str(Productos.id)
        if id not in self.carrito:
            # MR-112: no se agrega un producto sin stock.
            # MR-126: se compara con el stock disponible (descontando lo apartado en otras reservas).
            if Productos.disponible < 1:
                return "No hay mas stock de este producto."
            self.carrito[id] = {
                "producto_id": Productos.id,
                "nombre": Productos.nombre,
                "acumulado": Productos.precio,
                "precio": Productos.precio,
                "cantidad": 1,
            }
        else:
            if self.carrito[id]["cantidad"] < Productos.disponible:
                self.carrito[id]["cantidad"] += 1
                self.carrito[id]["acumulado"] += Productos.precio
            else:
                return "No hay mas stock de este producto."

        self.guardar_carrito()

    def guardar_carrito(self):
        self.session["carrito"] = self.carrito
        self.session.modified = True
    
    def eliminar(self,Productos):
        id = str(Productos.id)
        if id in self.carrito:
            del self.carrito[id]
            self.guardar_carrito()

    def restar(self, Productos):
        id = str(Productos.id)
        if id in self.carrito.keys():
            self.carrito[id]["cantidad"] -= 1
            self.carrito[id]["acumulado"] -= Productos.precio
            if self.carrito[id]["cantidad"] <= 0: self.eliminar(Productos)
            self.guardar_carrito()
    
    def limpiar(self):
        self.carrito = {}
        self.session["carrito"] = self.carrito
        self.session.modified = True

    