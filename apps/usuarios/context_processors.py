def favoritos(request):
    """MR-123: ids de los productos favoritos del usuario, para pintar el corazón en las tarjetas."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"favoritos_ids": set()}
    return {"favoritos_ids": set(user.favoritos.values_list("producto_id", flat=True))}
