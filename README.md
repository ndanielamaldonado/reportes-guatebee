# Reportes Guatebee

Dashboard de resultados de Meta Ads. Se actualiza automáticamente todos los días.

Los datos vienen directamente de la API de Meta (`scripts/update.py`). La acción necesita el secreto `META_ACCESS_TOKEN`: un token de usuario del sistema de Business Manager con permisos `ads_read`, `read_insights`, `pages_read_engagement`, `pages_show_list`, `instagram_basic` e `instagram_manage_insights`. Si el token deja de funcionar, la acción falla y el reporte conserva los últimos datos buenos.
