# Imagen del servidor web de control (solo INDI).
# Incluye indiserver + simuladores (indi-bin), Flask y opcionalmente xplanet
# para que el simulador de cámara dibuje los planetas (mejor imagen de prueba).

FROM debian:13-slim

ENV DEBIAN_FRONTEND=noninteractive \
    HOME=/root \
    PYTHONUNBUFFERED=1

# indi-bin: indiserver + drivers simulador (cámara, telescopio, domo...)
# xplanet:   renderizado de planetas del simulador de cámara (opcional, recomendado)
# python3-flask: framework web
RUN apt-get update && apt-get install -y --no-install-recommends \
        indi-bin \
        python3 \
        python3-flask \
        xplanet \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY . /app

RUN mkdir -p /app/recordings /app/logs

EXPOSE 8080

CMD ["python3", "app.py"]
