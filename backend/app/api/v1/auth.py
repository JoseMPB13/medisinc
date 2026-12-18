"""
Enrutador de Autenticación Institucional API v1 (MediSinc-IA).
Proporciona endpoints de inicio de sesión con JWT firmado para personal médico y administradores.
Valida las credenciales contra la base de datos comparando hashes criptográficos seguros (Bcrypt).
"""

import logging
from typing import Optional, Dict, Any
from pydantic import BaseModel, EmailStr, Field, ConfigDict
from fastapi import APIRouter, HTTPException, status, Request
from passlib.context import CryptContext

from app.core.configuracion import settings
from app.core.seguridad import crear_token_jwt
from app.servicios.servicio_supabase import servicio_supabase, _BD_LOCAL_PERFILES

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/auth",
    tags=["Autenticación Institucional"]
)

# Contexto de hashing criptográfico seguro para contraseñas (Bcrypt)
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def verificar_password(password_plano: str, password_hasheado: Optional[str]) -> bool:
    """
    Verifica una contraseña en texto plano contra su hash Bcrypt almacenado.

    Entrada:
        password_plano (str): Contraseña enviada por el usuario.
        password_hasheado (str): Hash criptográfico Bcrypt recuperado de la base de datos.
    Salida:
        bool: True si la contraseña coincide con el hash, False en caso contrario.
    """
    if not password_plano or not password_hasheado:
        return False
    try:
        return pwd_context.verify(password_plano, str(password_hasheado).strip())
    except Exception as e:
        logger.warning(f"Error verificando hash de contraseña con Bcrypt: {e}")
        return False


def hashear_password(password_plano: str) -> str:
    """
    Genera un hash criptográfico seguro Bcrypt a partir de una contraseña en texto plano.

    Entrada:
        password_plano (str): Contraseña a hashear.
    Salida:
        str: Hash Bcrypt listo para almacenamiento seguro.
    """
    return pwd_context.hash(password_plano)


class EsquemaCredencialesEntrada(BaseModel):
    """Credenciales de acceso para personal médico y administradores."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    correo: EmailStr = Field(..., alias="email", description="Correo electrónico institucional")
    password: str = Field(..., description="Contraseña de seguridad")


class EsquemaRespuestaAutenticacion(BaseModel):
    """Respuesta con token JWT firmado y datos del perfil autenticado."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    token: str
    access_token: str
    token_type: str = "bearer"
    usuario: Dict[str, Any]
    user: Optional[Dict[str, Any]] = None


