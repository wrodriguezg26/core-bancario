# Job de inicialización de la base en Azure (la BD es privada: solo se alcanza desde la VNet)
# Contexto de build: raíz del repo  (docker build -f db-init/Dockerfile .)
FROM postgres:16-alpine
COPY db-init/init.sh /init.sh
COPY db/init.sql /init.sql
USER postgres
ENTRYPOINT ["/bin/sh", "/init.sh"]
