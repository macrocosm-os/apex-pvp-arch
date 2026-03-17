FROM python:3.12-slim

WORKDIR /app

# Engine has zero ML dependencies — keep it lean
COPY shared/ /app/shared/
COPY engine/ /app/engine/

CMD ["python", "engine/server.py"]
