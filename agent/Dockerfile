FROM python:3.12-slim

WORKDIR /app

# Agent image — in production this would include ML deps
COPY shared/ /app/shared/
COPY agent/ /app/agent/

# Default to normal agent; override CMD in docker-compose per player
CMD ["python", "agent/normal.py"]
