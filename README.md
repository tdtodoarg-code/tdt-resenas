# tdt-resenas

Robot que 3 veces por día baja las opiniones de las publicaciones de TENGODETODO en Mercado Libre,
las agrupa por SKU (sin duplicados) y publica `docs/reviews.json`, que lee la tienda tengodetodo.ar.

- `docs/reviews.json`: opiniones por SKU (lo usa la tienda).
- `docs/report.json`: SKUs de la tienda sin opiniones y SKUs de ML con opiniones que no están en la tienda.
- `state/token.enc`: conexión con Mercado Libre, cifrada.

Secretos del repo: `ML_CLIENT_ID`, `ML_CLIENT_SECRET`, `ML_AUTH_CODE` (solo para la primera conexión).
