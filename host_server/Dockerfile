FROM python:3.12-slim

WORKDIR /app
COPY dashboard_server.py dashboard.html dashboard.css dashboard.js service-worker.js manifest.webmanifest ./
COPY icons ./icons

ENV WAVEWATCHER_HOST=0.0.0.0
ENV WAVEWATCHER_PORT=3000
ENV WAVEWATCHER_HTTPS_PORT=3443
EXPOSE 3000 3443

CMD ["python", "dashboard_server.py"]
