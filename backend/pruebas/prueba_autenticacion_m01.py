"""Regresiones M01: autenticación aislada, sin proveedores ni datos externos."""

import os
from pathlib import Path
import secrets
import subprocess
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.v1 import auth
from app.core.configuracion import Configuracion, settings
from app.core.seguridad import decodificar_token_jwt
from app.main import app
from app.servicios.servicio_supabase import servicio_supabase


def test_produccion_no_autentica_administrador_demo_sin_proveedor(monkeypatch):
    """Una cuenta demo local no debe emitir una sesión productiva sin BD."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "ENTORNO", "production")
    monkeypatch.setattr(servicio_supabase, "obtener_cliente", lambda: None)
    monkeypatch.setattr(servicio_supabase, "registrar_evento_auditoria", lambda **kw: None)
    monkeypatch.setattr(settings, "AUTH_DEMO_ENABLED", False)
    password_demo = secrets.token_urlsafe(24)
    admin = dict(id="demo-admin", correo="demo@example.com", rol="ADMIN",
                 esta_activo=True, clave=auth.hashear_password(password_demo))
    monkeypatch.setattr(auth, "_BD_LOCAL_PERFILES", {"demo-admin": admin})
    respuesta = TestClient(app).post(
        "/api/v1/auth/login", json={"correo": admin["correo"], "password": password_demo}
    )
    assert respuesta.status_code == 503


@pytest.fixture
def cliente_aislado(monkeypatch):
    """No autenticar ni registrar eventos mediante servicios reales."""
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "ENTORNO", "production")
    monkeypatch.setattr(settings, "AUTH_DEMO_ENABLED", False)
    eventos = []
    monkeypatch.setattr(servicio_supabase, "registrar_evento_auditoria", lambda **kw: eventos.append(kw))
    with TestClient(app) as cliente:
        yield cliente, eventos


def configuracion_sintetica(**cambios):
    """Datos efímeros para validar arranque; jamás se contacta la URL indicada."""
    datos = dict(_env_file=None, ENVIRONMENT="production", ENTORNO="production",
                 AUTH_DEMO_ENABLED=False, SUPABASE_URL="https://auth.example.com",
                 SUPABASE_SERVICE_ROLE_KEY=secrets.token_urlsafe(48))
    for nombre in ("AES_SECRET_KEY", "HMAC_PEPPER_KEY", "JWT_SECRET_KEY"):
        datos[nombre] = secrets.token_hex(32)
    datos.update(cambios)
    return Configuracion(**datos)


@pytest.mark.parametrize("campo,valor", [
    ("SUPABASE_URL", ""), ("SUPABASE_URL", "https://placeholder.supabase.co"),
    ("SUPABASE_URL", "sin-url"), ("SUPABASE_URL", "http://localhost:8000"),
    ("SUPABASE_URL", "https://usuario:valor@example.com"),
    ("SUPABASE_SERVICE_ROLE_KEY", ""), ("SUPABASE_SERVICE_ROLE_KEY", "placeholder_key"),
    ("SUPABASE_SERVICE_ROLE_KEY", "mock_" * 12),
])
def test_produccion_rechaza_proveedor_ausente_o_mal_configurado(campo, valor):
    """El arranque falla sin configuración admisible del proveedor productivo."""
    with pytest.raises(ValidationError):
        configuracion_sintetica(**{campo: valor})


@pytest.mark.parametrize("campo", ["ENVIRONMENT", "ENTORNO"])
@pytest.mark.parametrize("alias", ["production", "prod", "produccion", " Production "])
def test_cualquier_alias_productivo_prohibe_demo(campo, alias):
    """Ni el alias alternativo ni espacios/mayúsculas permiten activar demo."""
    datos = dict(ENVIRONMENT="development", ENTORNO="development", AUTH_DEMO_ENABLED=True)
    datos[campo] = alias
    with pytest.raises(ValidationError):
        configuracion_sintetica(**datos)


def test_produccion_acepta_proveedor_configurado_sin_habilitar_demo():
    """Validar configuración no comprueba credenciales contra servicios externos."""
    config = configuracion_sintetica()
    assert config.es_produccion
    assert not config.autenticacion_demo_habilitada


def test_demo_esta_desactivada_por_defecto(monkeypatch):
    """No basta con estar en desarrollo para habilitar perfiles locales."""
    monkeypatch.delenv("AUTH_DEMO_ENABLED", raising=False)
    config = Configuracion(_env_file=None, ENVIRONMENT="development", ENTORNO="development")
    assert not config.AUTH_DEMO_ENABLED
    assert not config.autenticacion_demo_habilitada


@pytest.mark.parametrize("entorno", ["development", "test", "staging", "productions"])
def test_sin_opt_in_no_hay_fallback_local(entorno, cliente_aislado, monkeypatch):
    """La ausencia del proveedor no puede abrir el login por contingencia."""
    cliente, eventos = cliente_aislado
    monkeypatch.setattr(settings, "ENVIRONMENT", entorno)
    monkeypatch.setattr(settings, "ENTORNO", entorno)
    monkeypatch.setattr(servicio_supabase, "obtener_cliente", lambda: None)
    respuesta = cliente.post("/api/v1/auth/login", json={"correo": "admin@medisinc.bo", "password": "no-valida"})
    assert respuesta.status_code == 503
    assert not eventos


@pytest.mark.parametrize("entorno", ["staging", "productions"])
def test_demo_no_admite_entorno_desconocido_ni_compartido(entorno):
    """El opt-in solo es válido en los dos entornos locales documentados."""
    with pytest.raises(ValidationError):
        configuracion_sintetica(ENVIRONMENT=entorno, ENTORNO=entorno, AUTH_DEMO_ENABLED=True)


def test_proveedor_que_no_inicializa_rechaza_login(cliente_aislado, monkeypatch):
    """Un error del SDK tampoco debe seleccionar una cuenta local."""
    def fallar():
        raise RuntimeError("error simulado del proveedor")
    monkeypatch.setattr(servicio_supabase, "obtener_cliente", fallar)
    cliente, eventos = cliente_aislado
    respuesta = cliente.post("/api/v1/auth/iniciar-sesion", json={"correo": "admin@medisinc.bo", "password": "no-valida"})
    assert respuesta.status_code == 503
    assert not eventos


class ProveedorSimulado:
    """Subset mínimo de la consulta Supabase de perfiles, sin transporte de red."""

    def __init__(self, perfiles=(), falla=False):
        self.perfiles = list(perfiles)
        self.falla = falla

    def table(self, tabla):
        assert tabla == "perfiles"
        return self

    def select(self, columnas):
        return self

    def eq(self, columna, valor):
        return self

    def execute(self):
        if self.falla:
            raise RuntimeError("error de consulta simulado")
        return SimpleNamespace(data=self.perfiles)


@pytest.mark.parametrize("caso,esperado", [("consulta_fallida", 503), ("usuario_ausente", 401),
                                          ("sin_hash", 401), ("password_invalida", 401),
                                          ("inactivo", 403), ("legitimo", 200)])
@pytest.mark.parametrize("ruta", ["login", "iniciar-sesion"])
def test_produccion_solo_autentica_perfil_remoto_valido(caso, esperado, ruta, cliente_aislado, monkeypatch):
    """No sustituir errores/hashes ausentes por cuentas o contraseñas de semilla."""
    cliente, eventos = cliente_aislado
    password = secrets.token_urlsafe(24)
    perfil = dict(id="00000000-0000-0000-0000-000000000001", correo="admin@medisinc.bo",
                  nombre_completo="Administrador sintético", rol="ADMIN", esta_activo=True,
                  clave=auth.hashear_password(password))
    if caso == "sin_hash":
        perfil.pop("clave")
    if caso == "inactivo":
        perfil["esta_activo"] = False
    if caso == "password_invalida":
        password = secrets.token_urlsafe(24)
    if caso == "sin_hash":
        # Simular coincidencia con cualquier hash semilla no vacío prueba la
        # política de rechazo sin depender de una contraseña demo publicada.
        monkeypatch.setattr(auth, "verificar_password", lambda plano, hash_: bool(hash_))
    proveedor = ProveedorSimulado([] if caso == "usuario_ausente" else [perfil], caso == "consulta_fallida")
    monkeypatch.setattr(servicio_supabase, "obtener_cliente", lambda: proveedor)
    respuesta = cliente.post(f"/api/v1/auth/{ruta}", json={"correo": perfil["correo"], "password": password})
    assert respuesta.status_code == esperado
    if esperado == 200:
        datos = respuesta.json()
        claims = decodificar_token_jwt(datos["access_token"])
        valido = claims is not None and claims.get("rol") == "ADMIN" and claims.get("sub") == perfil["id"]
        assert valido
        assert len(eventos) == 1
    else:
        sin_token = "access_token" not in respuesta.json() and "token" not in respuesta.json()
        assert sin_token
        assert not eventos


@pytest.mark.parametrize("entorno", ["development", "test"])
@pytest.mark.parametrize("valida", [True, False])
def test_demo_explicita_local_conserva_rechazo_de_password_invalida(entorno, valida, cliente_aislado, monkeypatch):
    """La demo usa solo sus perfiles sintéticos y también valida contraseñas."""
    cliente, eventos = cliente_aislado
    monkeypatch.setattr(settings, "ENVIRONMENT", entorno)
    monkeypatch.setattr(settings, "ENTORNO", entorno)
    monkeypatch.setattr(settings, "AUTH_DEMO_ENABLED", True)
    def sin_proveedor():
        pytest.fail("La demo local explícita no debe consultar Supabase")
    monkeypatch.setattr(servicio_supabase, "obtener_cliente", sin_proveedor)
    password = secrets.token_urlsafe(24)
    perfiles = {"demo-local": dict(id="demo-local", correo="demo@example.com", nombre_completo="Demo",
                                   rol="ADMIN", esta_activo=True, clave=auth.hashear_password(password))}
    monkeypatch.setattr(auth, "_BD_LOCAL_PERFILES", perfiles)
    respuesta = cliente.post("/api/v1/auth/login", json={"correo": "demo@example.com",
                                                       "password": password if valida else "no-valida"})
    assert respuesta.status_code == (200 if valida else 401)
    assert len(eventos) == (1 if valida else 0)


def test_modificar_settings_no_permite_demo_en_produccion(cliente_aislado, monkeypatch):
    """Defensa del endpoint si un código modifica settings tras su validación."""
    cliente, eventos = cliente_aislado
    monkeypatch.setattr(settings, "AUTH_DEMO_ENABLED", True)
    monkeypatch.setattr(servicio_supabase, "obtener_cliente", lambda: None)
    respuesta = cliente.post("/api/v1/auth/login", json={"correo": "admin@medisinc.bo", "password": "no-valida"})
    assert respuesta.status_code == 503
    assert not eventos


@pytest.mark.parametrize("caso", ["ausente", "url_invalida", "demo_productiva"])
def test_importacion_productiva_rechaza_configuracion_insegura(caso, tmp_path):
    """El rechazo de configuración sucede al importar, antes de servir login."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "TMPDIR")}
    env.update(ENVIRONMENT="production", ENTORNO="production", AUTH_DEMO_ENABLED="false",
               PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    for nombre in ("AES_SECRET_KEY", "HMAC_PEPPER_KEY", "JWT_SECRET_KEY"):
        env[nombre] = secrets.token_hex(32)
    if caso != "ausente":
        env["SUPABASE_URL"] = "sin-url" if caso == "url_invalida" else "https://auth.example.com"
        env["SUPABASE_SERVICE_ROLE_KEY"] = secrets.token_urlsafe(48)
    if caso == "demo_productiva":
        env["AUTH_DEMO_ENABLED"] = "true"
    codigo = "try:\n from app.main import app\nexcept ValueError:\n raise SystemExit(2)\n"
    resultado = subprocess.run([sys.executable, "-c", codigo], cwd=tmp_path, env=env,
                               capture_output=True, text=True, timeout=10)
    assert resultado.returncode == 2
