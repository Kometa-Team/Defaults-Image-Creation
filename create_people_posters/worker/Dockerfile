FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /opt/kometa
COPY create_people_posters/requirements-worker.txt /tmp/requirements-worker.txt
RUN pip install --requirement /tmp/requirements-worker.txt \
    && useradd --uid 10001 --create-home worker \
    && mkdir /scratch /models && chown 10001:10001 /scratch
COPY --chmod=0644 create_people_posters/*.py create_people_posters/
COPY --chmod=0644 create_people_posters/remote_worker_models.json create_people_posters/
COPY --chmod=0644 create_people_posters/worker/readiness.py create_people_posters/worker/readiness.py
RUN chmod 0755 /opt/kometa /opt/kometa/create_people_posters /opt/kometa/create_people_posters/worker
USER 10001:10001
ENTRYPOINT ["python", "-I", "-B", "/opt/kometa/create_people_posters/remote_worker.py"]
