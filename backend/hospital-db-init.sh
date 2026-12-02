#!/bin/sh
set -eu

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --set=ON_ERROR_STOP=1 \
    --set=app_user="$HOSPITAL_DB_USER" --set=app_password="$HOSPITAL_DB_PASSWORD" \
    --set=db_name="$POSTGRES_DB" <<'SQL'
CREATE ROLE :"app_user" LOGIN PASSWORD :'app_password';
REVOKE CONNECT ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO :"app_user";
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA hospital AUTHORIZATION :"app_user";
ALTER ROLE :"app_user" IN DATABASE :"db_name" SET search_path TO hospital;
SQL
