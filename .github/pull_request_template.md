## ¿Qué cambia?

## Tipo
- [ ] feature  - [ ] fix  - [ ] hotfix  - [ ] infraestructura  - [ ] documentación

## Checklist de seguridad
- [ ] No agrego secretos, llaves ni contraseñas al código (van en `.env` local o Key Vault)
- [ ] Las respuestas al LLM siguen sin montos ni datos financieros
- [ ] Probé localmente con `docker compose up` y `pytest -m integracion`
- [ ] Si toqué `infra/`, revisé el costo en la cuenta gratuita
