from django import forms
from . import models

class ProductosForm(forms.ModelForm):
    class Meta:
        model = models.Productos
        fields = ["nombre", "precio", "cantidad", "fecha_ingreso", "categoria", "umbral_minimo", "imagen"]
        widgets = {
            "fecha_ingreso": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

class CategoriaForm(forms.ModelForm):
    class Meta:
        model = models.Categoria
        fields = "__all__"


class ResenaForm(forms.ModelForm):
    """MR-133: formulario de reseña en la ficha del producto."""
    calificacion = forms.TypedChoiceField(
        label="Tu calificación", coerce=int, widget=forms.RadioSelect,
        choices=[(5, "5 · Excelente"), (4, "4 · Muy bueno"), (3, "3 · Bueno"), (2, "2 · Regular"), (1, "1 · Malo")])

    class Meta:
        from .models import Resena
        model = Resena
        fields = ["calificacion", "comentario"]
        widgets = {"comentario": forms.Textarea(attrs={
            "class": "form-control", "rows": 3, "maxlength": 500,
            "placeholder": "¿Qué te pareció? (opcional, máx. 500 caracteres)"})}
        labels = {"comentario": "Comentario"}
