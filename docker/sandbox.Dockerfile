# Image used ONLY to run proposed Python fixes in isolation. Build: docker build -f docker/sandbox.Dockerfile -t datasentinel-sandbox:latest .
# The app starts it with --network none --read-only --cap-drop ALL and CPU/memory/pid limits.
FROM python:3.13-slim
RUN pip install --no-cache-dir pandas==3.0.5 numpy==2.5.3 && useradd --uid 10002 sandbox
USER sandbox
WORKDIR /work