@router.post(
    "/login",
    response_model=EsquemaRespuestaAutenticacion,
    summary="Iniciar Sesión Personal Médico / Administrador"
)
@router.post(
    "/iniciar-sesion",
    response_model=EsquemaRespuestaAutenticacion,
    summary="Iniciar Sesión en Español",
    include_in_schema=False
)
async def login_personal_medico(credenciales: EsquemaCredencialesEntrada, request: Request):
    """
    Autentica al facultativo médico o administrador verificando su correo y hash de contraseña Bcrypt.
    Retorna un token JWT firmado criptográficamente válido por 24 horas y los datos del perfil.
    Rechaza credenciales erróneas o cuentas inactivas sin filtrar información sensible.
    """
    correo_limpio = str(credenciales.correo).strip().lower()
    password_ingresado = str(credenciales.password).strip()

    # El modo demo es una ruta local explícita; no es contingencia del proveedor.
    perfil_encontrado = None
    perfil_de_demo = settings.autenticacion_demo_habilitada
    if settings.AUTH_DEMO_ENABLED and not perfil_de_demo:
        raise HTTPException(status_code=503, detail="Autenticación demo no permitida en este entorno.")

    if perfil_de_demo:
        for p in _BD_LOCAL_PERFILES.values():
            p_correo = (p.get("correo") or p.get("email") or "").strip().lower()
            if p_correo == correo_limpio:
                perfil_encontrado = dict(p)
                break
    else:
        try:
            cliente = servicio_supabase.obtener_cliente()
            if cliente is None:
                raise HTTPException(status_code=503, detail="Proveedor de autenticación no disponible.")
            try:
                res = cliente.table("perfiles").select("*, especialidades(nombre), roles(codigo)").eq("correo", correo_limpio).execute()
                if res.data:
                    p = res.data[0]
                    esp_nombre = p.get("especialidades", {}).get("nombre") if isinstance(p.get("especialidades"), dict) else p.get("especialidad")
                    rol_codigo = p.get("roles", {}).get("codigo") if isinstance(p.get("roles"), dict) else p.get("rol")
                    perfil_encontrado = {
                        "id": p["id"],
                        "usuario_id": p.get("usuario_id") or p["id"],
                        "nombre_completo": p["nombre_completo"],
                        "correo": p["correo"],
                        "clave": p.get("clave") or p.get("password_hash") or p.get("password"),
                        "rol": rol_codigo or "MEDICO",
                        "especialidad": esp_nombre or "Medicina General",
                        "esta_activo": p.get("esta_activo", True)
                    }
            except Exception:
                res = cliente.table("perfiles").select("*").eq("correo", correo_limpio).execute()
                if res.data:
                    perfil_encontrado = res.data[0]
        except HTTPException:
            raise
        except Exception:
            # No registrar excepciones del SDK: pueden incluir configuración o datos.
            logger.warning("Proveedor de autenticación no disponible durante login")
            raise HTTPException(status_code=503, detail="Proveedor de autenticación no disponible.") from None

    # 3. Validación estricta: Si el usuario no existe, lanzar error 401 unificado
    if not perfil_encontrado:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credenciales de acceso incorrectas.",
            headers={"WWW-Authenticate": "Bearer"}
        )

    # 4. Verificar si la cuenta se encuentra activa
    if not perfil_encontrado.get("esta_activo", True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="La cuenta de usuario se encuentra inactiva en la plataforma."
        )

    # 5. Validación criptográfica de contraseña con Bcrypt
    clave_almacenada = str(
        perfil_encontrado.get("clave")
        or perfil_encontrado.get("password_hash")
        or perfil_encontrado.get("password")
        or ""
    ).strip()

    # Si la clave almacenada no es un hash Bcrypt pero coincide con hash por defecto
    if not verificar_password(password_ingresado, clave_almacenada):
        # La compatibilidad de cuentas semilla nunca se usa para perfiles remotos.
        hash_semilla_defecto = "$2b$12$7cuqvkzmfbMrb.S9LH1VXuE05a6XA0zLAYMmjfSMCUyFKCcKWMx3K"
        if not (perfil_de_demo and clave_almacenada in ["123456", ""] and verificar_password(password_ingresado, hash_semilla_defecto)):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Credenciales de acceso incorrectas.",
                headers={"WWW-Authenticate": "Bearer"}
            )

    # 6. Generar token JWT firmado
    rol_limpio = str(perfil_encontrado.get("rol") or perfil_encontrado.get("role") or "MEDICO").upper()
    nombre_limpio = perfil_encontrado.get("nombre_completo") or perfil_encontrado.get("full_name") or "Profesional Médico"
    especialidad_limpia = perfil_encontrado.get("especialidad") or perfil_encontrado.get("specialty") or "Medicina General"

    payload_jwt = {
        "sub": str(perfil_encontrado["id"]),
        "id": str(perfil_encontrado["id"]),
        "usuario_id": str(perfil_encontrado.get("usuario_id") or perfil_encontrado["id"]),
        "correo": correo_limpio,
        "email": correo_limpio,
        "nombre_completo": nombre_limpio,
        "nombre": nombre_limpio,
        "rol": rol_limpio,
        "role": rol_limpio,
        "especialidad": especialidad_limpia,
        "specialty": especialidad_limpia,
        "esta_activo": perfil_encontrado.get("esta_activo", True)
    }

    token_jwt = crear_token_jwt(payload_jwt, expira_horas=24)

    # 7. Registrar en bitácora de auditoría
    cliente_ip = request.client.host if request.client else "127.0.0.1"
    try:
        servicio_supabase.registrar_evento_auditoria(
            usuario_id=str(perfil_encontrado["id"]),
            accion="INICIO_SESION",
            recurso_id=str(perfil_encontrado["id"]),
            direccion_ip=cliente_ip
        )
    except Exception as e:
        logger.warning(f"No se pudo registrar evento de auditoría de inicio de sesión: {e}")

    perfil_salida = {
        "id": str(perfil_encontrado["id"]),
        "nombre": nombre_limpio,
        "nombre_completo": nombre_limpio,
        "correo": correo_limpio,
        "email": correo_limpio,
        "rol": rol_limpio,
        "role": rol_limpio,
        "especialidad": especialidad_limpia,
        "specialty": especialidad_limpia,
        "esta_activo": perfil_encontrado.get("esta_activo", True),
        "token": token_jwt
    }

    return EsquemaRespuestaAutenticacion(
        token=token_jwt,
        access_token=token_jwt,
        token_type="bearer",
        usuario=perfil_salida,
        user=perfil_salida
    )

