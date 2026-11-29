FROM python:3.12-slim

WORKDIR /app
COPY dashboard_server.py dashboard.html dashboard.css dashboard.js ./

ENV WAVEWATCHER_HOST=0.0.0.0
ENV WAVEWATCHER_PORT=3000
EXPOSE 3000

CMD ["python", "dashboard_server.py"]
