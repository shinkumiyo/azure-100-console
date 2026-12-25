FROM python:3.12-slim-bookworm

ENV TZ=Asia/Shanghai
ENV FLASK_APP=/opt/azure/app.py
ARG AZ100_REVISION=dev
ENV AZ100_REVISION=$AZ100_REVISION
ENV AZURE_MANAGER_DATABASE_URI=sqlite:////root/azure/database.db
ENV PYTHONPATH=/opt/azure
WORKDIR /root/azure
COPY requirements.txt requirements-base.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt
COPY azure /opt/azure

EXPOSE 18888

CMD ["sh", "-c", "umask 077 && exec gunicorn --bind 0.0.0.0:18888 --workers 1 --worker-class gthread --threads 6 --timeout 180 --graceful-timeout 150 --error-logfile - app:app"]
