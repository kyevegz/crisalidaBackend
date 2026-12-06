"""Cálculo del total y de los métodos de pago (issue 13.6). No usa base de datos ni Stripe."""
from decimal import Decimal

import pytest

from calculo_pagos import (OXXO, TARJETA, TRANSFERENCIA, calcular_comision, centavos_de_pesos, desglose,
                           metodos_disponibles)

OCHO = Decimal("8")
TODOS = (TARJETA, OXXO, TRANSFERENCIA)


# --- el ejemplo de las reglas de pagos: precio $250 -> comisión $20 -> total $270 ---

def test_precio_de_250_pesos_da_comision_de_20_y_total_de_270():
    d = desglose(25_000, OCHO)
    assert d.precio_centavos == 25_000
    assert d.comision_centavos == 2_000
    assert d.total_centavos == 27_000
    assert d.comision_porcentaje == OCHO
    assert d.metodos == TODOS


# --- regla de redondeo: al centavo más cercano, la mitad hacia arriba ---

@pytest.mark.parametrize("precio, porcentaje, esperada", [
    (1_999, "8", 160),    # $19.99 × 8 % = 159.92 centavos -> 160
    (6, "8", 0),          # $0.06 × 8 % = 0.48 -> 0
    (7, "8", 1),          # $0.07 × 8 % = 0.56 -> 1
    (10, "5", 1),         # 0.5 justo a la mitad -> sube
    (30, "5", 2),         # 1.5 -> 2
    (50, "5", 3),         # 2.5 -> 3 (el redondeo «bancario» daría 2)
    (70, "5", 4),         # 3.5 -> 4
    (25_000, "0", 0),     # sin comisión
    (100_000, "100", 100_000),
    (333, "8.25", 27),    # 27.4725 -> 27
])
def test_redondeo_de_la_comision(precio, porcentaje, esperada):
    assert calcular_comision(precio, Decimal(porcentaje)) == esperada


def test_el_total_siempre_es_precio_mas_comision():
    for precio in range(1, 20_000, 7):
        d = desglose(precio, OCHO)
        assert d.total_centavos == d.precio_centavos + d.comision_centavos
        assert isinstance(d.comision_centavos, int) and isinstance(d.total_centavos, int)


def test_la_comision_no_se_redondea_con_numeros_de_punto_flotante():
    # 0.07 * 100 en float da 7.000000000000001: con Decimal no hay ese problema
    assert centavos_de_pesos(Decimal("0.07")) == 7
    assert centavos_de_pesos(Decimal("19.99")) == 1_999
    assert centavos_de_pesos(Decimal("250.00")) == 25_000
    assert centavos_de_pesos(Decimal("100000")) == 10_000_000


def test_un_precio_con_fraccion_de_centavo_se_rechaza():
    with pytest.raises(ValueError):
        centavos_de_pesos(Decimal("10.005"))


# --- métodos de pago según el total ---

@pytest.mark.parametrize("total, esperados", [
    (1, ()),
    (999, ()),                            # $9.99: ninguno
    (1_000, TODOS),                       # $10.00: entra OXXO y transferencia
    (1_000_000, TODOS),                   # $10,000.00: todavía OXXO
    (1_000_001, (TARJETA, TRANSFERENCIA)),  # $10,000.01: ya no hay OXXO
    (10_000_000, (TARJETA, TRANSFERENCIA)),
])
def test_limites_de_los_metodos_de_pago(total, esperados):
    assert metodos_disponibles(total) == esperados


def test_oxxo_solo_se_ofrece_entre_10_y_10000_pesos():
    for total in (999, 1_000_001):
        assert OXXO not in metodos_disponibles(total)
    for total in (1_000, 1_000_000):
        assert OXXO in metodos_disponibles(total)


def test_la_transferencia_se_ofrece_desde_10_pesos():
    assert TRANSFERENCIA not in metodos_disponibles(999)
    assert TRANSFERENCIA in metodos_disponibles(1_000)


# --- los límites se miden sobre el TOTAL (precio + comisión), no sobre el precio ---

def test_limite_de_abajo_con_el_total():
    assert desglose(925, OCHO).total_centavos == 999        # $9.25 + $0.74 = $9.99
    assert desglose(925, OCHO).metodos == ()
    assert desglose(926, OCHO).total_centavos == 1_000      # $9.26 + $0.74 = $10.00
    assert OXXO in desglose(926, OCHO).metodos


def test_limite_de_arriba_con_el_total():
    assert desglose(925_926, OCHO).total_centavos == 1_000_000   # $9,259.26 + $740.74 = $10,000.00
    assert OXXO in desglose(925_926, OCHO).metodos
    assert desglose(925_927, OCHO).total_centavos == 1_000_001   # $10,000.01
    assert OXXO not in desglose(925_927, OCHO).metodos


def test_un_precio_de_10_pesos_ya_supera_el_minimo_por_la_comision():
    d = desglose(1_000, OCHO)
    assert d.total_centavos == 1_080
    assert d.metodos == TODOS


def test_el_porcentaje_cambia_el_resultado():
    assert desglose(25_000, Decimal("10")).total_centavos == 27_500


# --- entradas inválidas ---

@pytest.mark.parametrize("precio", [0, -1, 1.5, "250", None, True])
def test_precio_invalido(precio):
    with pytest.raises(ValueError):
        desglose(precio, OCHO)


@pytest.mark.parametrize("porcentaje", ["-0.01", "100.01", "NaN", "Infinity"])
def test_porcentaje_invalido(porcentaje):
    with pytest.raises(ValueError):
        desglose(25_000, Decimal(porcentaje))