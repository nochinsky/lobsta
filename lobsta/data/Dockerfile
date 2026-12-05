# lobsta sandbox: the Linux environment the model's python and bash tools run in.
# Build: lobsta sandbox build   (tag from config.toml, default lobsta-sandbox:1)
FROM python:3.13-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates git jq unzip zip procps file less \
 && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    numpy pandas matplotlib scipy sympy requests beautifulsoup4 openpyxl pillow tabulate

ENV MPLBACKEND=Agg PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /workspace
