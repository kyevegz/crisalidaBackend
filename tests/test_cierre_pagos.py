"""Cierre del trabajo de pagos (issue 13.14a): que no haya claves ni datos de tarjeta en el código, que la versión del aviso de
privacidad sea la misma en todos lados y que el README documente lo que hace falta para probar los pagos.

Son pruebas de ARCHIVOS: leen el código del proyecto, no usan la base ni Stripe ni internet.
"""
import re
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
CARPETAS_FUERA = {"tests", ".git", "__pycache__", "venv", ".venv", "Lib", "Scripts", ".pytest_cache"}


def _archivos(*sufijos):
    for ruta in sorted(RAIZ.rglob("*")):
        if ruta.is_file() and (ruta.suffix in sufijos or ruta.name in sufijos):
            if not CARPETAS_FUERA.intersection(ruta.relative_to(RAIZ).parts):
                yield ruta


def _texto(ruta: Path) -> str:
    return ruta.read_text(encoding="utf-8", errors="ignore")


# ---------------------------------------------------------------- sin claves en el código

# Claves de Stripe con su contenido (no los prefijos solos, que sí aparecen en la documentación): secretas, publicables,
# restringidas, de webhook y ids de cuentas conectadas.
CLAVES = re.compile(r"\b((?:sk|pk|rk)_(?:test|live)_[A-Za-z0-9]{8,}|whsec_[A-Za-z0-9]{8,}|acct_[A-Za-z0-9]{8,})")


def test_ningun_archivo_del_proyecto_trae_una_clave_de_stripe():
    hallazgos = [f"{r.relative_to(RAIZ)}: {m.group(1)[:12]}…" for r in _archivos(".py", ".md", ".sql", ".yml", ".yaml", ".txt", "env.example", ".ini")
                 for m in CLAVES.finditer(_texto(r))]
    assert hallazgos == [], f"Hay claves de Stripe escritas en el código: {hallazgos}"


def test_el_ejemplo_de_variables_no_trae_valores_secretos():
    for linea in _texto(RAIZ / "env.example").splitlines():
        nombre, _, valor = linea.partition("=")
        if re.fullmatch(r"(STRIPE_[A-Z_]+|ADMIN_API_KEY|JWT_SECRET|PIN_PEPPER|CLAVE_AES|BREVO_API_KEY|GEMINI_API_KEY)", nombre.strip()):
            assert valor.strip() == "", f"{nombre} debe ir vacío en env.example"


def test_el_archivo_env_no_se_sube_al_repositorio():
    lineas = {l.strip() for l in _texto(RAIZ / ".gitignore").splitlines()}
    assert ".env" in lineas


def test_las_claves_se_leen_del_entorno_y_no_se_escriben_en_el_codigo():
    codigo = _texto(RAIZ / "pagos.py")
    for variable in ("STRIPE_SECRET_KEY", "STRIPE_PUBLISHABLE_KEY", "STRIPE_WEBHOOK_SECRET"):
        assert f'"{variable}"' in codigo, f"pagos.py debe leer {variable} del entorno"


# ---------------------------------------------------------------- sin datos de tarjeta

# Nombres de campos que tendría una base o un código que guardara datos de tarjeta. «pan» no va: aparece en «Pan y galletas».
DATOS_DE_TARJETA = re.compile(r"card[_ ]?number|numero[_ ]?(de[_ ])?tarjeta|número[_ ]?(de[_ ])?tarjeta|\bcvc\b|\bcvv\b|exp[_ ]?month|exp[_ ]?year|"
                              r"fecha[_ ]de[_ ]vencimiento[_ ]de[_ ]la[_ ]tarjeta|last4|ultimos[_ ]4", re.I)


def test_ninguna_tabla_ni_modulo_guarda_datos_de_tarjeta():
    hallazgos = [f"{r.relative_to(RAIZ)}: {m.group(0)}" for r in _archivos(".py", ".sql") for m in DATOS_DE_TARJETA.finditer(_texto(r))]
    assert hallazgos == [], f"Aparecen campos de datos de tarjeta: {hallazgos}"


