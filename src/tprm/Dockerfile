FROM python:3.13-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends bubblewrap socat util-linux
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY connectors ./connectors
COPY presentation ./presentation
COPY runtime ./runtime
COPY skills ./skills
COPY tools ./tools
COPY validation ./validation
COPY workflows ./workflows
COPY entrypoint.sh .
RUN sed -i 's/\r$//' /app/entrypoint.sh
RUN useradd --create-home --uid 10001 agent
ENV PYTHONNOUSERSITE=1
ENTRYPOINT ["/bin/sh", "/app/entrypoint.sh"]
