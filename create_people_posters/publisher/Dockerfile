FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
RUN pip install --no-cache-dir --only-binary=:all: Pillow==13.0.0 \
    && groupadd --gid 10001 publisher \
    && useradd --system --uid 10001 --gid 10001 --no-create-home publisher
WORKDIR /opt/publisher
COPY --chmod=0444 create_people_posters/logscan_github_publisher.py create_people_posters/logscan_publication_artifacts.py create_people_posters/publisher_github.py create_people_posters/publisher_http.py create_people_posters/publisher_batches.py ./
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN ["python", "/opt/publisher/logscan_github_publisher.py", "--help"]
ENTRYPOINT ["python", "/opt/publisher/logscan_github_publisher.py"]
