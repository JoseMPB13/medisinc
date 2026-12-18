# M01 — Autenticación y demostración local

La autenticación ya no usa perfiles en memoria ni la contraseña compartida de
semilla como alternativa a Supabase. Una consulta sin usuario devuelve `401`;
credenciales incorrectas o un perfil remoto sin hash válido también devuelven
`401`. Un usuario inactivo recibe `403`. Si el proveedor falta, no inicializa o
fallan sus consultas, el login responde `503` sin emitir una sesión local.

En producción, tanto `ENVIRONMENT` como `ENTORNO` se consideran al evaluar el
entorno: basta que uno sea `production`, `prod` o `produccion` (sin distinguir
mayúsculas o espacios alrededor) para aplicar las restricciones. El arranque
requiere las claves criptográficas ya validadas y configuración no placeholder
de Supabase: URL HTTPS sin credenciales incorporadas y clave de servicio propia.
Validar formato no comprueba disponibilidad ni validez de esa clave ante Supabase;
un rechazo del servicio mantiene el login cerrado.

## Demo explícita

`AUTH_DEMO_ENABLED=false` es el valor predeterminado. Solo se puede cambiar a
`true` cuando **ambos** nombres de entorno son `development` o `test`. Un entorno
productivo, compartido (`staging`) o desconocido es incompatible con esa opción.
En demo se consultan exclusivamente perfiles locales; no se consulta Supabase
para autenticarlos. La validación de contraseñas también se mantiene en demo.
No utilizar esta modalidad con datos reales ni exponerla como servicio productivo.

Ejemplo de variables no sensibles para activar una demo local:

```ini
ENVIRONMENT=development
ENTORNO=development
AUTH_DEMO_ENABLED=true
```

La disponibilidad del resto de rutas y la persistencia en memoria son hallazgos
distintos (M02); esta corrección no los da por resueltos ni acredita seguridad clínica.
La UI conserva sus opciones de demostración; estas no habilitan una sesión
productiva y necesitan el opt-in del backend para funcionar como demo local.

## Pruebas

Ejecutar la suite desde `backend/` en un entorno virtual con las dependencias
existentes. Para aislamiento, usar `ENVIRONMENT=test`, `ENTORNO=test`,
`AUTH_DEMO_ENABLED=false`, claves de prueba efímeras, proveedores IA desactivados
y Supabase placeholder. No cargar archivos `.env` productivos. Las regresiones
M01 simulan el cliente Supabase y los eventos de auditoría; no prueban claves o
cuentas reales contra servicios externos.

```sh
PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider pruebas/
```

Se conserva la suite anterior. El test existente de configuración que admitía
claves fuertes en producción ahora suministra también un proveedor sintético,
porque el placeholder dejó de ser una configuración productiva aceptable.

Referencia: [FastAPI, testing](https://fastapi.tiangolo.com/tutorial/testing/).
