# Revisión de telemetría: <PR o diff>

Hora: <HH:MM>   Alcance leído: <archivos>

| # | Hallazgo | Archivo:línea | Severidad (CRITICAL / HIGH / MEDIUM / LOW) | Evidencia | Sugerencia |
| --- | --- | --- | --- | --- | --- |

Categorías a revisar
- Logs estructurados con contexto (no cadenas sueltas)
- `operation_Id` o id de correlación propagado entre servicios
- Excepciones tragadas
- 500 sin excepción registrada
- Secretos o datos personales en logs
- Nivel de log inadecuado

Sin hallazgos en una categoría: escribir "sin hallazgos (revisado: <archivos>)", no omitirla.
