FROM nginx:1.28-alpine
COPY simulation/nginx.conf /etc/nginx/conf.d/default.conf
COPY simulation/prepare-proxy.sh /docker-entrypoint.d/40-prepare-proxy.sh
COPY frontend/index.html frontend/app.js frontend/styles.css /usr/share/nginx/html/
COPY examples/hospital1.csv /usr/share/nginx/html/example.csv
RUN chmod +x /docker-entrypoint.d/40-prepare-proxy.sh
EXPOSE 80
