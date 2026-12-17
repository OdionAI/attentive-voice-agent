FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt onnxruntime scipy
COPY agent agent
COPY prompts prompts
COPY main.py .
COPY deployment/stanbic deployment/stanbic
COPY latency_lab/passkey.py latency_lab/passkey.py
RUN python -c "import main, agent.stanbic_http, deployment.stanbic.issuer"