def test_las_tablas_de_pagos_solo_guardan_identificadores_de_stripe():
    sql = _texto(RAIZ / "sql" / "migraciones" / "020_pagos.sql")
    columnas = set(re.findall(r"^\s+(stripe_[a-z_]+)\b", sql, re.M))
    assert columnas, "no se encontraron columnas de Stripe en 020_pagos.sql"
    assert not any(c in columnas for c in ("stripe_client_secret", "stripe_card", "stripe_payment_method")), columnas
    codigo_sql = "\n".join(l.split("--")[0] for l in sql.splitlines())   # sin comentarios
    assert "client_secret" not in codigo_sql   # el secreto del cobro se pide a Stripe, no se guarda


def test_el_client_secret_nunca_se_guarda_en_la_base():
    for ruta in _archivos(".py"):
        for numero, linea in enumerate(_texto(ruta).splitlines(), 1):
            codigo = linea.split("#")[0]
            assert not re.search(r"(INSERT|UPDATE)[^\n]*client_secret", codigo, re.I), f"{ruta.relative_to(RAIZ)}:{numero} guarda el client_secret"


# ---------------------------------------------------------------- la versión del aviso de privacidad

def _version_en_main() -> str:
    return re.search(r'AVISO_VERSION\s*=\s*os\.getenv\("AVISO_VERSION",\s*"([^"]+)"\)', _texto(RAIZ / "main.py")).group(1)


def test_la_version_del_aviso_es_la_misma_en_el_codigo_el_ejemplo_y_el_readme():
    version = _version_en_main()
    ejemplo = re.search(r"^AVISO_VERSION=(\S+)", _texto(RAIZ / "env.example"), re.M).group(1)
    readme = re.search(r"\|\s*`AVISO_VERSION`\s*\|\s*`([^`]+)`", _texto(RAIZ / "README.md")).group(1)
    assert version == ejemplo == readme, f"main.py={version} env.example={ejemplo} README={readme}"


def test_el_aviso_que_menciona_a_stripe_tiene_una_version_nueva():
    assert int(_version_en_main()) >= 3, "Al mencionar a Stripe en el aviso (13.14) la versión debe subir de 2 a 3 o más"


# ---------------------------------------------------------------- el README documenta los pagos

README = _texto(RAIZ / "README.md")


@pytest.mark.parametrize("variable", ["PAGOS_MODO", "STRIPE_SECRET_KEY", "STRIPE_PUBLISHABLE_KEY", "STRIPE_WEBHOOK_SECRET",
                                      "STRIPE_WEBHOOK_SECRET_CONNECT", "COMISION_PORCENTAJE", "PAGOS_URL_BASE", "ADMIN_API_KEY", "AVISO_VERSION"])
def test_cada_variable_de_pagos_esta_en_el_readme_y_en_el_ejemplo(variable):
    assert f"`{variable}`" in README, f"{variable} no está documentada en el README"
    assert re.search(rf"^{variable}=", _texto(RAIZ / "env.example"), re.M), f"{variable} no está en env.example"


@pytest.mark.parametrize("evento", ["payment_intent.succeeded", "payment_intent.payment_failed", "payment_intent.canceled",
                                    "payment_intent.requires_action", "charge.refunded", "charge.dispute.created", "account.updated"])
def test_cada_evento_del_webhook_esta_en_el_readme_y_en_el_codigo(evento):
    assert evento in README, f"{evento} no está en el README"
    assert f'"{evento}"' in _texto(RAIZ / "webhook_stripe.py")


@pytest.mark.parametrize("tema", ["stripe listen", "4242 4242 4242 4242", "Qué se comparte con Stripe", "Cómo probar el recorrido completo"])
def test_el_readme_explica_como_probar_y_que_se_comparte_con_stripe(tema):
    assert tema in README