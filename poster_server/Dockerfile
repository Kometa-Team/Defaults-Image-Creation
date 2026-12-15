FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 POSTER_STORAGE=/data/posters
WORKDIR /app
COPY poster_server/requirements.txt /app/poster_server/requirements.txt
RUN pip install --no-cache-dir -r poster_server/requirements.txt \
    && useradd --uid 10001 --create-home poster \
    && mkdir -p /data/posters && chown -R poster:poster /data
COPY create_defaults /app/create_defaults
COPY create_people_posters /app/create_people_posters
COPY poster_server /app/poster_server
RUN chmod -R a+rX /app
USER 10001:10001
RUN python -B -c 'import poster_server.app, poster_server.publisher'
EXPOSE 8000
ENTRYPOINT ["python", "-B", "-m", "poster_server"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8000"]
