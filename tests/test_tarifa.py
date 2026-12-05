"""Tarifa base por hora (issue 12.6): valor por defecto, configurado e inválido, y que la ruta esté bien puesta."""
import logging
import re
from pathlib import Path

import pytest

import tarifa

RAIZ = Path(__file__).resolve().parent.parent


def test_sin_variable_se_usa_75(monkeypatch):
    monkeypatch.delenv("TARIFA_HORA_BASE", raising=False)
    assert tarifa.tarifa_hora_base() == 75.0


@pytest.mark.parametrize("texto", ["", "   "])
def test_variable_vacia_se_trata_como_si_faltara_y_no_avisa(monkeypatch, caplog, texto):
    monkeypatch.setenv("TARIFA_HORA_BASE", texto)
    with caplog.at_level(logging.WARNING, logger="tarifa"):
        assert tarifa.tarifa_hora_base() == 75.0
    assert caplog.records == []


@pytest.mark.parametrize("texto, esperado", [
    ("90", 90.0),
    ("82.5", 82.5),
    ("  100  ", 100.0),
    ("0.01", 0.01),
    ("100000", 100000.0),
    ("82.555", 82.56),   # se redondea a centavos
])
def test_valor_configurado_se_respeta(monkeypatch, texto, esperado):
    monkeypatch.setenv("TARIFA_HORA_BASE", texto)
    assert tarifa.tarifa_hora_base() == pytest.approx(esperado)


@pytest.mark.parametrize("texto", ["abc", "-5", "0", "0.0", "nan", "inf", "-inf", "1e999", "100000.01", "7,5", "$90"])
def test_valor_invalido_usa_75_y_deja_aviso(monkeypatch, caplog, texto):
    monkeypatch.setenv("TARIFA_HORA_BASE", texto)
    with caplog.at_level(logging.WARNING, logger="tarifa"):
        assert tarifa.tarifa_hora_base() == 75.0
    assert any("TARIFA_HORA_BASE" in r.getMessage() for r in caplog.records)


def test_la_respuesta_de_la_ruta_tiene_la_forma_que_espera_la_app(monkeypatch):
    monkeypatch.setenv("TARIFA_HORA_BASE", "80")
    assert tarifa.configuracion_marketplace() == {"tarifa_hora_base": 80.0}
    monkeypatch.delenv("TARIFA_HORA_BASE")
    assert tarifa.configuracion_marketplace() == {"tarifa_hora_base": 75.0}


# ---- la ruta no se puede importar aquí (necesita la base de datos), así que se revisa el código fuente

def _fuente_marketplace() -> str:
    return (RAIZ / "marketplace.py").read_text(encoding="utf-8")


def test_la_ruta_de_configuracion_va_antes_que_la_del_detalle():
    """Si /marketplace/{publicacion_id} fuera primero, atraparía «configuracion» y respondería 404."""
    fuente = _fuente_marketplace()
    ruta = fuente.index('@router.get("/marketplace/configuracion")')
    detalle = fuente.index('@router.get("/marketplace/{publicacion_id}")')
    assert ruta < detalle


def test_la_ruta_de_configuracion_exige_sesion_en_modo_normal():
    fuente = _fuente_marketplace()
    bloque = re.search(r'@router\.get\("/marketplace/configuracion"\)\n(def .*?)\n\n\n', fuente, re.S)
    assert bloque is not None
    assert "Depends(usuaria_modo_normal)" in bloque.group(1)
    assert "configuracion_marketplace()" in bloque.group(1)