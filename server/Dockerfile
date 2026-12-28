FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pillow==13.0.0
WORKDIR /app
COPY server.py ical.py page.html shopping.html words.json ./
COPY gallery ./gallery
# the new volume takes this owner, so the server can write to it
RUN mkdir /data && chown nobody /data
USER nobody
CMD ["python", "server.py"]
