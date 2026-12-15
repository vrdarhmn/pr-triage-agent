FROM python:3.12-slim

# git to check out pull requests; bubblewrap and socat for the sandbox that test runs use.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git bubblewrap socat ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir .

RUN useradd --create-home --uid 10001 prt && mkdir -p /data && chown prt /data
USER prt
ENV PRT_DATA_DIR=/data \
    PRT_SANDBOX_NESTED=true \
    PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8080

ENTRYPOINT ["prt"]
CMD ["serve", "--port", "8080"]
