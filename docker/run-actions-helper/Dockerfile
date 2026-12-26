ARG PYTHON_IMAGE=python:3.13-alpine
FROM ${PYTHON_IMAGE}
LABEL org.streamflow.actions.helper="true"
WORKDIR /opt/streamflow-helper
COPY helper.py actions.py engine.py ./
USER 65532:65532
HEALTHCHECK NONE
EXPOSE 8787
ENTRYPOINT ["python3", "-B", "-E", "-s", "-u", "/opt/streamflow-helper/helper.py"]
