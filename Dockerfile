FROM python:3.13.18-alpine
# docker-cli is only used by the optional crossseed-ctl helper (settings and tasks); the dashboard never calls it
RUN apk add --no-cache docker-cli tzdata \
 && addgroup -g 1001 dash && adduser -D -H -u 1001 -G dash dash \
 && mkdir -p /state /config && chown 1001:1001 /state
COPY app.py demo.py crossseed-ctl.py trackers.example.json /app/
COPY index.html login.html favicon.svg favicon.png /app/static/
ENV STATE_DIR=/state CROSSSEED_CONFIG_DIR=/cross-seed TRACKERS_FILE=/config/trackers.json PORT=8095
USER 1001:1001
EXPOSE 8095
HEALTHCHECK --interval=60s --timeout=5s CMD wget -qO- http://127.0.0.1:8095/healthz || exit 1
CMD ["python3", "-u", "/app/app.py"]
