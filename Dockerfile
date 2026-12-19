FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/quepacha
COPY app/ app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8377
# /data holds the zips, contacts/, originales/, config.json and .cache/
VOLUME /data
ENTRYPOINT ["python3", "app/server.py", "/data", "--no-browser", "--bind", "0.0.0.0"]
