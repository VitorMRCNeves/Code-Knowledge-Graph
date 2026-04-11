FROM python:3.11-slim

WORKDIR /app

# Copy requirements and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY server.py .

# The MCP server should only run when called by Cursor via docker exec
# Keep container alive but don't auto-start the server
CMD ["sleep", "infinity"]
