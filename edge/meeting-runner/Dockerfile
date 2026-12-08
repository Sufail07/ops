# The probe: does a Cloudflare Container get real TCP egress to Postgres on 5432?
#
# Two architectures have already died on that question -- the Worker cannot run Python at all,
# and the Claude routine's sandbox accepts the connection then kills it because the path only
# carries HTTP. This answers it before anything is built on top.
FROM python:3.12-slim
RUN pip install --no-cache-dir "psycopg[binary]>=3.2"
WORKDIR /app
COPY probe.py .
EXPOSE 8080
CMD ["python", "probe.py"]
